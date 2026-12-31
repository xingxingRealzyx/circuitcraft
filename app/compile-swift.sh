#!/bin/bash
# Some Command Line Tools upgrades leave two identical declarations of
# SwiftBridging. Mask only the redundant map for this compiler invocation.
set -euo pipefail
compiler="$(xcrun --find swiftc)"
headers="${compiler%/bin/swiftc}/include/swift"
old="$headers/module.modulemap"
current="$headers/bridging.modulemap"
if [[ -r "$old" && -r "$current" ]] && grep -q '^module SwiftBridging ' "$old" &&
    cmp -s <(sed '/^\/\//d' "$old") <(sed '/^\/\//d' "$current"); then
    out="$(mktemp -d)"
    trap 'rm -rf "$out"' EXIT
    : > "$out/empty.modulemap"
    python3 - "$old" "$out/empty.modulemap" > "$out/swift.json" <<'PY'
import json
import sys
print(json.dumps({"version": 0, "roots": [
    {"type": "file", "name": sys.argv[1], "external-contents": sys.argv[2]}
]}))
PY
    set -- -vfsoverlay "$out/swift.json" "$@"
fi
/usr/bin/swiftc "$@"
