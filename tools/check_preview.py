"""Check an installed CircuitCraft preview offline using only Python's standard library."""
import argparse
from hashlib import sha256
import json
import math
import os
from pathlib import Path
from xml.parsers.expat import ExpatError
import plistlib
import re
import subprocess
import sys
import tempfile


EXAMPLES = {
    "solve": ("orion-reset.cir", "driver.cir", "instrumentation.cir",
              "comparator.cir", "acquisition.cir", "preamp.cir"),
    "trace": ("trace.json", "long-trace.json"),
    "spectrum": ("adc-quality.json", "two-tone.json"),
    "study": ("matched-divider.json", "hot-switch.json"),
    "mixed": ("divider.json", "settling.json"),
    "stability": ("three-pole.json",),
    "periodic": ("buck.json",),
}
CHECKS = {"solve": "check", "trace": "check-trace", "study": "check-study", "mixed": "check-mixed"}
FORMATS = {k: f"circuitcraft.{k}/1" for k in EXAMPLES}
FORMATS.update(solve="circuitcraft.result/1", check="circuitcraft.check/1",
               rv32="circuitcraft.rv32.result/1")
FORMATS.update({v: f"circuitcraft.{k}-check/1" for k, v in CHECKS.items() if k != "solve"})
LIMITS = dict(max_unknowns=32768, dense_unknowns=256, netlist_bytes=2**21,
              request_bytes=6 * 2**20, max_points=100000)
ANALYSES = {"op", "dc", "ac", "tran", "noise"}
PROBES = dict(format="circuitcraft.desktop/1", probe_format="circuitcraft.probes/1",
              max_bytes=24 * 2**20)


def require(condition, message):
    if not condition:
        raise ValueError(message)


def record(raw):
    def unique(pairs):
        result = dict(pairs)
        require(len(result) == len(pairs), "duplicate JSON key")
        return result

    def finite(token):
        number = float(token)
        require(math.isfinite(number), "non-finite JSON number")
        return number

    data = json.loads(raw.decode("utf-8"), object_pairs_hook=unique,
                      parse_constant=finite, parse_float=finite)
    require(isinstance(data, dict), "expected JSON object")
    return data


def member(root, relative):
    path = root / relative
    require(path.is_file() and root in path.resolve().parents, f"missing or external file: {relative}")
    return path


def pe_machine(path):
    with path.open("rb") as stream:
        header = stream.read(64)
        require(len(header) == 64 and header[:2] == b"MZ", "invalid Windows executable")
        stream.seek(int.from_bytes(header[60:64], "little"))
        coff = stream.read(6)
    require(coff[:4] == b"PE\0\0" and len(coff) == 6, "invalid PE signature")
    machine = int.from_bytes(coff[4:], "little")
    require(machine == 0x8664, "expected x64 Windows executable")


def layout(root):
    require(root.is_absolute() and root.is_dir(), "--root must be an absolute package directory")
    root = root.resolve()
    mac = (root / "CircuitCraft.app").is_dir()
    require(mac != (root / "CircuitCraft.exe").is_file(), "expected exactly one desktop package")
    if mac:
        prefix = Path("CircuitCraft.app/Contents")
        app = member(root, prefix / "MacOS/CircuitCraft")
        cli = member(root, prefix / "Helpers/circuitcraft")
        info = plistlib.loads(member(root, prefix / "Info.plist").read_bytes())
        require(info.get("CFBundleIdentifier") == "com.xingxingrealzyx.circuitcraft" and
                info.get("CFBundleExecutable") == app.name and info.get("CFBundlePackageType") == "APPL",
                "unexpected macOS bundle metadata")
        version = info["CFBundleShortVersionString"]
        resources = prefix / "Resources"
        for asset in ["index.html", "workbench.css", "workbench.js", "plot.js", "data.js"]:
            require(member(root, resources / "ui" / asset).stat().st_size > 0, "empty workbench asset")
        require(isinstance(version, str) and os.access(app, os.X_OK), "invalid macOS desktop program")
        system = "macOS"
    else:
        app = member(root, "CircuitCraft.exe")
        cli = member(root, "bin/circuitcraft.exe")
        pe_machine(app)
        pe_machine(cli)
        version = None
        resources = Path(".")
        system = "Windows"
    require(app.stat().st_size > 0 and cli.stat().st_size > 0, "empty program")
    probe = record(member(root, resources / "probes.json").read_bytes())
    require(all(probe.get(k) == v for k, v in PROBES.items()) and type(probe["max_bytes"]) is int,
            "incompatible probe metadata")
    examples = {name: member(root, resources / "examples" / name)
                for names in EXAMPLES.values() for name in names}
    return system, app, cli, version, examples


