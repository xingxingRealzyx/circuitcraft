"""Offline CLI and native worker stress tests. Only generated or bundled decks."""
import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import platform
import plistlib
import select
import shutil
import subprocess
import tempfile
import time
from uuid import uuid4

from benchmark_scale import mesh, ramp
from benchmark_sparse import ROOT, delta, divider, ladder, require


def digest(data):
    return sha256(data).hexdigest()


def build(directory):
    desktop = ROOT / "tests/desktop"
    contents = directory / "Solver Stress.app/Contents"
    worker = contents / "MacOS/SolverStress"
    worker.parent.mkdir(parents=True)
    bundle = plistlib.loads((ROOT / "app/Info.plist").read_bytes())
    bundle.update(CFBundleExecutable=worker.name, CFBundleIdentifier="com.circuitcraft.test." + uuid4().hex)
    (contents / "Info.plist").write_bytes(plistlib.dumps(bundle))
    subprocess.run([
        ROOT / "app/compile-swift.sh", "-target", platform.machine() + "-apple-macosx13.0",
        "-O", "-swift-version", "5", "-DWORKBENCH_TEST", "-parse-as-library",
        ROOT / "app/Solver.swift", ROOT / "app/Appearance.swift", ROOT / "app/Compatibility.swift",
        desktop / "solver_stress.swift",
        "-o", worker,
    ], check=True, timeout=120)
    subprocess.run([
        "cc", "-mmacosx-version-min=13.0", "-Wall", "-Wextra", "-Werror", "-O2",
        desktop / "solver_fixture.c", "-o", directory / "fixture",
    ], check=True, timeout=60)
    subprocess.run(["codesign", "--force", "--sign", "-", str(contents.parent)],
                   check=True, timeout=30)
    subprocess.run(["codesign", "--verify", "--strict", str(contents.parent)], check=True, timeout=30)
    return worker


class Host:
    """One long-lived worker for every attempt, including all failed jobs."""

    def __init__(self, directory, cli):
        self.dir = directory
        self.ready = directory / "ready"
        self.temp = directory / "tmp"
        self.temp.mkdir()
        env = dict(os.environ, CRAFT_TEST_DOMAIN="com.circuitcraft.test." + uuid4().hex,
                   TMPDIR=str(self.temp), CRAFT_STRESS_READY=str(self.ready))
        self.process = subprocess.Popen([build(directory)], stdin=subprocess.PIPE,
                                        stdout=subprocess.PIPE, env=env)
        self.results = []
        self.cli = cli

    def stop(self):
        self.process.stdin.close()
        try:
            self.process.wait(timeout=3)
        except subprocess.TimeoutExpired:
            self.process.kill()
            self.process.wait()
            raise
        finally:
            self.process.stdout.close()
        require(self.process.returncode == 0, "native worker failed")

    def run(self, label, path=None, command="solve", matrix="sparse", fixture=None,
            expected=None, error=None, **options):
        self.ready.unlink(missing_ok=True)
        program = self.cli
        if fixture:
            program = self.dir / fixture
            if fixture != "missing" and not program.exists():
                program.symlink_to("fixture")
        options.setdefault("validate", fixture is None and not options.get("capability"))
        message = dict(program=str(program), file=str(path) if path else None,
                       command=command, matrix=matrix, **options)
        self.process.stdin.write((json.dumps(message) + "\n").encode())
        self.process.stdin.flush()
        require(select.select([self.process.stdout], [], [], 45)[0], label + " stalled")
        row = json.loads(self.process.stdout.readline())
        require(row["reaped"], label + " leaked a child")
        require(not any(self.temp.glob("????????-????-????-????-????????????")), label + " leaked a directory")
        if error is None:
            require(row.get("sha256") == expected and "error" not in row, f"{label} mismatch {row}")
            if options["validate"]:
                require(row.get("input_sha256") == digest(path.read_bytes()), label + " input changed")
        else:
            diagnostic = row.pop("error", None)
            require(diagnostic and error in diagnostic and "sha256" not in row, f"{label}: {diagnostic!r}")
            row["diagnostic_bytes"] = len(diagnostic.encode())
            if fixture == "broken":
                require(diagnostic == "d" * 8192, "stderr not truncated correctly")
            if options.get("cancelMs") is not None or options.get("seconds") or fixture == "caps-wait":
                budget = options.get("seconds", options.get("cancelMs", 5000) / 1000)
                require(row["ms"] <= 1000 * budget + 1500, label + " shutdown delayed")
        if fixture and fixture != "missing":
            if options.get("cancelMs") == 0:
                require(not self.ready.exists(), "pre-cancelled child was launched")
            else:
                pid = int(self.ready.read_text())
                # A short-lived grandchild may await reaping by launchd.
                for _ in range(100):
                    try:
                        os.killpg(pid, 0)
                    except ProcessLookupError:
                        break
                    time.sleep(0.01)
                else:
                    raise RuntimeError(label + " left a process group behind")
        row["case"] = label
        self.results.append(row)
        return row


