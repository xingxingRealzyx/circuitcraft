#!/usr/bin/env python3
"""Manage trusted, already extracted CircuitCraft previews in one private directory."""
import argparse
from contextlib import contextmanager, suppress
from hashlib import sha256
import json
import math
import os
from pathlib import Path
import platform
import plistlib
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time

STATE = ".circuitcraft-preview.json"
MAC = "macos-arm64"
WIN = "windows-x86_64"
COMMANDS = ("solve", "check", "trace", "check-trace", "study", "check-study", "mixed",
            "check-mixed", "spectrum", "periodic", "stability", "rv32")
KINDS = {"solve": "result", "rv32": "rv32.result", "check-trace": "trace-check",
         "check-study": "study-check", "check-mixed": "mixed-check"}
PROTOCOLS = {name: "circuitcraft."+KINDS.get(name, name)+"/1" for name in COMMANDS}


def require(ok, message):
    if not ok:
        raise ValueError(message)


def digest(path):
    h = sha256()
    with path.open("rb") as stream:
        for data in iter(lambda: stream.read(1024*1024), b""):
            h.update(data)
    return h.hexdigest()


def decode(raw, limit=2**20):
    def unique(pairs):
        result = dict(pairs)
        require(len(result) == len(pairs), "Duplicate JSON key")
        return result

    require(len(raw) <= limit, "Oversized JSON")
    return json.loads(raw.decode("utf-8"), object_pairs_hook=unique)


def plain(path, folder=False):
    info = path.lstat()
    require(not (getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)
            and (stat.S_ISDIR(info.st_mode) if folder else stat.S_ISREG(info.st_mode) and info.st_nlink == 1),
            "Expected an ordinary directory or file without links: "+str(path))


def metadata(path):
    plain(path)
    with path.open("rb") as stream:
        data = stream.read(2**20+1)
    value = decode(data)
    require(isinstance(value, dict), "Invalid metadata")
    return value, sha256(data).hexdigest()


def host():
    name, arch = platform.system(), platform.machine().lower()
    if name == "Darwin" and arch == "arm64":
        return MAC
    if name == "Windows" and arch in ("amd64", "x86_64"):
        return WIN
    raise ValueError("This preview needs Apple Silicon macOS or x86-64 Windows")


def version_key(text):
    require(isinstance(text, str) and
            re.fullmatch(r"(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)-preview\.[1-9][0-9]*", text),
            "Expected MAJOR.MINOR.PATCH-preview.N")
    return tuple(map(int, text.replace("-preview", "").split(".")))


def inventory(directory):
    files = {}
    names = set()

    def visit(folder):
        for path in folder.iterdir():
            name = path.relative_to(directory).as_posix()
            require(re.fullmatch(r"[A-Za-z0-9_.-]+", path.name) and not path.name.endswith(".")
                    and not re.fullmatch(r"con|prn|aux|nul|com[1-9]|lpt[1-9]", path.name.split(".")[0], re.I)
                    and name.casefold() not in names, "Ambiguous package path")
            names.add(name.casefold())
            if path.is_dir():
                plain(path, True)
                visit(path)
            else:
                plain(path)
                if name != "manifest.json":
                    files[name] = digest(path)
    visit(directory)
    return files


def inspect_package(directory, expected=None, pinned=None):
    plain(directory, True)
    manifest, fingerprint = metadata(directory/"manifest.json")
    version = manifest["version"]
    version_key(version)
    require(manifest["format"] == "circuitcraft.preview/1" and manifest["platform"] == host(),
            "Wrong preview format or platform")
    require((expected is None or expected == version) and (pinned is None or pinned == fingerprint),
            "Preview identity changed")
    # Iterate actual paths, never open a filename supplied by a manifest.
    actual = inventory(directory)
    require(actual and manifest["files"] == actual, "SHA-256 mismatch, missing or unexpected file")
    return version, fingerprint


@contextmanager
def command_home(argv):
    if "--self-test" not in argv or host() != WIN:
        with tempfile.TemporaryDirectory() as home:
            yield home
        return
    # WebView2 processes may release their profile just after the desktop exits.
    # Never retry the application, or relax cleanup for other commands.
    home = tempfile.mkdtemp()
    try:
        yield home
    finally:
        for attempt in range(7):
            try:
                shutil.rmtree(home)
                break
            except PermissionError:
                if attempt == 6:
                    raise
                time.sleep(.05 * 2**attempt)


