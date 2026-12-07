from __future__ import annotations

import asyncio
import html
import json
import os
import re
import shlex
import signal
import time
from dataclasses import dataclass, field
from typing import Any, Type

from maubot import MessageEvent, Plugin
from maubot.handlers import command
from mautrix.types import Format, MessageType, TextMessageEventContent
from mautrix.util.config import BaseProxyConfig, ConfigUpdateHelper
from ruamel.yaml import YAML

SUDO = "/run/wrappers/bin/sudo"
SAFE_PATH = "/run/wrappers/bin:/run/current-system/sw/bin"
NAME_RE = re.compile(r"^[a-z_][a-z0-9_-]*$")
CMD_RE = re.compile(r"^[A-Za-z0-9_.-]+$")
FILE_KEYS = {"commands", "allowed_users", "allowed_rooms"}


class Config(BaseProxyConfig):
    def do_update(self, helper: ConfigUpdateHelper) -> None:
        for key in (
            "allowed_users",
            "allowed_rooms",
            "command_prefix",
            "default_timeout",
            "max_output",
            "commands_file",
            "commands",
        ):
            helper.copy(key)


class CommandError(Exception):
    pass


@dataclass
class Command:
    name: str
    path: str
    args: list[str] = field(default_factory=list)
    description: str = ""
    allow_args: bool = False
    max_args: int | None = None
    timeout: float | None = None
    user: str | None = None
    group: str | None = None

    @classmethod
    def parse(cls, name: str, raw: Any) -> Command:
        if not CMD_RE.match(name):
            raise CommandError(f"invalid command name {name!r}")
        if not isinstance(raw, dict):
            raise CommandError(f"{name}: entry must be a mapping")
        path = raw.get("path")
        if not isinstance(path, str) or not os.path.isabs(path):
            raise CommandError(f"{name}: path must be an absolute path")
        args = raw.get("args") or []
        if not isinstance(args, list) or not all(isinstance(a, str) for a in args):
            raise CommandError(f"{name}: args must be a list of strings")
        for key in ("user", "group"):
            value = raw.get(key)
            if value is not None and (not isinstance(value, str) or not NAME_RE.match(value)):
                raise CommandError(f"{name}: invalid {key} {value!r}")
        max_args = raw.get("max_args")
        timeout = raw.get("timeout")
        return cls(
            name=name,
            path=path,
            args=list(args),
            description=str(raw.get("description") or ""),
            allow_args=bool(raw.get("allow_args", False)),
            max_args=int(max_args) if max_args is not None else None,
            timeout=float(timeout) if timeout is not None else None,
            user=raw.get("user"),
            group=raw.get("group"),
        )

    def argv(self, extra: list[str]) -> list[str]:
        argv = [self.path, *self.args, *extra]
        if self.user is None and self.group is None:
            return argv
        prefix = [SUDO, "-n"]
        if self.user is not None:
            prefix += ["-u", self.user]
        if self.group is not None:
            prefix += ["-g", self.group]
        return [*prefix, "--", *argv]


