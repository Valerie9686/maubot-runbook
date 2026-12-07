# maubot-runbook

A [maubot](https://github.com/maubot/maubot) plugin that runs a fixed list of named scripts with arguments from Matrix messages. Each script can run as a different Unix user/group, so filesystem ACLs decide what it may touch.

```
!run list
!run backup --dry-run
!run restart-service "my unit"
```

Arguments are split shell-style (`shlex`) and passed straight to the program as argv. No shell is ever involved.

## Configuration

| key               | default | meaning                                                                                                                                                                                                                                                                                          |
|-------------------|---------|--------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------|
| `allowed_users`   | `[]`    | Matrix IDs that may run commands. Everyone else is ignored.                                                                                                                                                                                                                                      |
| `allowed_rooms`   | `[]`    | Room IDs where commands are accepted. Empty means any room.                                                                                                                                                                                                                                      |
| `command_prefix`  | `run`   | The bot command (`!run`). Takes effect after an instance reload.                                                                                                                                                                                                                                 |
| `default_timeout` | `60`    | Seconds before a run is killed.                                                                                                                                                                                                                                                                  |
| `max_output`      | `4000`  | Characters of combined stdout/stderr posted back.                                                                                                                                                                                                                                                |
| `commands_file`   | `null`  | Optional YAML or JSON file. It can hold `commands`, `allowed_users` and `allowed_rooms`, or just the commands mapping itself. It is re-read on every message: its commands override inline ones with the same name, and `allowed_users`/`allowed_rooms` in the file replace the instance values. |
| `commands`        | `{}`    | Inline commands.                                                                                                                                                                                                                                                                                 |

Per command:

| key              | default           | meaning                                                                                                         |
|------------------|-------------------|-----------------------------------------------------------------------------------------------------------------|
| `path`           | required          | Absolute path of the program.                                                                                   |
| `args`           | `[]`              | Fixed arguments placed before the user's arguments.                                                             |
| `description`    | `""`              | Shown in `!run list`.                                                                                           |
| `allow_args`     | `false`           | Whether the user may pass arguments.                                                                            |
| `max_args`       | unlimited         | Maximum number of user arguments.                                                                               |
| `timeout`        | `default_timeout` | Per-command timeout in seconds.                                                                                 |
| `user` / `group` | unset             | Run as this Unix user and/or group through `sudo -n`. If both are unset, the command runs as the `maubot` user. |

```yaml
commands:
  backup:
    path: /etc/runbook/backup.sh
    description: Run a backup now
    allow_args: true
    max_args: 1
    timeout: 900
    user: backup
    group: backup
  disk:
    path: /run/current-system/sw/bin/df
    args: ["-h"]
```

maubot copies `base-config.yaml` into its database once, when the instance is created. To manage commands declaratively, point `commands_file` at a file generated by Nix:

```nix
environment.etc."maubot-runbook/commands.json".text = builtins.toJSON {
  commands.disk = { path = "${pkgs.coreutils}/bin/df"; args = [ "-h" ]; };
};
```

## Running as other users/groups

A command with `user` and/or `group` runs as `/run/wrappers/bin/sudo -n [-u USER] [-g GROUP] -- PATH ARGS...`. Each identity needs a matching sudo rule for the `maubot` user. Without one, `-n` makes the command fail immediately instead of waiting for a password.

```nix
security.sudo.extraRules = [
  {
    users = [ "maubot" ];
    runAs = "backup:backup";            # must match the command's user:group
    commands = [ { command = "/etc/runbook/backup.sh"; options = [ "NOPASSWD" ]; } ];
  }
  {
    users = [ "maubot" ];
    runAs = "maubot:media";             # group only: -g media keeps the maubot user
    commands = [ { command = "/etc/runbook/fix-perms.sh"; options = [ "NOPASSWD" ]; } ];
  }
];
```

Allow only the exact script paths. Don't use wildcards, and don't allow interpreters such as `bash` or `python` directly.

## Environment

The process gets `PATH=/run/wrappers/bin:/run/current-system/sw/bin`, `LANG=C.UTF-8`, `RUNBOOK_SENDER` and `RUNBOOK_ROOM`, and stdin is `/dev/null`. sudo resets the environment, so commands run through sudo don't see the `RUNBOOK_*` variables.

## Security notes

- Every allowed user can run every configured command, so keep `allowed_users` small. Restricting `allowed_rooms` to an encrypted room is a good idea.
- Scripts receive the arguments verbatim. Validate them in the script, especially when it runs as root.
- If a run times out under sudo, the bot may not be allowed to signal the process, so it can keep running after the timeout is reported.

## NixOS module

```nix
{
  inputs.maubot-runbook.url = "git+file:///home/ori/code/maubot-runbook";
  # in the host config:
  imports = [ inputs.maubot-runbook.nixosModules.default ];
  nixpkgs.config.permittedInsecurePackages = [ "olm-3.2.16" ];  # required by maubot

  services.maubot.enable = true;
  services.maubot.runbook = {
    enable = true;
    allowedUsers = [ "@me:example.org" ];
    allowedRooms = [ "!abc:example.org" ];
    commands = {
      uptime = { path = "/run/current-system/sw/bin/uptime"; description = "Show uptime"; };
      backup = {
        path = "/run/current-system/sw/bin/restic";
        args = [ "backup" ];
        allowArgs = true;
        maxArgs = 2;
        timeout = 600;
        user = "backup";
        group = "backup";
      };
      logs = { path = "/run/current-system/sw/bin/journalctl"; group = "systemd-journal"; };
    };
  };
}
```

The module writes `/etc/maubot-runbook/commands.json`. The plugin re-reads that file on every message, so a rebuild changes commands and allowed users/rooms immediately. The module also adds the plugin to `services.maubot.plugins`, with a base config pointing at that file. It creates one sudo rule for each command that sets `user` and/or `group`, restricted to that exact path and identity.

`commandPrefix`, `defaultTimeout` and `maxOutput` only go into the base config, so they apply to instances created afterwards. Change them on an existing instance in the maubot web UI.

## Building

```
nix build                  # result/lib/maubot-plugins/cat.ori.runbook-v0.1.0.mbp
nix develop -c mbc build   # same, without Nix packaging
```

Upload the `.mbp` in the maubot web UI, or add the package to `services.maubot.plugins`.
