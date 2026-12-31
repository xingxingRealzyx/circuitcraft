"""Collect notices from both locked Cargo graphs without downloading or building."""
import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
MANIFESTS = (ROOT / "Cargo.toml", ROOT / "app/windows/Cargo.toml")
TARGETS = ("x86_64-pc-windows-gnu", "x86_64-pc-windows-msvc")
REGISTRY = "registry+https://github.com/rust-lang/crates.io-index"
NAMES = re.compile(r"(licen[cs]e|notice|copying|copyright|unlicense)([._-].*)?", re.I)

# The published crates omit their repository-level LICENSE. The exact versions
# below are also indexed in PCBCraft's THIRD_PARTY_NOTICES.md, 008f1b11c6d1.txt.
# Keep a local copy to make this script independent of any sibling repository.
WEBVIEW = {("webview2-com", "0.38.2"), ("webview2-com-macros", "0.8.1"),
           ("webview2-com-sys", "0.38.2")}
UPSTREAM = "https://github.com/wravery/webview2-rs"
MIT_TEXT = """MIT License

Copyright (c) 2021 Bill Avery

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
"""


def require(test, message):
    if not test:
        raise ValueError(message)


def metadata(path, target):
    args = ["cargo", "metadata", "--locked", "--offline", "--format-version", "1",
            "--filter-platform", target, "--manifest-path", str(path)]
    result = subprocess.run(args, cwd=ROOT, env=dict(os.environ, CARGO_NET_OFFLINE="true"),
                            stdout=subprocess.PIPE, timeout=90, check=True)
    return json.loads(result.stdout)


def dependencies(graph):
    """Include build and proc-macro dependencies. Ignore dev-only paths."""
    packages = {p["id"]: p for p in graph["packages"]}
    resolution = graph["resolve"]
    nodes = {node["id"]: node["deps"] for node in resolution["nodes"]}
    root = resolution["root"]
    queue = [root]
    visited = set()
    while queue:
        key = queue.pop()
        if key in visited:
            continue
        visited.add(key)
        for edge in nodes[key]:
            if any(dep["kind"] != "dev" for dep in edge["dep_kinds"]):
                queue.append(edge["pkg"])
        if key != root:
            package = packages[key]
            require(package["source"] == REGISTRY, "unreviewed source for " + package["name"])
            yield package


def texts(package):
    directory = Path(package["manifest_path"]).parent.resolve(strict=True)
    paths = {p for p in directory.iterdir() if NAMES.fullmatch(p.name) and p.is_file()}
    if package["license_file"]:
        paths.add(directory / package["license_file"])
    notices = {}
    for path in sorted(paths):
        require(not path.is_symlink() and path.is_file() and directory in path.resolve().parents,
                "invalid license file for " + package["name"])
        data = path.read_bytes()
        require(data.decode("utf-8").strip(), "empty license file for " + package["name"])
        notices[path.relative_to(directory).as_posix()] = data
    key = package["name"], package["version"]
    if not notices and key in WEBVIEW and package["license"] == "MIT" and package["repository"] == UPSTREAM:
        notices["upstream/LICENSE"] = MIT_TEXT.encode()
    require(notices, f"No local license text for {key[0]} {key[1]}")
    return notices


def inventory(graphs):
    rows, files = {}, {}
    for label, graph in graphs:
        for p in dependencies(graph):
            name, version = p["name"], p["version"]
            require(p["license"] or p["license_file"], f"Missing license declaration for {name} {version}")
            sources = texts(p)
            records = []
            for original, data in sources.items():
                filename = sha256(data).hexdigest() + ".txt"
                files[filename] = data
                records.append(dict(original=original, file=filename))
            item = dict(name=name, version=version, license=p["license"] or "See license file",
                        source=f"https://crates.io/crates/{name}/{version}", notices=records)
            existing, used = rows.setdefault((name, version), (item, set()))
            require(existing == item, f"Inconsistent notices for {name} {version}")
            used.add(label)
    require(rows, "empty dependency list")
    result = []
    for key in sorted(rows):
        row, used = rows[key]
        result.append(dict(row, used_by=sorted(used)))
    return result, files


def render(target, packages):
    lines = [
        "# CircuitCraft Windows dependency notices", "",
        f"Cargo target {target}. Normal and build dependencies of the solver and desktop are included.",
        "The index lists the declared licenses and original file names. Identical texts share a file.",
        "The webview2-com crates use the repository-level [MIT notice](" + UPSTREAM + ") for the Rust bindings.",
        "Review the Microsoft WebView2 loader and runtime separately before redistribution.", "",
        "| Crate source | Declared license | Used by | License and notice texts |",
        "| --- | --- | --- | --- |",
    ]
    for p in packages:
        names = ", ".join(f"[{r['original']}]({r['file']})" for r in p["notices"])
        used = ", ".join(p["used_by"])
        lines.append(f"| [{p['name']} {p['version']}]({p['source']}) | {p['license']} | {used} | {names} |")
    return "\n".join(lines) + "\n"


def write(out, target, graphs):
    require(not out.is_symlink() and (not out.exists() or (out.is_dir() and not any(out.iterdir()))),
            "output must be a new or empty directory")
    packages, files = inventory(graphs)
    summary = dict(format="circuitcraft.windows-notices/1", target=target, packages=packages)
    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=out.parent) as stage:
        directory = Path(stage) / "windows"
        directory.mkdir()
        for filename, data in files.items():
            (directory / filename).write_bytes(data)
        (directory / "index.json").write_bytes((json.dumps(summary, indent=2) + "\n").encode())
        (directory / "NOTICES.md").write_bytes(render(target, packages).encode())
        if out.exists():
            out.rmdir()
        directory.rename(out)
    return dict(target=target, packages=len(packages), files=len(files))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--target", choices=TARGETS, default=TARGETS[0])
    args = parser.parse_args()
    graphs = ((name, metadata(path, args.target)) for name, path in zip(("solver", "desktop"), MANIFESTS))
    try:
        print(json.dumps(write(args.out, args.target, graphs)))
    except (ValueError, KeyError, OSError, subprocess.SubprocessError) as exc:
        parser.exit(1, f"Cannot collect Windows notices: {exc}\n")


if __name__ == "__main__":
    main()
