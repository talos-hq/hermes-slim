#!/bin/sh
# Build standalone zstd decompressors for clients without zstd.
#
#   sh slim/build_zstd.sh OUT_DIR [TARGET ...]
#
# When `soldr` is available on Linux x64, cross-compiles every requested target
# (default: linux-x64, linux-arm64, darwin-arm64, darwin-x64, win32-x64) with
# `soldr cc --target <triple>` and verifies each output's Mach-O / static ELF /
# PE headers with slim/binary_headers.py (no otool or target OS required).
# Without `soldr` (e.g. Alpine or macOS native legs), falls back to building
# the host target natively.
set -eu
out="$1"
shift || true

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
export MACOSX_DEPLOYMENT_TARGET=11.0
version=1.5.7
sha256=eb33e51f49a15e023950cd7825ca74a4a2b43db8354825ac24fc1b7ee09e6fa3

sha256_file() { (shasum -a 256 "$1" 2>/dev/null || sha256sum "$1") | cut -d' ' -f1; }

find_python() {
  for py in python3 python; do
    if command -v "$py" >/dev/null 2>&1; then
      echo "$py"
      return 0
    fi
  done
  echo "python3 not found" >&2
  return 1
}

triple_for_target() {
  case "$1" in
    darwin-arm64) echo "aarch64-apple-darwin" ;;
    darwin-x64)   echo "x86_64-apple-darwin" ;;
    linux-x64)    echo "x86_64-unknown-linux-musl" ;;
    linux-arm64)  echo "aarch64-unknown-linux-musl" ;;
    win32-x64)    echo "x86_64-pc-windows-msvc" ;;
    *) echo "unsupported zstd target: $1" >&2; return 1 ;;
  esac
}

output_name_for_target() {
  case "$1" in
    win32-*) echo "zstd-$1.exe" ;;
    *)       echo "zstd-$1" ;;
  esac
}

work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
curl -fsSL -o "$work/zstd.tar.gz" "https://github.com/facebook/zstd/releases/download/v$version/zstd-$version.tar.gz"
[ "$sha256" = "$(sha256_file "$work/zstd.tar.gz")" ] || { echo "zstd source sha256 mismatch" >&2; exit 1; }
mkdir -p "$out"

PY="$(find_python)"
jobs="$(nproc 2>/dev/null || sysctl -n hw.ncpu 2>/dev/null || echo 4)"

build_with_soldr() {
  target="$1"
  triple="$(triple_for_target "$target")"
  name="$(output_name_for_target "$target")"
  src="$work/src-$target"
  mkdir -p "$src"
  tar -xzf "$work/zstd.tar.gz" -C "$src"
  # win32: the MSVC-target headers declare SSE2 intrinsics as external functions, so zstd's
  # SSE2 copy path leaves _mm_loadu_si128/_mm_storeu_si128 undefined at lld-link time (#213).
  # ZSTD_NO_INTRINSICS selects zstd's scalar path; decompressor speed is irrelevant here.
  moreflags=""
  case "$target" in
    linux-*) ldflags="-static"; ext="" ;;
    win32-*) ldflags=""; ext=".exe"; moreflags="-DZSTD_NO_INTRINSICS" ;;
    darwin-*) ldflags=""; ext="" ;;
  esac
  # Wrapper script so `make` passes a single CC token without word-splitting flags.
  cc_wrap="$work/cc-$target.sh"
  cat > "$cc_wrap" <<EOF
#!/bin/sh
exec soldr cc --target "$triple" "\$@"
EOF
  chmod +x "$cc_wrap"
  make -C "$src/zstd-$version/programs" -j"$jobs" zstd-decompress \
    CC="$cc_wrap" LDFLAGS="$ldflags" EXT="$ext" MOREFLAGS="$moreflags" \
    HAVE_ZLIB=0 HAVE_LZMA=0 HAVE_LZ4=0 >/dev/null
  built="$src/zstd-$version/programs/zstd-decompress$ext"
  [ -f "$built" ] || built="$src/zstd-$version/programs/zstd-decompress"
  cp "$built" "$out/$name"
  case "$target" in
    linux-*|darwin-*) chmod +x "$out/$name" ;;
  esac
  "$PY" "$SCRIPT_DIR/binary_headers.py" --target "$target" --minos "$MACOSX_DEPLOYMENT_TARGET" "$out/$name"
  printf '%s  %s\n' "$(sha256_file "$out/$name")" "$name" > "$out/$name.sha256"
  if [ "$target" = "linux-x64" ] && [ "$(uname -s)-$(uname -m)" = "Linux-x86_64" ]; then
    "$out/$name" -V
  fi
}

build_native() {
  case "$(uname -s)-$(uname -m)" in
    Darwin-arm64)  target=darwin-arm64; ldflags= ;;
    Darwin-x86_64) target=darwin-x64;   ldflags= ;;
    Linux-x86_64)  target=linux-x64;    ldflags=-static ;;
    Linux-aarch64) target=linux-arm64;  ldflags=-static ;;
    *) echo "unsupported decompressor build host" >&2; exit 1 ;;
  esac
  src="$work/src-native"
  mkdir -p "$src"
  tar -xzf "$work/zstd.tar.gz" -C "$src"
  make -C "$src/zstd-$version/programs" -j"$jobs" zstd-decompress LDFLAGS="$ldflags" \
    HAVE_ZLIB=0 HAVE_LZMA=0 HAVE_LZ4=0 >/dev/null
  strip -o "$out/zstd-$target" "$src/zstd-$version/programs/zstd-decompress"
  "$PY" "$SCRIPT_DIR/binary_headers.py" --target "$target" --minos "$MACOSX_DEPLOYMENT_TARGET" "$out/zstd-$target"
  printf '%s  %s\n' "$(sha256_file "$out/zstd-$target")" "zstd-$target" > "$out/zstd-$target.sha256"
  "$out/zstd-$target" -V
}

if command -v soldr >/dev/null 2>&1 && [ "$(uname -s)-$(uname -m)" = "Linux-x86_64" ]; then
  if [ "$#" -eq 0 ] || [ "${1:-}" = "all" ]; then
    set -- linux-x64 linux-arm64 darwin-arm64 darwin-x64 win32-x64
  fi
  for t in "$@"; do
    build_with_soldr "$t"
  done
else
  build_native
fi