class RunbookBot(Plugin):
    async def start(self) -> None:
        self.config.load_and_update()

    @classmethod
    def get_config_class(cls) -> Type[BaseProxyConfig]:
        return Config

    def _read_file(self) -> dict[str, Any]:
        path = self.config["commands_file"]
        if not path:
            return {}
        try:
            with open(path) as f:
                data = json.load(f) if path.endswith(".json") else YAML(typ="safe").load(f)
        except OSError as e:
            raise CommandError(f"cannot read commands_file: {e}") from e
        except Exception as e:
            raise CommandError(f"cannot parse commands_file: {e}") from e
        data = data or {}
        if not isinstance(data, dict):
            raise CommandError("commands_file must contain a mapping")
        return data

    def _allowed(self, evt: MessageEvent, file: dict[str, Any]) -> bool:
        users = file.get("allowed_users", self.config["allowed_users"]) or []
        if evt.sender not in users:
            return False
        rooms = file.get("allowed_rooms", self.config["allowed_rooms"]) or []
        return not rooms or evt.room_id in rooms

    def _load_commands(self, file: dict[str, Any]) -> dict[str, Command]:
        raw: dict[str, Any] = dict(self.config["commands"] or {})
        if file:
            if FILE_KEYS & file.keys():
                file_cmds = file.get("commands") or {}
            else:
                file_cmds = file
            if not isinstance(file_cmds, dict):
                raise CommandError("commands_file: commands must be a mapping")
            raw.update(file_cmds)
        return {name: Command.parse(name, entry) for name, entry in raw.items()}

    async def _notice(self, evt: MessageEvent, plain: str, formatted: str) -> None:
        content = TextMessageEventContent(
            msgtype=MessageType.NOTICE,
            body=plain,
            format=Format.HTML,
            formatted_body=formatted,
        )
        await evt.reply(content)

    async def _list(self, evt: MessageEvent, commands: dict[str, Command]) -> None:
        if not commands:
            await evt.reply("No commands configured.")
            return
        prefix = self.config["command_prefix"]
        plain = [f"Usage: !{prefix} <name> [args...]"]
        items = []
        for cmd in sorted(commands.values(), key=lambda c: c.name):
            suffix = " [args...]" if cmd.allow_args else ""
            desc = f" - {cmd.description}" if cmd.description else ""
            plain.append(f"{cmd.name}{suffix}{desc}")
            items.append(
                f"<li><code>{html.escape(cmd.name + suffix)}</code>{html.escape(desc)}</li>"
            )
        formatted = (
            f"Usage: <code>!{html.escape(prefix)} &lt;name&gt; [args...]</code>"
            f"<ul>{''.join(items)}</ul>"
        )
        await self._notice(evt, "\n".join(plain), formatted)

    @command.new(name=lambda self: self.config["command_prefix"], require_subcommand=False)
    @command.argument("rest", pass_raw=True, required=False)
    async def run(self, evt: MessageEvent, rest: str | None) -> None:
        try:
            file = self._read_file()
        except CommandError as e:
            self.log.error("%s", e)
            if evt.sender in (self.config["allowed_users"] or []):
                await evt.reply(f"Configuration error: {e}")
            return
        if not self._allowed(evt, file):
            return
        try:
            commands = self._load_commands(file)
        except CommandError as e:
            await evt.reply(f"Configuration error: {e}")
            return

        try:
            words = shlex.split(rest or "")
        except ValueError as e:
            await evt.reply(f"Cannot parse arguments: {e}")
            return
        if not words or words == ["list"]:
            await self._list(evt, commands)
            return

        name, extra = words[0], words[1:]
        cmd = commands.get(name)
        if cmd is None:
            await evt.reply(f"Unknown command `{name}`. Try `!{self.config['command_prefix']} list`.")
            return
        if extra and not cmd.allow_args:
            await evt.reply(f"`{name}` does not accept arguments.")
            return
        if cmd.max_args is not None and len(extra) > cmd.max_args:
            await evt.reply(f"`{name}` accepts at most {cmd.max_args} argument(s).")
            return

        self.log.info("%s in %s runs %s %r", evt.sender, evt.room_id, name, extra)
        reaction = await evt.react("⏳")
        try:
            await self._execute(evt, cmd, extra)
        finally:
            try:
                await self.client.redact(evt.room_id, reaction)
            except Exception:
                self.log.debug("could not remove reaction", exc_info=True)

    async def _execute(self, evt: MessageEvent, cmd: Command, extra: list[str]) -> None:
        timeout = cmd.timeout or float(self.config["default_timeout"])
        env = {
            "PATH": SAFE_PATH,
            "LANG": "C.UTF-8",
            "RUNBOOK_SENDER": evt.sender,
            "RUNBOOK_ROOM": evt.room_id,
        }
        started = time.monotonic()
        try:
            proc = await asyncio.create_subprocess_exec(
                *cmd.argv(extra),
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT,
                env=env,
                start_new_session=True,
            )
        except OSError as e:
            await evt.reply(f"Failed to start `{cmd.name}`: {e}")
            return

        timed_out = False
        try:
            output, _ = await asyncio.wait_for(proc.communicate(), timeout)
        except asyncio.TimeoutError:
            timed_out = True
            output = b""
            await self._kill(proc)

        elapsed = time.monotonic() - started
        text = output.decode("utf-8", errors="replace").rstrip()
        limit = int(self.config["max_output"])
        if len(text) > limit:
            text = text[:limit] + f"\n... ({len(text) - limit} more characters truncated)"

        if timed_out:
            status = f"timed out after {timeout:g}s"
        elif proc.returncode == 0:
            status = "succeeded"
        else:
            status = f"exited with code {proc.returncode}"
        header = f"{cmd.name} {status} ({elapsed:.1f}s)"
        if not text:
            await self._notice(evt, header, f"<b>{html.escape(header)}</b>")
            return
        await self._notice(
            evt,
            f"{header}\n\n{text}",
            f"<b>{html.escape(header)}</b><pre><code>{html.escape(text)}</code></pre>",
        )

    async def _kill(self, proc: asyncio.subprocess.Process) -> None:
        for sig in (signal.SIGTERM, signal.SIGKILL):
            try:
                os.killpg(proc.pid, sig)
            except ProcessLookupError:
                return
            except PermissionError:
                try:
                    proc.send_signal(sig)
                except ProcessLookupError:
                    return
                except PermissionError:
                    self.log.warning("not permitted to signal process %s", proc.pid)
            try:
                await asyncio.wait_for(proc.wait(), 5)
                return
            except asyncio.TimeoutError:
                continue
        self.log.warning("process %s did not exit after SIGKILL", proc.pid)