def invoke(cli, cwd, args, data=b"", reject=False):
    short = args[0].startswith("--")
    p = subprocess.run([str(cli), *args], input=data, capture_output=True, cwd=cwd,
                       timeout=5 if short else 60)
    if reject:
        require(p.returncode == 1 and not p.stdout and 0 < len(p.stderr) <= 8192,
                f"expected rejection without stdout: {args[0]}")
        message = record(p.stderr).get("error")
        require(isinstance(message, str) and message.strip(), "missing CLI diagnostic")
        return message
    require(p.returncode == 0 and not p.stderr, f"{args[0]} failed or wrote a diagnostic")
    require(0 < len(p.stdout) <= (65535 if short else 96 * 2**20), "invalid response size")
    require(len(p.stdout.splitlines()) == 1, "expected one stdout record")
    if args == ["--version"]:
        return p.stdout.decode("utf-8").strip()
    return record(p.stdout)


def discovery(doc, cli_version, app_version):
    version = doc["version"]
    require(doc["product"] == "circuitcraft" and doc["format"] == "circuitcraft.capabilities/1",
            "unsupported discovery format")
    require(isinstance(version, str) and re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+(?:[-+][\w.+-]+)?", version)
            and cli_version == "circuitcraft " + version and app_version == version,
            "inconsistent versions")
    require(all(doc["commands"].get(k) == v for k, v in FORMATS.items()), "wrong command protocol")
    require(isinstance(doc["analysis"], list) and isinstance(doc["matrix"], list) and
            set(doc["analysis"]) == ANALYSES and set(doc["matrix"]) == {"auto", "dense", "sparse"},
            "incomplete analysis or matrix list")
    require(all(type(doc["limits"].get(k)) is int and doc["limits"][k] == v
                for k, v in LIMITS.items()), "incompatible limits")
    return version


def provenance(command, result, digest, version):
    require(result["format"] == FORMATS[command], command + " format mismatch")
    source = result["check"] if command == "trace" else result
    require(source["input_sha256"] == digest, command + " input hash mismatch")
    if command != "check":
        actual = result["nominal"] if command == "study" else source
        require(actual["version"] == version, command + " version mismatch")
    matrix = result["source"]["matrix"] if command == "spectrum" else source["matrix"]
    n = matrix["unknowns"]
    require(type(n) is int and 0 < n <= LIMITS["max_unknowns"] and
            matrix["backend"] == ("dense" if n <= LIMITS["dense_unknowns"] else "sparse"),
            "invalid automatic matrix")
    return matrix


def axis(values):
    require(isinstance(values, list) and 0 < len(values) <= LIMITS["max_points"]
            and all(type(x) in (float, int) for x in values)
            and all(a < b for a, b in zip(values, values[1:])), "invalid sample axis")
    return len(values)


def traces(data, count):
    rows = [row for field in ("voltages_v", "currents_a") for row in data[field].values()]
    require(rows and all(isinstance(row, list) and len(row) == count for row in rows),
            "incomplete waveforms")


def measure(command, result, check):
    if command == "solve":
        total = 0
        for a in result["analyses"]:
            kind = a["kind"]
            require(kind in ANALYSES, "unknown analysis")
            key = {"tran": "time_s", "dc": "values"}.get(kind, "frequency_hz")
            count = 1 if kind == "op" else axis(a[key])
            if kind == "noise":
                require(len(a["output_v_per_sqrt_hz"]) == count and a["output_rms_v"] > 0, "noise spectrum")
            else:
                traces(a, count)
            total += count
        require(total > 0 and total == check["samples"], "analysis length mismatch")
        return total
    if command in ("trace", "mixed"):
        count = axis(result["time_s"])
        traces(result, count)
        require(check["samples"] == count, "sample count mismatch")
        if command == "trace":
            require(result["check"] == check, "trace check mismatch")
        else:
            ticks = len(result["tick_indices"])
            require(0 < ticks == check["ticks"] and result["digital"] and
                    all(len(v) == ticks for v in result["digital"].values()), "digital length mismatch")
        return count
    if command == "study":
        rows = result["study_result"]["rows"]
        require(result["nominal"]["format"] == FORMATS["solve"] and
                result["nominal"]["matrix"] == result["matrix"] and 0 < len(rows) == check["runs"],
                "study run mismatch")
        return len(rows)
    if command == "periodic":
        cycle = result["last_cycle"]
        n = axis(cycle["time_s"])
        require(n == len(cycle["voltage_v"]) == len(cycle["current_a"]), "incomplete period")
        return n
    points = result["bins" if command == "spectrum" else "points"]
    return axis([row["frequency_hz"] for row in points])


