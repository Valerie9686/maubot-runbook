{
  description = "Runbook maubot plugin";

  inputs.nixpkgs.url = "github:nixos/nixpkgs/nixos-unstable";

  outputs =
    { self, nixpkgs }:
    let
      inherit (nixpkgs) lib;

      systems = [
        "x86_64-linux"
        "aarch64-linux"
      ];

      forAllSystems =
        f:
        lib.genAttrs systems (
          system:
          f (
            import nixpkgs {
              inherit system;
              config.permittedInsecurePackages = [ "olm-3.2.16" ];
            }
          )
        );

      version =
        let
          matches = map (builtins.match "version:[[:space:]]*[\"']?([^\"'[:space:]]+).*") (
            lib.splitString "\n" (builtins.readFile ./maubot.yaml)
          );
        in
        builtins.head (lib.findFirst (m: m != null) (throw "no version in maubot.yaml") matches);
    in
    {
      packages = forAllSystems (pkgs: {
        runbook = lib.makeOverridable (
          {
            base_config ? null,
          }:
          pkgs.maubot.plugins.buildMaubotPlugin {
            pname = "cat.ori.runbook";
            inherit version;
            src = lib.fileset.toSource {
              root = ./.;
              fileset = lib.fileset.unions [
                ./maubot.yaml
                ./base-config.yaml
                ./runbook
              ];
            };
            meta = {
              description = "Runbook plugin for maubot";
              license = lib.licenses.mit;
              platforms = systems;
            };
            inherit base_config;
          }
        ) { };
        default = self.packages.${pkgs.stdenv.hostPlatform.system}.runbook;
      });

      devShells = forAllSystems (pkgs: {
        default = pkgs.mkShell {
          packages = [
            pkgs.maubot
            pkgs.python3
          ];
        };
      });

      formatter = forAllSystems (pkgs: pkgs.nixfmt-tree);

      nixosModules = {
        runbook = import ./nix/module.nix self;
        default = self.nixosModules.runbook;
      };

      checks = forAllSystems (
        pkgs:
        let
          inherit (pkgs.stdenv.hostPlatform) system;
          test = nixpkgs.lib.nixosSystem {
            modules = [
              self.nixosModules.default
              {
                nixpkgs.hostPlatform = system;
                nixpkgs.config.permittedInsecurePackages = [ "olm-3.2.16" ];
                boot.isContainer = true;
                system.stateVersion = "26.05";
                services.maubot.enable = true;
                services.maubot.runbook = {
                  enable = true;
                  allowedUsers = [ "@admin:example.org" ];
                  commands = {
                    uptime = {
                      path = "/run/current-system/sw/bin/uptime";
                      description = "Show uptime";
                    };
                    backup = {
                      path = "/run/current-system/sw/bin/restic";
                      args = [ "backup" ];
                      allowArgs = true;
                      maxArgs = 2;
                      timeout = 600;
                      user = "backup";
                      group = "backup";
                    };
                    logs = {
                      path = "/run/current-system/sw/bin/journalctl";
                      group = "systemd-journal";
                    };
                  };
                };
              }
            ];
          };
          inherit (test) config;
          plugin = lib.findFirst (
            p: p.pname or "" == "cat.ori.runbook"
          ) (throw "runbook plugin missing") config.services.maubot.plugins;
        in
        {
          module-eval =
            assert lib.all (a: a.assertion) config.assertions;
            pkgs.runCommand "runbook-module-eval"
              {
                nativeBuildInputs = [ pkgs.unzip ];
                commandsJson = config.environment.etc."maubot-runbook/commands.json".text;
                passAsFile = [ "commandsJson" ];
                sudoers = config.environment.etc.sudoers.source;
              }
              ''
                echo "== commands.json"; cat "$commandsJsonPath"; echo
                echo "== sudoers (runbook rules)"; grep maubot "$sudoers"
                echo "== base-config.yaml"; unzip -p ${plugin}/lib/maubot-plugins/*.mbp base-config.yaml
                mkdir $out
                cp "$commandsJsonPath" $out/commands.json
                cp "$sudoers" $out/sudoers
                unzip -p ${plugin}/lib/maubot-plugins/*.mbp base-config.yaml > $out/base-config.yaml
              '';
        }
      );
    };
}