def command(argv, cwd, timeout=30):
    with command_home(argv) as home:
        env = dict(os.environ, HOME=home, USERPROFILE=home, LOCALAPPDATA=home, APPDATA=home)
        for name in ("CIRCUITCRAFT_BIN", "PCBCRAFT_LIBRARY_HOME", "PCBCRAFT_SPICE_LIBRARY"):
            env.pop(name, None)
        if "--self-test" in argv:
            env["WEBVIEW2_USER_DATA_FOLDER"] = str(Path(home)/"WebView")
        result = subprocess.run(argv, cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                                capture_output=True, timeout=timeout, check=False)
    require(result.returncode == 0, "Verification failed: "+str(argv[0])+" "+str(argv[1]))
    return result.stdout


def check_pe(path):
    with path.open("rb") as file:
        require(file.read(2) == b"MZ", "Not a Windows executable")
        file.seek(60)
        file.seek(int.from_bytes(file.read(4), "little"))
        require(file.read(6) == b"PE\0\0\x64\x86", "Expected an AMD64 PE executable")


def layout(directory, base):
    if host() == WIN:
        app, cli, resources = directory/"CircuitCraft.exe", directory/"bin/circuitcraft.exe", directory
        check_pe(app)
        check_pe(cli)
    else:
        app = directory/"CircuitCraft.app"
        contents = app/"Contents"
        cli, resources = contents/"Helpers/circuitcraft", contents/"Resources"
        for item in (cli, app):
            command(["/usr/bin/codesign", "--verify", "--strict", "--deep", "--arch", "arm64", item], directory)
        info = plistlib.loads((contents/"Info.plist").read_bytes())
        require(info["CFBundleIdentifier"] == "com.xingxingrealzyx.circuitcraft" and
                info["CFBundleShortVersionString"] == base and info["CFBundleExecutable"] == "CircuitCraft"
                and os.access(contents/"MacOS/CircuitCraft", os.X_OK), "Invalid desktop bundle")
    probes, _ = metadata(resources/"probes.json")
    require(probes["format"] == "circuitcraft.desktop/1" and probes["probe_format"] == "circuitcraft.probes/1"
            and probes["max_bytes"] == 25165824, "Incompatible probe protocol")
    return app, cli, resources/"examples/orion-reset.cir"


def capabilities(data, base):
    require(data["format"] == "circuitcraft.capabilities/1" and data["product"] == "circuitcraft"
            and data["version"] == base and all(data["commands"].get(k) == v for k, v in PROTOCOLS.items())
            and {"auto", "dense", "sparse"} <= set(data["matrix"])
            and {"op", "ac", "dc", "tran", "noise"} <= set(data["analysis"]), "Incompatible solver protocol")
    for name, floor in dict(max_unknowns=32768, dense_unknowns=256, netlist_bytes=2**21,
                            request_bytes=6*2**20, max_points=100000).items():
        value = data["limits"][name]
        require(type(value) is int and value >= floor, "Incompatible solver limits")


def reset_test(check, result, key, base):
    require(check["format"] == PROTOCOLS["check"] and result["format"] == PROTOCOLS["solve"]
            and check["input_sha256"] == key == result["input_sha256"] and result["version"] == base
            and check["samples"] == 5033 and check["matrix"] == result["matrix"], "Wrong example identity")
    op, ac, tran = result["analyses"]
    require((op["kind"], ac["kind"], tran["kind"]) == ("op", "ac", "tran")
            and op["voltages_v"]["RESET"] == [0.0], "Unexpected example analyses")
    freq, values = ac["frequency_hz"], ac["voltages_v"]["RESET"]
    require(len(freq) == len(values) == 31, "Incomplete AC sweep")
    for i, (f, v) in enumerate(zip(freq, values)):
        require(math.isclose(f, 10**(i/10), rel_tol=1e-12)
                and abs(complex(*v)-1/(1+2j*math.pi*f*.01)) < 1e-8, "Wrong AC response")
    time, volts = tran["time_s"], tran["voltages_v"]["RESET"]
    require(len(time) == len(volts) == 5001, "Incomplete transient")
    for i, (t, v) in enumerate(zip(time, volts)):
        # 10 kΩ, 1 µF and a 100 µs ramp, then a constant 3.3 V source.
        x = min(t, 1e-4)/.01
        expected = 3.3*(min(t, 1e-4)+.01*math.expm1(-x)*math.exp(-max(0., t-1e-4)/.01))/1e-4
        require(abs(t-i*1e-5) < 1e-13 and abs(v-expected) < 1e-6, "Wrong RESET response")
    return volts[-1]


