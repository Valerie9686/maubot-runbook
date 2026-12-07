# maubot depends on olm-3.2.16, which nixpkgs marks insecure. The host must set
# nixpkgs.config.permittedInsecurePackages = [ "olm-3.2.16" ];
self:
{
  config,
  lib,
  pkgs,
  ...
}:
let
  inherit (lib)
    mkEnableOption
    mkIf
    mkOption
    types
    ;

  cfg = config.services.maubot.runbook;

  commandsFile = "/etc/maubot-runbook/commands.json";

  pathString = p: "${p}";

  commandModule = types.submodule {
    options = {
      path = mkOption {
        type = types.either types.str types.path;
        description = "Absolute path of the executable to run.";
      };
      args = mkOption {
        type = types.listOf types.str;
        default = [ ];
        description = "Fixed arguments passed before any user-supplied arguments.";
      };
      description = mkOption {
        type = types.str;
        default = "";
        description = "Description shown in the command list.";
      };
      allowArgs = mkOption {
        type = types.bool;
        default = false;
        description = "Whether users may pass extra arguments.";
      };
      maxArgs = mkOption {
        type = types.nullOr types.int;
        default = null;
        description = "Maximum number of user-supplied arguments.";
      };
      timeout = mkOption {
        type = types.nullOr types.int;
        default = null;
        description = "Timeout in seconds. Falls back to `defaultTimeout`.";
      };
      user = mkOption {
        type = types.nullOr types.str;
        default = null;
        description = "Run the command as this user via sudo.";
      };
      group = mkOption {
        type = types.nullOr types.str;
        default = null;
        description = "Run the command with this group via sudo.";
      };
    };
  };

  commandsJson = {
    allowed_users = cfg.allowedUsers;
    allowed_rooms = cfg.allowedRooms;
    commands = lib.mapAttrs (
      _: c:
      lib.filterAttrs (_: v: v != null) {
        path = pathString c.path;
        inherit (c)
          args
          description
          timeout
          user
          group
          ;
        allow_args = c.allowArgs;
        max_args = c.maxArgs;
      }
    ) cfg.commands;
  };

  sudoCommands = lib.filterAttrs (_: c: c.user != null || c.group != null) cfg.commands;

  runAs =
    c:
    if c.user != null && c.group != null then
      "${c.user}:${c.group}"
    else if c.user != null then
      c.user
    else
      ":${c.group}";
in
{
  options.services.maubot.runbook = {
    enable = mkEnableOption "the runbook maubot plugin";

    package = mkOption {
      type = types.package;
      default = self.packages.${pkgs.stdenv.hostPlatform.system}.default;
      defaultText = lib.literalExpression "runbook.packages.\${pkgs.stdenv.hostPlatform.system}.default";
      description = "The runbook plugin package. Must accept `.override { base_config = ...; }`.";
    };

    allowedUsers = mkOption {
      type = types.listOf types.str;
      example = [ "@admin:example.org" ];
      description = "Matrix IDs allowed to run commands.";
    };

    allowedRooms = mkOption {
      type = types.listOf types.str;
      default = [ ];
      description = "Room IDs where commands are accepted. Empty means any room.";
    };

    commandPrefix = mkOption {
      type = types.str;
      default = "run";
      description = "Bot command prefix, e.g. `run` for `!run <name>`.";
    };

    defaultTimeout = mkOption {
      type = types.int;
      default = 60;
      description = "Default command timeout in seconds.";
    };

    maxOutput = mkOption {
      type = types.int;
      default = 4000;
      description = "Maximum number of output characters posted back.";
    };

    commands = mkOption {
      type = types.attrsOf commandModule;
      default = { };
      description = "Commands the bot may run, keyed by name.";
    };

    commandsFile = mkOption {
      type = types.str;
      default = commandsFile;
      readOnly = true;
      description = "Path of the generated commands file read by the plugin.";
    };
  };

  config = mkIf cfg.enable {
    assertions = [
      {
        assertion = config.services.maubot.enable;
        message = "services.maubot.runbook requires services.maubot.enable = true.";
      }
    ]
    ++ lib.mapAttrsToList (name: c: {
      assertion = lib.hasPrefix "/" (pathString c.path);
      message = "services.maubot.runbook.commands.${name}.path must be absolute, got \"${pathString c.path}\".";
    }) cfg.commands
    ++ map (name: {
      assertion = builtins.match "[A-Za-z0-9_.-]+" name != null;
      message = "services.maubot.runbook.commands: invalid command name \"${name}\", must match ^[A-Za-z0-9_.-]+$.";
    }) (lib.attrNames cfg.commands);

    environment.etc."maubot-runbook/commands.json".text = builtins.toJSON commandsJson;

    services.maubot.plugins = [
      (cfg.package.override {
        base_config = {
          allowed_users = cfg.allowedUsers;
          allowed_rooms = cfg.allowedRooms;
          command_prefix = cfg.commandPrefix;
          default_timeout = cfg.defaultTimeout;
          max_output = cfg.maxOutput;
          commands_file = commandsFile;
          commands = { };
        };
      })
    ];

    security.sudo.extraRules = lib.mapAttrsToList (_: c: {
      users = [ "maubot" ];
      runAs = runAs c;
      commands = [
        {
          command = pathString c.path;
          options = [ "NOPASSWD" ];
        }
      ];
    }) sudoCommands;
  };
}