def direct(cli, command, matrix, source):
    args = ["--capabilities"] if command == "capabilities" else [command, "--matrix", matrix, "-"]
    result = subprocess.run([cli, *args], input=source.encode(), capture_output=True, timeout=45)
    require(result.returncode == 0 and not result.stderr, str(result.stderr[:400]))
    return result.stdout


def write(directory, name, source):
    path = directory / name
    path.write_bytes(source.encode())
    return path


def faults(host, basic):
    full = write(host.dir, "2MiB", "a" * 2**21)
    extra = write(host.dir, "too-long", "a" * (2**21 - 1) + "中")
    large = write(host.dir, "6MiB+1", "a" * (6 * 2**20 + 1))
    host.run("simultaneous-streams", full, fixture="duplex", expected=digest(b"a" * 2**21))
    host.run("inherited-pipes", fixture="orphan", expected=digest(b"z" * 12))
    host.run("caps-65535", fixture="caps", capability=True, expected=digest(b"c" * 65535))

    def reject(name, error, **kwargs):
        host.run(name, error=error, **kwargs)
        host.run("retry-after-" + name, **basic)

    reject("before-launch", "Cancelled", fixture="blocked", cancelMs=0)
    reject("blocked-input", "Cancelled", path=full, fixture="blocked", cancelMs=180)
    reject("closed-streams", "exceeded 0.25", fixture="closed", seconds=0.25)
    reject("stderr-stream", "Cancelled", fixture="flood", cancelMs=180)
    reject("early-close", "ddd", fixture="broken", path=full)
    reject("invalid-utf8", "incomplete", fixture="invalid")
    reject("empty-output", "incomplete", fixture="empty")
    reject("killed", "Solver exited", fixture="signal")
    reject("rss-limit", "exceeds 10 MiB", fixture="memory", memory=10)
    reject("stdout-limit", "96 MiB", fixture="oversize")
    reject("caps-65536", "output too large", fixture="caps-full", capability=True)
    reject("caps-deadline", "exceeded 5 seconds", fixture="caps-wait", capability=True)
    reject("caps-version", "Incompatible", validate=True, fixture="caps-version", path=full)
    reject("caps-cancel", "Cancelled", validate=True, fixture="caps-wait", cancelMs=180)
    reject("launch-error", "", fixture="missing")
    reject("analysis-whitelist", "Unsupported", command="--capabilities")
    reject("matrix-whitelist", "Unsupported", matrix="--help")
    reject("netlist-limit", "Input too large", path=extra)
    reject("request-limit", "Input too large", path=large, command="trace")


def cases():
    yield "mesh", "solve", "auto", mesh(177)[:2]
    yield "chain", "solve", "sparse", divider(32768)[:2]
    yield "ac", "solve", "auto", ladder(16382)[:2]
    yield "gear", "trace", "sparse", ramp(16382)[:2]
    # 30 × 65,534 values including ground. Keep the large report out of
    # Python's object graph. Verify the entire byte stream against the CLI.
    yield "dc-budget", "solve", "auto", (divider(32768)[0].replace(".op", ".dc V1 0 29 1"), None)


