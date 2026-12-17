{
  description = "8BitDo Ultimate 2C Wireless Firmware Patcher";
  inputs = {
    nixpkgs.url = "github:NixOS/nixpkgs/nixpkgs-unstable";
    treefmt-nix = {
      url = "github:numtide/treefmt-nix";
      inputs.nixpkgs.follows = "nixpkgs";
    };
  };

  outputs = {
    self,
    nixpkgs,
    treefmt-nix,
  }: let
    system = "x86_64-linux";
    pkgs = nixpkgs.legacyPackages.${system};
    inherit (pkgs.lib) fileset;

    treefmt =
      (treefmt-nix.lib.evalModule pkgs {
        projectRootFile = "flake.nix";
        programs.alejandra.enable = true;
        programs.ruff-format.enable = true;
      }).config.build;

    package = pkgs.python3Packages.buildPythonApplication {
      pname = "u2cdo";
      version = (fromTOML (builtins.readFile ./pyproject.toml)).project.version;
      pyproject = true;
      src = fileset.toSource {
        root = ./.;
        fileset = fileset.unions [
          ./pyproject.toml
          (fileset.fileFilter (file: file.hasExt "py") ./u2cdo)
          (fileset.fileFilter (file: file.hasExt "py") ./tests)
        ];
      };

      build-system = [pkgs.python3Packages.setuptools];
      makeWrapperArgs = ["--prefix" "PATH" ":" (pkgs.lib.makeBinPath [pkgs.systemd])];
      installCheckPhase = "python -m unittest discover -s tests";
      pythonImportsCheck = ["u2cdo.cli"];
      meta.mainProgram = "u2cdo";
    };
  in {
    packages.${system}.default = package;

    formatter.${system} = treefmt.wrapper;

    checks.${system} = {
      default = package;
      formatting = treefmt.check self;
      quality =
        pkgs.runCommand "u2cdo-quality" {
          nativeBuildInputs = [pkgs.ruff pkgs.basedpyright pkgs.python3];
        } ''
          cd ${self}
          ruff check --no-cache
          basedpyright --warnings
          touch "$out"
        '';
    };

    devShells.${system}.default = pkgs.mkShellNoCC {
      inputsFrom = [treefmt.devShell];
      packages = [pkgs.python3 pkgs.basedpyright pkgs.systemd];
    };
  };
}
