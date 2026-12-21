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

    tc32 = let
      revision = "8ec375bb95ef63b6d0a4b18008913c03e7928710";
      installTool = path: hash: let
        binary = pkgs.fetchurl {
          inherit hash;
          url = "https://raw.githubusercontent.com/flyskywhy/tc32/${revision}/${path}";
        };
      in ''install -Dm755 ${binary} "$out/${path}"'';
    in
      pkgs.stdenvNoCC.mkDerivation {
        pname = "tc32-elf";
        version = "4.5.1-1.5";
        dontUnpack = true;
        dontStrip = true;
        nativeBuildInputs = [pkgs.autoPatchelfHook];
        buildInputs = [pkgs.glibc pkgs.zlib];
        installPhase = ''
          ${installTool "bin/tc32-elf-gcc" "sha256-o38AE+KjNZYkOE0BiMPc6PZf+DQhyEItJN5tVBGKHcg="}
          ${installTool "lib/gcc/tc32-elf/4.5.1.tc32-elf-1.5/cc1" "sha256-SIw7Lj1TyWzVdn2BREj4DSNNJNJ2W8hrrBiVyDVeHg0="}
          ${installTool "bin/tc32-elf-as" "sha256-R4fR5u4ShEOaRwypu5gC3YkvLYaldbw4zm/9XMUs5OE="}
          ${installTool "bin/tc32-elf-ld" "sha256-alEF9IuYI6FEdFnctty3Szk8W8SIRlfuFiEECSQ1mLM="}
          ${installTool "bin/tc32-elf-objcopy" "sha256-xa8ZUzRV+6XyOxveznOvRhITqQrJLW2xJQFz1XQoOps="}
          ${installTool "bin/tc32-elf-objdump" "sha256-j1x4eaMrgkdXFNnO+Pv3v5TYpoWzd8o8B9yfYZNxP48="}
          mkdir -p "$out/tc32-elf/bin"
          ln -s ../../bin/tc32-elf-as "$out/tc32-elf/bin/as"
        '';
      };

    treefmt =
      (treefmt-nix.lib.evalModule pkgs {
        projectRootFile = "flake.nix";
        programs.alejandra.enable = true;
        programs.clang-format.enable = true;
        programs.ruff-format.enable = true;
      }).config.build;

    cliSource = fileset.fileFilter (file: file.hasExt "py") ./u2cdo;

    firmwarePython = pkgs.python3.withPackages (_: [pkgs.hid-tools]);

    firmware = pkgs.stdenv.mkDerivation {
      pname = "u2cdo-firmware";
      version = "1.09";
      src = fileset.toSource {
        root = ./.;
        fileset = fileset.unions [./firmware ./LICENSE ./README.md cliSource];
      };

      nativeBuildInputs = [tc32 firmwarePython];
      makeFlags = ["-C" "firmware"];
      doCheck = true;
      checkTarget = "check";
      dontFixup = true;
      installPhase = ''
        mkdir -p "$out"
        cp build/firmware/*.{bin,dis,elf} firmware/outputs.sha256 LICENSE README.md "$out/"
      '';
      meta.license = pkgs.lib.licenses.gpl3Plus;
    };

    package = pkgs.python3Packages.buildPythonApplication {
      pname = "u2cdo";
      version = (fromTOML (builtins.readFile ./pyproject.toml)).project.version;
      pyproject = true;
      src = fileset.toSource {
        root = ./.;
        fileset = fileset.unions [
          ./pyproject.toml
          ./LICENSE
          ./README.md
          cliSource
          (fileset.fileFilter (file: file.hasExt "py") ./tests)
        ];
      };

      build-system = [pkgs.python3Packages.setuptools];
      makeWrapperArgs = ["--prefix" "PATH" ":" (pkgs.lib.makeBinPath [pkgs.systemd])];
      installCheckPhase = "python -m unittest discover -s tests";
      pythonImportsCheck = ["u2cdo.cli"];
      meta.license = pkgs.lib.licenses.gpl3Plus;
      meta.mainProgram = "u2cdo";
    };
  in {
    packages.${system} = {
      default = package;
      inherit tc32 firmware;
    };

    formatter.${system} = treefmt.wrapper;

    checks.${system} = {
      default = package;
      inherit firmware;
      formatting = treefmt.check self;
      quality =
        pkgs.runCommand "u2cdo-quality" {
          nativeBuildInputs = [pkgs.ruff pkgs.basedpyright firmwarePython];
        } ''
          cd ${self}
          ruff check --no-cache
          basedpyright --warnings
          touch "$out"
        '';
    };

    devShells.${system}.default = pkgs.mkShell {
      inputsFrom = [treefmt.devShell];
      packages = [firmwarePython pkgs.basedpyright pkgs.systemd pkgs.gnumake tc32];
    };
  };
}