def exercise(cli, cwd, command, path, version):
    require(path.stat().st_size <= LIMITS["netlist_bytes" if command == "solve" else "request_bytes"],
            "large example")
    data = path.read_bytes()
    digest = sha256(data).hexdigest()
    summary = {}
    if command in CHECKS:
        pre = CHECKS[command]
        summary = invoke(cli, cwd, [pre, "--matrix", "auto", "-"], data)
        provenance(pre, summary, digest, version)
    result = invoke(cli, cwd, [command, "--matrix", "auto", "-"], data)
    matrix = provenance(command, result, digest, version)
    if summary:
        require(matrix == summary["matrix"], "preflight matrix differs")
    row = dict(name=path.name, command=command, input_sha256=digest, matrix=matrix,
               count=measure(command, result, summary))
    if command == "solve":
        row["analyses"] = [a["kind"] for a in result["analyses"]]
    if command == "periodic":
        row["violations"] = result["violations"]
        require(isinstance(row["violations"], list) and result.get("status"), "missing periodic status")
    if "status" in result:
        row["analysis_status"] = result["status"]
    return row


def solver_crosscheck(cli, cwd, version):
    # A small, independently solvable circuit crosses the auto threshold.
    # Recheck both explicit backends on the small deck without rerunning
    # an expensive example or depending on a particular output digest.
    for count in (4, 255):
        lines = ["Preview divider", "V1 x0 0 1"]
        lines.extend(f"R{i} x{i} x{i+1} 1k" for i in range(count - 1))
        lines.extend([f"R{count-1} x{count-1} 0 1k", ".op", ".end", ""])
        data = "\n".join(lines).encode()
        for mode in (["dense", "sparse"] if count == 4 else ["auto"]):
            result = invoke(cli, cwd, ["solve", "--matrix", mode, "-"], data)
            require(result["version"] == version and result["format"] == FORMATS["solve"] and
                    result["input_sha256"] == sha256(data).hexdigest(), "wrong divider provenance")
            backend = "sparse" if mode == "auto" else mode
            require(result["matrix"] == dict(unknowns=count + 2, backend=backend), "wrong divider backend")
            op, = result["analyses"]
            require(op["kind"] == "op" and all(abs(op["voltages_v"][f"x{i}"][0] - (count-i)/count) < 1e-9
                    for i in range(count)) and abs(op["currents_a"]["V1"][0] + 1e-3/count) < 1e-12,
                    "incorrect divider response")
    require("256" in invoke(cli, cwd, ["solve", "--matrix", "dense", "-"], data, reject=True),
            "wrong dense rejection")


def check(root):
    system, app, cli, app_version, examples = layout(root)
    require((system == "Windows" and sys.platform == "win32") or (system == "macOS" and sys.platform == "darwin"),
            "run on the package's native operating system")
    with tempfile.TemporaryDirectory() as tmp:
        if system == "Windows":
            label = invoke(app, tmp, ["--version"])
            require(label.startswith("CircuitCraft "), "wrong desktop product")
            app_version = label.removeprefix("CircuitCraft ")
        doc = invoke(cli, tmp, ["--capabilities"])
        version = discovery(doc, invoke(cli, tmp, ["--version"]), app_version)
        solver_crosscheck(cli, tmp, version)
        rejected = ["dense-limit"]
        for label, args, data, detail in [
            ("extra-argument", ["--capabilities", "-"], b"", "Usage"),
            ("unknown-backend", ["solve", "--matrix", "other", "-"], b"", "matrix"),
            ("floating-net", ["solve", "--matrix", "auto", "-"], b"test\nI1 out 0 1\n.op\n.end\n", "floating"),
            ("missing-netlist", ["trace", "--matrix", "sparse", "-"], b"{}", "netlist"),
        ]:
            require(detail in invoke(cli, tmp, args, data, reject=True), "wrong diagnostic: " + label)
            rejected.append(label)
        rows = []
        for command, names in EXAMPLES.items():
            for name in names:
                try:
                    rows.append(exercise(cli, tmp, command, examples[name], version))
                except (ValueError, KeyError, TypeError, AttributeError) as exc:
                    raise ValueError(f"{name}: {exc}") from exc
        require({kind for row in rows for kind in row.get("analyses", [])} == ANALYSES,
                "missing analysis family")
        return dict(format="circuitcraft.preview-checks/1", platform=system, version=version,
                    solver_sha256=sha256(cli.read_bytes()).hexdigest(), probe=PROBES,
                    rejected=rejected, examples=rows, passed=len(rows))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True, help="absolute directory of extracted package")
    parser.add_argument("--out", type=Path, help="new JSON report file or existing output directory")
    args = parser.parse_args()
    try:
        payload = json.dumps(check(args.root), indent=2, allow_nan=False) + "\n"
        if args.out:
            path = args.out / "preview-checks.json" if args.out.is_dir() else args.out
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("x", encoding="utf-8") as stream:
                stream.write(payload)
        else:
            sys.stdout.write(payload)
    except (OSError, subprocess.TimeoutExpired, ValueError, TypeError, KeyError, AttributeError,
            IndexError, ExpatError, plistlib.InvalidFileException) as exc:
        parser.exit(1, f"Preview check failed: {exc}\n")


if __name__ == "__main__":
    main()
