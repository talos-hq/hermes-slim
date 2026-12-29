# nix/desktop.nix — Native Hermes Desktop app (apps/desktop-native)
#
# Builds the `hermes-desktop` Rust binary from apps/desktop-native/Cargo.lock
# and wraps it with HERMES_DESKTOP_HERMES defaulting to the Nix-built `hermes`
# executable (plus Linux graphics/windowing runtime libraries for dlopen).
{
  lib,
  stdenv,
  rustPlatform,
  makeWrapper,
  libGL,
  libxkbcommon,
  wayland,
  libx11,
  libxcursor,
  libxi,
  libxrandr,
  hermesAgent,
}:
let
  manifest = lib.importTOML ../apps/desktop-native/Cargo.toml;
  runtimeLibs = lib.optionals stdenv.hostPlatform.isLinux [
    libGL
    libxkbcommon
    wayland
    libx11
    libxcursor
    libxi
    libxrandr
  ];
in
rustPlatform.buildRustPackage {
  pname = manifest.package.name;
  version = manifest.package.version;

  src = lib.fileset.toSource {
    root = ../apps/desktop-native;
    fileset = lib.fileset.unions [
      ../apps/desktop-native/Cargo.toml
      ../apps/desktop-native/Cargo.lock
      ../apps/desktop-native/assets
      ../apps/desktop-native/fixtures
      ../apps/desktop-native/src
      ../apps/desktop-native/testdata
    ];
  };

  cargoLock = {
    lockFile = ../apps/desktop-native/Cargo.lock;
    outputHashes = {
      "kernal-api-0.1.50" = "sha256-FEISyENfXx9fJhHXmrwL+AbnbIpe6HnIwdcyMQYBWks=";
    };
  };

  nativeBuildInputs = [ makeWrapper ];

  postFixup = ''
    wrapProgram "$out/bin/hermes-desktop" \
      --set-default HERMES_DESKTOP_HERMES "${lib.getExe hermesAgent}" \
      ${lib.optionalString stdenv.hostPlatform.isLinux ''--prefix LD_LIBRARY_PATH : "${lib.makeLibraryPath runtimeLibs}"''}
  '';

  meta = {
    description = manifest.package.description;
    homepage = "https://github.com/NousResearch/hermes-agent";
    mainProgram = "hermes-desktop";
    license = lib.licenses.mit;
    platforms = lib.platforms.unix;
  };
}
