#!/usr/bin/env python3
"""Stage the local desktop and solver for private testing. Never install or publish."""
import argparse
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tempfile
from zipfile import ZipFile, ZIP_DEFLATED, ZipInfo

import manage_preview as manager
import windows_notices as notices

ROOT = Path(__file__).resolve().parents[1]
CALIBRATION_FILES = ("dc-divider.json", "ac-inductor.json", "rc-step.json", "rc-template.json",
                     "rc-fit.csv", "rc-validation.csv")
# Older previews can still be managed. New packages require both commands.
REQUIRED_COMMANDS = {"verify": "circuitcraft.verification/1", "calibrate": "circuitcraft.calibration/1"}


def calibration(root):
    # Keep command-line requests separate from the 16 desktop examples.
    shutil.copyfile(ROOT / "tools/calibration_csv.py", root / "calibration_csv.py")
    folder = root / "calibration"
    folder.mkdir()
    for name in CALIBRATION_FILES:
        shutil.copyfile(ROOT / "examples/calibration" / name, folder / name)


def solver_protocol(cli, root, base):
    profile = manager.decode(manager.command([cli, "--capabilities"], root))
    manager.capabilities(profile, base)
    for command, schema in REQUIRED_COMMANDS.items():
        manager.require(profile["commands"].get(command) == schema, "Expected "+command+" protocol "+schema)


def stage_pe(source, dest, *, solver):
    # Cargo can hard-link a release executable to deps/. Never install that
    # inode. Check the independent copy, including for cross-compiled builds.
    info = source.lstat()
    manager.require(stat.S_ISREG(info.st_mode) and not
                    (getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT),
                    "Expected regular build output: "+str(source))
    dest.parent.mkdir(exist_ok=True)
    with source.open("rb") as src, dest.open("xb") as dst:
        shutil.copyfileobj(src, dst)
    manager.plain(dest)
    manager.check_pe(dest)
    data = dest.read_bytes()
    manager.require(b"circuitcraft.capabilities/1" in data, "Missing capabilities protocol")
    if solver:
        # Static markers only. A cross build cannot attest to live commands.
        for command, schema in REQUIRED_COMMANDS.items():
            manager.require(command.encode() in data and
                            re.search(re.escape(schema.encode()) + rb"(?![0-9])", data),
                            "Missing Windows solver protocol "+schema)
    else:
        manager.require(b"--pcb-bridge" in data and REQUIRED_COMMANDS["verify"].encode() in data,
                        "Missing desktop bridge or verification protocol")


def expected_files():
    names = (ROOT / "app/examples.txt").read_text().splitlines()
    files = {Path(name).name: ROOT / "examples" / name for name in names}
    manager.require(len(files) == len(names) == 16 and all(
        f.is_relative_to(ROOT / "examples") and ".." not in f.parts and f.is_file()
        for f in files.values()), "Invalid desktop example list")
    return files


def windows(root, build, target):
    for source, path in (("circuitcraft-desktop.exe", "CircuitCraft.exe"),
                         ("circuitcraft.exe", "bin/circuitcraft.exe")):
        stage_pe(build / source, root / path, solver=source == "circuitcraft.exe")
    resources = root / "examples"
    resources.mkdir()
    for name, src in expected_files().items():
        shutil.copyfile(src, resources / name)
    shutil.copyfile(ROOT / "app/probes.json", root / "probes.json")
    graphs = [(kind, notices.metadata(path, target))
              for kind, path in zip(("solver", "desktop"), notices.MANIFESTS)]
    notices.write(root / "third-party/windows", target, graphs)
    if b"webview2loader.dll" in (root / "CircuitCraft.exe").read_bytes().lower():
        # GNU links dynamically. Take the x64 loader from the locked SDK crate.
        sdk, = [Path(p["manifest_path"]).parent for p in graphs[1][1]["packages"]
                if p["name"] == "webview2-com-sys"]
        loader = sdk / "x64/WebView2Loader.dll"
        manager.check_pe(loader)
        shutil.copyfile(loader, root / loader.name)


