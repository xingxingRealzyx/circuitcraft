#!/bin/bash
# Build a public, ad-hoc signed Apple Silicon preview in an isolated directory.
set -euo pipefail
cd "$(dirname "$0")/.."
[[ $(uname -sm) == 'Darwin arm64' && $# == 2 ]] || {
  echo 'On Apple silicon, use bash release/macos.sh VERSION NEW_OUTPUT_DIR' >&2; exit 2;
}
export MACOSX_DEPLOYMENT_TARGET=13.0 COPYFILE_DISABLE=1
unset CARGO_TARGET_DIR PCBCRAFT_SUITE_LIBRARY_RECEIPT PCBCRAFT_LIBRARY_HOME PCBCRAFT_SPICE_LIBRARY CIRCUITCRAFT_BIN EMCRAFT_BIN
name=CircuitCraft
version=$1
base=$(cargo metadata --no-deps --locked --format-version 1 | python3 -c 'import json,sys; print(next(p["version"] for p in json.load(sys.stdin)["packages"] if p["name"]=="circuitcraft"))')
[[ ${version%-preview.*} == "$base" && $version =~ ^[0-9]+\.[0-9]+\.[0-9]+-preview\.[1-9][0-9]*$ ]] || {
  echo "Expected $base-preview.N" >&2; exit 2;
}
mkdir -p "$2"
output=$(cd "$2" && pwd -P)
[[ -z $(ls -A "$output") ]] || { echo 'Output must be empty' >&2; exit 1; }
stage=$(mktemp -d)
trap 'rm -rf "$stage"' EXIT
pkg="$stage/$name"
mkdir -p "$pkg"/{bin,examples}
# Keep the signed product separate from build tools, caches and user data.
cp LICENSE THIRD_PARTY_NOTICES.md INSTALL.md "$pkg/"
cp -R third-party "$pkg/"
printf '%s %s\nhttps://github.com/xingxingRealzyx/circuitcraft/tree/%s\n' \
  "$name" "$version" "$(git rev-parse HEAD)" > "$pkg/SOURCE.txt"
cp examples/orion-reset.cir "$pkg/examples/"
cargo build --locked --release
cp target/release/circuitcraft "$pkg/bin/"
for binary in "$pkg"/bin/*; do
  codesign --force --sign - "$binary"
done
[[ -z $(find "$pkg" -type l -print -quit) ]] || { echo 'No symlinks permitted' >&2; exit 1; }
zip="$name-$version-macos-arm64.zip"
ditto -c -k --keepParent --norsrc --noextattr --noqtn "$pkg" "$stage/$zip"
ditto -x -k "$stage/$zip" "$stage/verify"
installed="$stage/verify/$name"
while IFS= read -r -d '' file; do
  if [[ -x "$file" ]]; then
    [[ $(lipo -archs "$file") == arm64 ]]
    xcrun vtool -show-build "$file" | awk '$1=="minos"{ok=1; if ($2+0 > 13) exit 1} END {if (!ok) exit 1}'
    codesign --verify --strict "$file"
  fi
done < <(find "$installed" -type f -print0)

# Run only the re-extracted payload with an empty home directory.
mkdir "$stage/home"
(
  export HOME="$stage/home" GIT_TERMINAL_PROMPT=0
  cd "$installed"
  bin/circuitcraft solve examples/orion-reset.cir > "$stage/result.json"
  python3 -c 'import json,sys; assert json.load(open(sys.argv[1]))' "$stage/result.json"
)
(cd "$stage" && shasum -a 256 "$zip" > SHA256SUMS && shasum -a 256 -c SHA256SUMS)
mv "$stage/$zip" "$stage/SHA256SUMS" "$output/"