def verify(directory, host, cli, repeat):
    caps = direct(cli, "capabilities", None, "")
    header = json.loads(caps)
    require(header["format"] == "circuitcraft.capabilities/1" and len(caps) < 65536, "bad capabilities")
    if host:
        host.run("native-handshake", capability=True, expected=digest(caps))
    smoke = (ROOT / "examples/orion-reset.cir").read_text()
    basic = dict(path=write(directory, "smoke.cir", smoke), matrix="dense",
                 expected=digest(direct(cli, "solve", "dense", smoke)))
    if host:
        host.run("initial", **basic)
        faults(host, basic)
    report = dict(version=header["version"], repeat=repeat, examples={}, decks=[])
    for command, example in [
        ("trace", "power/trace"), ("spectrum", "spectrum/adc-quality"),
        ("study", "reliability/matched-divider"), ("mixed", "mixed/divider"),
        ("periodic", "power/buck"), ("stability", "stability/three-pole"),
    ]:
        path = ROOT / "examples" / (example + ".json")
        data = direct(cli, command, "auto", path.read_text(encoding="utf-8"))
        require(json.loads(data)["format"] == header["commands"][command], command + " format")
        report["examples"][command] = digest(data)
        if host:
            host.run(command, path, command, "auto", expected=digest(data))
    for label, command, matrix, (deck, oracle) in cases():
        path = write(directory, "case", deck)
        raw = direct(cli, command, matrix, deck)
        expected = digest(raw)
        case = dict(case=label, command=command, matrix=matrix, input_bytes=path.stat().st_size,
                    report_bytes=len(raw), input_sha256=digest(deck.encode()), output_sha256=expected)
        if oracle:
            report_data = json.loads(raw)
            case["independent"] = delta(oracle(report_data if command == "trace" else report_data["analyses"][0]))
            del report_data
        del raw
        for i in range(repeat):
            if host:
                if label == "mesh":
                    host.run(f"cancel-{i}", path, command, matrix, cancelMs=60, error="Cancelled")
                if label == "dc-budget":
                    host.run(f"overflow-{i}", path, command, matrix, output=1024**2, error="output too large")
                host.run(f"{label}-{i}", path, command, matrix, expected=expected)
            else:
                require(digest(direct(cli, command, matrix, deck)) == expected, label + " changed output")
        report["decks"].append(case)
    for label, source, diagnostic in [
        ("sample-budget", divider(32768)[0].replace(".op", ".dc V1 0 30 1"), "sample budget"),
        ("size-limit", divider(32769)[0], "32769 unknowns"),
    ]:
        p = subprocess.run([cli, "solve", "--matrix", "auto", "-"], input=source.encode(),
                           capture_output=True, timeout=45)
        require(p.returncode and not p.stdout and diagnostic in json.loads(p.stderr)["error"], label)
        if host:
            host.run(label, write(directory, "bad.cir", source), matrix="auto", error=diagnostic)
            host.run("retry-after-" + label, **basic)
    if host:
        host.run("final", **basic)
        jobs = host.results
        require(max(j["fds"] for j in jobs) <= jobs[1]["fds"] + 2, "descriptor count grew")
        dc = [j["resident_after"] for j in jobs if j["case"].startswith("dc-budget-")
              and "resident_after" in j]
        if len(dc) >= 5:
            # Allow allocator caching. Reject sustained growth comparable
            # to keeping one full report for each additional run.
            require(max(dc[3:]) <= max(dc[:3]) + 2 * report["decks"][-1]["report_bytes"],
                    "worker RSS grew by more than two reports after warm-up")
        report.update(jobs=jobs, total=len(jobs), errors=sum("diagnostic_bytes" in j for j in jobs),
                      max_worker_mib=max(j["worker"] for j in jobs) / 2**20,
                      max_solver_mib=max(j["children"] for j in jobs) / 2**20)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--circuitcraft", type=Path, default=ROOT / "target/release" / (
        "circuitcraft.exe" if os.name == "nt" else "circuitcraft"))
    parser.add_argument("--repeat", type=int, choices=range(1, 11), default=3)
    parser.add_argument("--cli-only", action="store_true", help="omit the macOS native worker")
    args = parser.parse_args()
    if not args.cli_only and platform.system() != "Darwin":
        parser.error("native worker tests need macOS, use --cli-only for solver checks")
    with tempfile.TemporaryDirectory() as tmp:
        directory = Path(tmp)
        cli = directory / ("CircuitCraft CLI.exe" if os.name == "nt" else "CircuitCraft CLI")
        shutil.copyfile(args.circuitcraft, cli)
        cli.chmod(0o700)
        identity = digest(cli.read_bytes())
        host = None if args.cli_only else Host(directory, cli)
        try:
            result = verify(directory, host, cli, args.repeat)
        finally:
            if host:
                host.stop()
        require(identity == digest(cli.read_bytes()), "solver changed")
        result.update(binary_sha256=identity, platform=platform.system(), machine=platform.machine())
        print(json.dumps(result, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