def mac(root, app):
    contents = app / "Contents"
    resources = contents / "Resources"
    manager.inventory(app)
    manager.require(b"CRAFT_TEST_DRIVER" not in (contents / "MacOS/CircuitCraft").read_bytes(),
                    "Test driver enabled")
    expected = expected_files()
    manager.require({p.name: manager.digest(p) for p in (resources / "examples").iterdir()} ==
                    {name: manager.digest(path) for name, path in expected.items()}, "Stale examples")
    for source in [ROOT / "app/probes.json", *(ROOT / "ui").glob("*")]:
        dest = resources / ("ui" if source.parent.name == "ui" else "") / source.name
        manager.require(manager.digest(source) == manager.digest(dest), "Stale UI or protocol")
    shutil.copytree(app, root / "CircuitCraft.app")


def archive(root, output):
    with ZipFile(output, "x", compression=ZIP_DEFLATED) as zipfile:
        for path in sorted(root.rglob("*")):
            if path.is_file():
                member = ZipInfo(path.relative_to(root.parent).as_posix())
                member.create_system = 3
                mode = 0o755 if path.stat().st_mode & 0o111 else 0o644
                member.external_attr = (0o100000 | mode) << 16
                zipfile.writestr(member, path.read_bytes(), compress_type=ZIP_DEFLATED)
    with ZipFile(output) as data:
        manager.require(data.testzip() is None, "Damaged ZIP")


def build(args):
    platform = args.platform
    base = re.search(r'^version = "([^"]+)"', (ROOT / "Cargo.toml").read_text(), re.M)[1]
    manager.version_key(args.version)
    manager.require(args.version.startswith(base + "-preview."), "Mismatched build version")
    name = f"CircuitCraft-{args.version}-{platform}"
    out = args.output.resolve()
    out.mkdir(parents=True, exist_ok=True)
    for suffix in ("", ".zip", ".zip.sha256"):
        manager.require(not os.path.lexists(out / (name + suffix)), "Preview already exists")
    with tempfile.TemporaryDirectory(dir=out) as tmp:
        root = Path(tmp) / name
        root.mkdir()
        for src in ("LICENSE", "THIRD_PARTY_NOTICES.md", "release/QUICKSTART.md",
                    "release/manage_preview.py", "tools/check_preview.py"):
            shutil.copyfile(ROOT / src, root / Path(src).name)
        calibration(root)
        (root / "third-party").mkdir()
        for license_file in (ROOT / "third-party").glob("*.txt"):
            shutil.copyfile(license_file, root / "third-party" / license_file.name)
        if platform == manager.MAC:
            mac(root, args.app)
        else:
            windows(root, args.build_dir, args.target)
        native = platform == manager.host()
        if native:
            _, cli, _ = manager.layout(root, base)
            solver_protocol(cli, root, base)
            subprocess.run([sys.executable, "-B", root / "check_preview.py", "--root", root],
                           check=True, timeout=240, stdout=subprocess.DEVNULL)
        elif not args.cross or platform != manager.WIN:
            raise ValueError("Use a native host or explicitly request --cross for Windows")
        manifest = dict(format="circuitcraft.preview/1", version=args.version, platform=platform,
                        files=manager.inventory(root), native_checks=native, channel="internal")
        (root / "manifest.json").write_bytes((json.dumps(manifest, indent=2, sort_keys=True) + "\n").encode())
        if native:
            manager.inspect_package(root)
        zipfile = Path(tmp) / (name + ".zip")
        archive(root, zipfile)
        digest = manager.digest(zipfile)
        checksum = Path(tmp) / (zipfile.name + ".sha256")
        checksum.write_bytes(f"{digest}  {zipfile.name}\n".encode())
        for path in (root, zipfile, checksum):
            path.rename(out / path.name)
    print(json.dumps(dict(path=str(out / name), sha256=digest, native_checks=native)))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--platform", choices=(manager.WIN, manager.MAC), required=True)
    parser.add_argument("--version", required=True)
    parser.add_argument("--app", type=Path, default=ROOT / "target/desktop/CircuitCraft.app")
    parser.add_argument("--build-dir", type=Path, default=ROOT / "target/release")
    parser.add_argument("--target", choices=notices.TARGETS, default="x86_64-pc-windows-msvc")
    parser.add_argument("--cross", action="store_true", help="Mark a Windows package as untested on Windows")
    parser.add_argument("--output", type=Path, required=True)
    build(parser.parse_args())
