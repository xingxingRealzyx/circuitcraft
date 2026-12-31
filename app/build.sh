#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/.."
export MACOSX_DEPLOYMENT_TARGET=13.0 COPYFILE_DISABLE=1
name=desktop
opts=(-O)
if [[ "${1:-}" == "--test" ]]; then
    name=desktop-test
    opts=(-Onone -DWORKBENCH_TEST)
elif [[ $# != 0 ]]; then
    echo 'usage: app/build.sh [--test]' >&2; exit 2
fi
target="${CARGO_TARGET_DIR:-$PWD/target}"
dest="$target/$name"
mkdir -p "$dest"
cargo build --release --locked
stage="$(mktemp -d "$dest/.stage-XXXXXX")"
trap 'rm -rf "$stage"' EXIT
bundle="$stage/CircuitCraft.app"
contents="$bundle/Contents"
res="$contents/Resources"
mkdir -p "$contents"/{Helpers,MacOS} "$res"/{ui,examples}
cp app/Info.plist "$contents/"
cp "$target/release/circuitcraft" "$contents/Helpers/"
expected="$(plutil -extract CFBundleShortVersionString raw "$contents/Info.plist")"
[[ $("$contents/Helpers/circuitcraft" --version) == "circuitcraft $expected" ]] || {
    echo "The package version and the bundled CLI differ." >&2; exit 1
}
cp LICENSE THIRD_PARTY_NOTICES.md app/probes.json "$res/"
mkdir "$res/third-party"
cp third-party/*.txt "$res/third-party/"
cp ui/*.js ui/*.html ui/*.css "$res/ui/"
while IFS= read -r example; do
    cp "examples/$example" "$res/examples/"
done < app/examples.txt
app/compile-swift.sh -swift-version 5 app/Icon.swift -o "$stage/icon"
"$stage/icon" "$stage/CircuitCraft.iconset"
iconutil -c icns "$stage/CircuitCraft.iconset" -o "$res/CircuitCraft.icns"
app/compile-swift.sh -target "$(uname -m)-apple-macosx13.0" "${opts[@]}" -swift-version 5 \
    app/main.swift app/Appearance.swift app/Solver.swift app/Compatibility.swift -o "$contents/MacOS/CircuitCraft"
codesign --force --sign - --identifier com.xingxingrealzyx.circuitcraft.cli "$contents/Helpers/circuitcraft"
codesign --force --sign - "$bundle"
codesign --verify --strict --deep "$bundle"
if [[ -e "$dest/CircuitCraft.app" ]]; then
    [[ "$(plutil -extract CFBundleIdentifier raw "$dest/CircuitCraft.app/Contents/Info.plist")" == com.xingxingrealzyx.circuitcraft ]]
    mv "$dest/CircuitCraft.app" "$stage/old.app"
fi
if ! mv "$bundle" "$dest"; then
    if [[ -d "$stage/old.app" ]]; then mv "$stage/old.app" "$dest/CircuitCraft.app"; fi
    exit 1
fi
echo "$dest/CircuitCraft.app"