def verify(directory, version, pin):
    inspect_package(directory, version, pin)
    base = version.split("-")[0]
    app, cli, example = layout(directory, base)
    if host() == WIN:
        require(command([app, "--version"], directory).splitlines() == [("CircuitCraft "+base).encode()],
                "Wrong desktop version")
    require(command([cli, "--version"], directory).splitlines() == [("circuitcraft "+base).encode()],
            "Wrong solver version")
    capabilities(decode(command([cli, "--capabilities"], directory), 65536), base)
    key = digest(example)
    check = decode(command([cli, "check", example], directory))
    result = decode(command([cli, "solve", example], directory))
    voltage = reset_test(check, result, key, base)
    if host() == WIN:
        # Hidden WebView2 render, using a temporary profile, with no project input.
        command([app, "--self-test"], directory, timeout=60)
    inspect_package(directory, version, pin)
    return dict(desktop=str(app), cli=str(cli), reset_v=voltage)


def state(root):
    doc, _ = metadata(root/STATE)
    versions = doc["versions"]
    require(doc["format"] == "circuitcraft.installation/1" and doc["platform"] == host()
            and isinstance(versions, dict) and doc["current"] in versions
            and (doc["previous"] is None or doc["previous"] in versions and doc["current"] != doc["previous"]),
            "Invalid installation state")
    for version, pin in versions.items():
        version_key(version)
        require(re.fullmatch("[a-f0-9]{64}", pin), "Invalid manifest fingerprint")
    plain(root/"versions", True)
    return doc


def commit(root, doc):
    # This single atomic replacement is the only point where selection changes.
    fd, temp = tempfile.mkstemp(dir=root)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(doc, f, sort_keys=True, indent=2)
            f.flush()
            os.fsync(f.fileno())
        os.replace(temp, root/STATE)
    except BaseException:
        with suppress(FileNotFoundError):
            os.unlink(temp)
        raise


@contextmanager
def exclusive(root):
    lock = root/".circuitcraft-preview.lock"
    try:
        lock.mkdir()
    except FileExistsError as e:
        raise ValueError("Preview directory is locked") from e
    try:
        yield
    finally:
        lock.rmdir()


def manage(root, action, package=None, version=None):
    root = root.absolute()
    require(action in ("install", "activate", "status", "rollback"), "Unknown preview action")
    if package is not None:
        plain(package, True)
        package = package.resolve()
        target = root.resolve()
        require(target != package and target not in package.parents and package not in target.parents,
                "Package and installation must not overlap")
    if action == "install":
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
    plain(root, True)
    root = root.resolve()
    with exclusive(root):
        first = action == "install" and not (root/STATE).exists()
        if first:
            require(len(list(root.iterdir())) == 1, "Use a new or empty installation directory")
            doc = dict(format="circuitcraft.installation/1", platform=host(),
                       versions={}, current=None, previous=None)
        else:
            doc = state(root)
        if action == "install":
            version, pin = inspect_package(package)
            require(not doc["current"] or version_key(version) > version_key(doc["current"]),
                    "Install a newer preview or use activate")
            require(version not in doc["versions"], "Already installed, use activate")
            doc["versions"][version] = pin
        elif action == "rollback":
            version = doc["previous"]
            require(version is not None, "No previous preview")
        elif action == "status":
            version = doc["current"]
        require(version in doc["versions"], "Version is not installed")
        destination = root/"versions"/version
        added = False
        try:
            if action == "install":
                if first:
                    destination.parent.mkdir()
                require(not os.path.lexists(destination), "Destination already exists")
                with tempfile.TemporaryDirectory(dir=root) as work:
                    stage = Path(work)/"package"
                    if host() == MAC:
                        command(["/usr/bin/ditto", package, stage], root)
                    else:
                        shutil.copytree(package, stage, symlinks=True)
                    verify(stage, version, pin)
                    stage.rename(destination)
                    added = True
            result = verify(destination, version, doc["versions"][version])
            if version != doc["current"]:
                doc.update(previous=doc["current"], current=version)
                commit(root, doc)
        except Exception:
            if added:
                shutil.rmtree(destination)
            if first and destination.parent.is_dir():
                destination.parent.rmdir()
            raise
        return dict(current=version, previous=doc["previous"], installed=sorted(doc["versions"], key=version_key),
                    **result)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True, help="Explicit private installation directory")
    commands = parser.add_subparsers(dest="action", required=True)
    commands.add_parser("install").add_argument("package", type=Path)
    commands.add_parser("activate").add_argument("version")
    commands.add_parser("status")
    commands.add_parser("rollback")
    try:
        print(json.dumps(manage(**vars(parser.parse_args()))))
    except (OSError, ValueError, TypeError, LookupError, AttributeError, OverflowError, plistlib.InvalidFileException,
            subprocess.SubprocessError) as error:
        print("CircuitCraft: "+str(error), file=sys.stderr)
        raise SystemExit(1)


if __name__ == "__main__":
    main()
