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
        assets = ["index.html", "workbench.css", "workbench.js", "plot.js", "data.js"]
        index = member(root, resources / "ui/index.html").read_bytes()
        if b"verification.js" in index:
            assets.append("verification.js")
        for asset in assets:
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


def invoke(cli, cwd, args, data=b"", reject=False, with_digest=False):
    short = args[0].startswith("--")
    p = subprocess.run([str(cli), *args], input=data, capture_output=True, cwd=cwd,
                       timeout=5 if short else 60)
    if reject:
        require(p.returncode == 1 and not p.stdout and 0 < len(p.stderr) <= 8192,
                f"expected rejection without stdout: {args[0]}")
        message = record(p.stderr).get("error")
        require(isinstance(message, str) and message.strip(), "missing CLI diagnostic")
        return message
    violation = args[0] in ("verify", "calibrate") and p.returncode == 2
    require((p.returncode == 0 or violation) and not p.stderr, f"{args[0]} failed or wrote a diagnostic")
    require(0 < len(p.stdout) <= (65535 if short else 96 * 2**20), "invalid response size")
    require(len(p.stdout.splitlines()) == 1, "expected one stdout record")
    if args == ["--version"]:
        return p.stdout.decode("utf-8").strip()
    result = record(p.stdout)
    if args[0] == "verify":
        require(violation == (result["status"] == "fail"), "inconsistent verification exit code")
    if args[0] == "calibrate":
        require(violation == (result["status"] != "pass"), "inconsistent calibration exit code")
    if with_digest:
        return result, sha256(p.stdout.rstrip(b"\r\n")).hexdigest()
    return result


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


def numeric(value):
    return type(value) in (int, float) and math.isfinite(value)


def vector(values, count):
    return isinstance(values, list) and len(values) == count and all(map(numeric, values))


def axis(values):
    require(isinstance(values, list) and 0 < len(values) <= LIMITS["max_points"]
            and all(map(numeric, values))
            and all(a < b for a, b in zip(values, values[1:])), "invalid sample axis")
    return len(values)


def traces(data, count, ac=False):
    rows = [row for field in ("voltages_v", "currents_a") for row in data[field].values()]
    require(rows and all(isinstance(row, list) and len(row) == count for row in rows),
            "incomplete waveforms")
    require(all(vector(value, 2) if ac else numeric(value) for row in rows for value in row),
            "invalid complex or real sample")


def check_ticks(result, count, expected):
    ticks = result["tick_indices"]
    require(type(expected) is int and isinstance(ticks, list) and 0 < len(ticks) == expected and
            all(type(i) is int and 0 <= i < count for i in ticks)
            and all(a < b for a, b in zip(ticks, ticks[1:])), "invalid clock indices")
    require(isinstance(result["digital"], dict) and result["digital"]
            and all(isinstance(v, list) and len(v) == expected and
            all(type(bit) is bool for bit in v) for v in result["digital"].values()),
            "invalid digital samples")


def _matched_pair(row):
    """Reconstruct the two uniform offsets from the documented seed-42 stream."""
    counter = b"circuitcraft.uniform/1" + (42).to_bytes(4, "big") + row.to_bytes(4, "big")
    draws = []
    for col in range(4):
        digest = sha256(counter + col.to_bytes(4, "big")).digest()
        draws.append((int.from_bytes(digest[:8], "big") >> 11) / 2**53)
    first, other = [math.sqrt(-2 * math.log1p(-draws[i])) * math.cos(math.tau * draws[i+1])
                    for i in (0, 2)]
    # For two columns the copula transform has a direct solution. Use erf
    # instead of the solver's series expansion for the normal CDF.
    rho = 2 * math.sin(math.pi * .9 / 6)
    second = rho * first + math.sqrt(1 - rho**2) * other
    return [10000 + 100 * math.erf(x / math.sqrt(2)) for x in (first, second)]


def _study_population(spec, divider):
    """Compute expected parameter sets at 27 °C in the original sample order."""
    require(spec["temperatures_c"] == [-40, 27, 85] and spec["probe"] == "voltage"
            and spec["measure"] == "last", "changed study conditions")
    if divider:
        parts = [dict(reference=ref, tolerance_pct=1.) for ref in ("R1", "R2")]
        require(spec["kind"] == "monte_carlo" and spec["parts"] == parts
                and all(numeric(p["tolerance_pct"]) for p in spec["parts"])
                and type(spec["samples"]) is int and spec["samples"] == 1024
                and type(spec["seed"]) is int and spec["seed"] == 42 and spec.get("points") is None
                and spec["correlation"] == [[1., .9], [.9, 1.]]
                and all(vector(row, 2) for row in spec["correlation"]), "changed matched population")
        return [_matched_pair(i) for i in range(1024)], (50e-6, 55e-6)
    parts = [dict(reference="VIN", parameter="DC", tolerance_pct=3.),
             dict(reference="S1", parameter="RON", tolerance_pct=30., tc_ppm_per_c=4000.),
             dict(reference="ILOAD", parameter="DC", tolerance_pct=10.)]
    require(spec["kind"] == "worst_case" and type(spec["points"]) is int and spec["points"] == 5
            and spec["parts"] == parts and spec.get("samples") is None and spec.get("seed") is None
            and spec.get("correlation") is None, "changed switch population")
    return [(4.85 + .075 * (i % 5), .021 + .0045 * (i // 5 % 5), .9 + .05 * (i // 25))
            for i in range(125)], (0., .004, 0.)


def study_checks(name, result):
    """Check the ordered physical inputs, then recompute each solution and its statistics."""
    divider = name == "matched-divider.json"
    require(divider or name == "hot-switch.json", "unexpected study")
    size, low, high = (1024, 1.645, 1.655) if divider else (125, 4.8, 5.2)
    expected_all = 983 if divider else 123
    spec = result["study"]
    data = result["study_result"]
    summary = data["temperature_summary"]
    groups = summary["by_temperature"]
    rows = data["rows"]
    require((spec["lower"], spec["upper"]) == (low, high) and
            len(rows) == 3 * size and len(groups) == 3 and type(summary["combinations"]) is int
            and summary["combinations"] == size,
            "changed study limits or population")
    population, tempcos = _study_population(spec, divider)
    nominal = 1.65 if divider else 4.97
    solved = result["nominal"]["analyses"]
    require(data["unit"] == "V" and numeric(data["nominal"]) and abs(data["nominal"] - nominal) < 1e-10
            and len(solved) == 1 and solved[0]["kind"] == "op" and vector(solved[0]["voltages_v"]["out"], 1)
            and abs(solved[0]["voltages_v"]["out"][0] - nominal) < 1e-10, "invalid study nominal")
    across = [True] * size
    all_values = []
    for i, temperature in enumerate((-40, 27, 85)):
        group = groups[i]
        require(group["temperature_c"] == temperature, "wrong temperature group")
        values = []
        for j, row in enumerate(rows[i*size:(i+1)*size]):
            parts = row["values_si"]
            require(row["temperature_c"] == temperature and vector(parts, 2 if divider else 3)
                    and min(parts) > 0 and numeric(row["value"]), "invalid study row")
            require(all(math.isclose(value, baseline * (1 + tc * (temperature - 27)), rel_tol=1e-10)
                        for value, baseline, tc in zip(parts, population[j], tempcos)),
                    f"study parameters at {temperature} C, run {j+1}")
            if divider:
                expected = 3.3 * parts[1] / sum(parts)
            else:
                expected = parts[0] - parts[1] * parts[2]
            good = low <= expected <= high
            require(abs(row["value"] - expected) <= 1e-10 and row["pass"] is good,
                    f"study mismatch at {temperature} C, run {j+1}")
            values.append(expected)
            across[j] &= good
        check_statistics(group["summary"], values, low, high)
        all_values.extend(values)
    check_statistics(data["summary"], all_values, low, high)
    require(type(summary["passed_at_all_temperatures"]) is int
            and sum(across) == summary["passed_at_all_temperatures"] == expected_all,
            "changed all-temperature result")
    worst = data["worst_case"]
    margins = [min(v - low, high - v) for v in all_values]
    require(numeric(worst["margin"]) and abs(worst["margin"] - min(margins)) < 1e-10,
            "incorrect study margin")
    for key, values, pick in [("min_row", all_values, min), ("max_row", all_values, max),
                              ("limiting_row", margins, min)]:
        require(type(worst[key]) is int and worst[key] == values.index(pick(values)) + 1,
                "incorrect study " + key)
    return dict(min_v=min(all_values), max_v=max(all_values), combinations=size,
                passed_at_all_temperatures=sum(across), passed_runs=data["summary"]["passed"],
                failed_runs=len(rows)-data["summary"]["passed"])


def check_statistics(summary, values, low, high):
    mean = math.fsum(values) / len(values)
    ordered = sorted(values)
    expected = dict(min=min(values), max=max(values), mean=mean,
                    stddev=math.sqrt(math.fsum((v-mean)**2 for v in values)/len(values)))
    for p in (5, 50, 95):
        x = p * (len(ordered)-1) / 100
        expected[f"p{p:02d}"] = ordered[int(x)] + (x-int(x)) * (ordered[math.ceil(x)]-ordered[int(x)])
    require(type(summary["passed"]) is int and summary["passed"] == sum(low <= v <= high for v in values)
            and all(numeric(summary[k]) and abs(summary[k]-v) < 1e-10 for k, v in expected.items()),
            "incorrect study statistics")


def measure(command, result, check):
    if command in ("solve", "trace", "mixed", "study"):
        key = "runs" if command == "study" else "samples"
        require(type(check[key]) is int and check[key] > 0, "invalid preflight count")
    if command == "solve":
        total = 0
        for a in result["analyses"]:
            kind = a["kind"]
            require(kind in ANALYSES, "unknown analysis")
            key = {"tran": "time_s", "dc": "values"}.get(kind, "frequency_hz")
            count = 1 if kind == "op" else axis(a[key])
            if kind == "noise":
                require(all(vector(a[k], count) and min(a[k]) >= 0 for k in
                            ("output_v_per_sqrt_hz", "input_per_sqrt_hz", "gain"))
                        and all(numeric(a[k]) and a[k] > 0 for k in ("output_rms_v", "input_rms")),
                        "noise spectrum")
            else:
                traces(a, count, ac=kind == "ac")
            total += count
        require(total > 0 and total == check["samples"], "analysis length mismatch")
        return total
    if command in ("trace", "mixed"):
        count = axis(result["time_s"])
        traces(result, count)
        require(check["samples"] == count, "sample count mismatch")
        if command == "trace":
            require(type(result["check"]["samples"]) is int and result["check"] == check, "trace check mismatch")
        else:
            check_ticks(result, count, check["ticks"])
        return count
    if command == "study":
        rows = result["study_result"]["rows"]
        require(isinstance(rows, list) and all(isinstance(r, dict) for r in rows)
                and result["nominal"]["format"] == FORMATS["solve"] and
                result["nominal"]["matrix"] == result["matrix"] and 0 < len(rows) == check["runs"],
                "study run mismatch")
        return len(rows)
    if command == "periodic":
        cycle = result["last_cycle"]
        n = axis(cycle["time_s"])
        require(vector(cycle["voltage_v"], n) and vector(cycle["current_a"], n), "incomplete period")
        return n
    points = result["bins" if command == "spectrum" else "points"]
    # Phase is undefined for harmonics below the numerical floor.
    if command == "spectrum":
        require(all(numeric(row["peak"]) and row["peak"] >= 0 and
                    (numeric(row["phase_deg"]) or (row["phase_deg"] is None and row["peak"] <= 1e-12))
                    for row in points), "invalid spectrum amplitude or phase")
    else:
        require(all(numeric(row["gain_db"]) and numeric(row["phase_deg"]) for row in points),
                "invalid frequency response")
    return axis([row["frequency_hz"] for row in points])


def verification_summary(report, solution, result_digest):
    """Bind each independent audit to the exact netlist and sample grid."""
    require(report["format"] == "circuitcraft.verification/1"
            and report["result_sha256"] == result_digest and
            all(report[k] == solution[k] for k in ("version", "matrix", "input_sha256")) and
            len(report["analyses"]) == len(solution["analyses"]) > 0, "verification identity mismatch")
    backend = report["matrix"]["backend"]
    other = "dense" if backend == "sparse" else "sparse"
    require(report["comparison_backend"] == other, "no independent matrix comparison")
    if report["status"] == "fail":
        for audit in report["analyses"]:
            for check in audit["checks"]:
                if check["violations"]:
                    w = check["worst"]
                    raise ValueError(f"{audit['kind']} {check['id']} at {w['probe']} sample {w['sample']}"
                                     f" error={w['absolute_error']} limit={w['allowed_error']}")
        raise ValueError("failed verification without violation details")
    checked, skipped = 0, 0
    checks, reasons = {}, {}
    for i, (audit, analysis) in enumerate(zip(report["analyses"], solution["analyses"])):
        kind = analysis["kind"]
        key = {"dc": "values", "tran": "time_s"}.get(kind, "frequency_hz")
        n = 1 if kind == "op" else len(analysis[key])
        units = {"op": "", "tran": "s", "ac": "Hz", "noise": "Hz", "dc": analysis.get("unit")}
        require(audit["kind"] == kind and audit["index"] == i and audit["samples"] == n
                and all(type(audit[k]) is int for k in ("index", "samples"))
                and audit["axis_unit"] == units[kind] and audit["diagnostics"] == [],
                "missing analysis or unexpected diagnostics")
        by_id = {c["id"]: c for c in audit["checks"]}
        require(len(by_id) == len(audit["checks"]), "duplicate check id")
        # These small installed examples and nominal Rev A fixtures expose
        # both current and voltage laws and have a complete comparison run.
        if kind == "noise":
            full = dict(noise_contributions_rms=1, input_referred_noise=n,
                        backend_output_density=n, backend_input_density=n, backend_gain=n)
            required = set(full)
        else:
            full = dict(backend_voltage=n*len(analysis["voltages_v"]),
                        backend_current=n*len(analysis["currents_a"]))
            if kind == "tran":
                full.update(refinement_voltage=full["backend_voltage"],
                            refinement_current=full["backend_current"])
            required = set(full) | {"kcl", "constitutive_voltage", "constitutive_current"}
        require(required <= by_id.keys(), "missing numerical checks")
        gaps = 0
        for name, c in by_id.items():
            count, missing = c["checked"], c["skipped"]
            require(all(type(x) is int and x >= 0 for x in (count, missing)) and count + missing > 0
                    and type(c["violations"]) is int and c["violations"] == 0 and
                    c["status"] == ("pass" if not missing else ("partial" if count else "not_checked"))
                    and (name not in required or count > 0), "failed or missing check " + name)
            gaps_by_reason = c.get("reasons", {})
            require(all(k and type(v) is int and v > 0 for k, v in gaps_by_reason.items())
                    and sum(gaps_by_reason.values()) == missing, "missing skip reasons")
            for reason, total in gaps_by_reason.items():
                reasons[reason] = reasons.get(reason, 0) + total
            if name in full:
                require(count == full[name] and missing == 0, "incomplete coverage for " + name)
            if count:
                w = c["worst"]
                require(numeric(w["ratio"]) and 0 <= w["ratio"] <= 1 and
                        type(w["sample"]) is int and 0 <= w["sample"] < n and
                        numeric(w["absolute_error"]) and numeric(w["allowed_error"])
                        and 0 <= w["absolute_error"] <= w["allowed_error"] and w["allowed_error"] > 0
                        and math.isclose(w["ratio"], w["absolute_error"]/w["allowed_error"], rel_tol=1e-12)
                        and numeric(c["max_absolute_error"]) and w["absolute_error"] <= c["max_absolute_error"]
                        and (w["at"] is None if kind == "op" else
                             numeric(w["at"]) and w["at"] == analysis[key][w["sample"]]),
                        "invalid worst sample for " + name)
            checks[name] = checks.get(name, 0) + count
            checked += count
            gaps += missing
        if kind != "noise":
            # In these fixtures every visible node has a complete current row.
            # Linear storage has one law at t=0 and one per subsequent interval.
            laws = ("constitutive_voltage", "constitutive_current", "refined_charge", "refined_flux")
            require(by_id["kcl"]["checked"] == full["backend_voltage"] and
                    sum(by_id[k]["checked"] + by_id[k]["skipped"] for k in laws if k in by_id)
                    == full["backend_current"], "incomplete node or device coverage")
        require(audit["status"] == ("partial" if gaps else "pass"), "contradictory analysis status")
        skipped += gaps
    require(all(type(report[k]) is int for k in ("checked", "skipped", "violations"))
            and report["status"] == ("partial" if skipped else "pass") and
            (report["checked"], report["skipped"], report["violations"]) == (checked, skipped, 0),
            "contradictory numerical summary")
    return dict(status=report["status"], checked=checked, skipped=skipped,
                result_sha256=result_digest, comparison_backend=other, checks=checks, reasons=reasons)


def exercise(cli, cwd, command, path, version, verify=False):
    require(path.stat().st_size <= LIMITS["netlist_bytes" if command == "solve" else "request_bytes"],
            "large example")
    data = path.read_bytes()
    digest = sha256(data).hexdigest()
    summary = {}
    if command in CHECKS:
        pre = CHECKS[command]
        summary = invoke(cli, cwd, [pre, "--matrix", "auto", "-"], data)
        provenance(pre, summary, digest, version)
    result, result_digest = invoke(cli, cwd, [command, "--matrix", "auto", "-"], data, with_digest=True)
    matrix = provenance(command, result, digest, version)
    if summary:
        require(matrix == summary["matrix"], "preflight matrix differs")
    row = dict(name=path.name, command=command, input_sha256=digest, matrix=matrix,
               count=measure(command, result, summary))
    if command == "solve":
        row["analyses"] = [a["kind"] for a in result["analyses"]]
        if verify:
            row["verification"] = verification_summary(
                invoke(cli, cwd, ["verify", "-"], data), result, result_digest)
    if command == "periodic":
        row["violations"] = result["violations"]
        require(isinstance(row["violations"], list) and result.get("status"), "missing periodic status")
    if "status" in result:
        row["analysis_status"] = result["status"]
    validate = {"solve": analog_checks, "study": study_checks}.get(command, signal_checks)
    row["measurements"] = validate(path.name, result)
    return row


def _analog_noise(op, noise):
    # Input-referred thermal noise of RS and RF || RG, plus both independent
    # input currents, the white voltage source and its 100 Hz flicker corner.
    white = (4 * 1.380649e-23 * 300.15 * (2000 + 5000)
             + (0.8e-12)**2 * (2000**2 + 5000**2) + (4e-9)**2)
    flicker = (4e-9)**2 * 100
    a, gbw = 0.5 + 1e-5, 1e7
    lo, hi = 20, 22050
    require(abs(op["voltages_v"]["out"][0] - 1 / a) < 1e-7 and
            (noise["output"], noise["source"], noise["input_unit"]) == ("out", "VIN", "V"),
            "preamp bias or input reference")
    cols = [noise[k] for k in ("frequency_hz", "gain", "input_per_sqrt_hz", "output_v_per_sqrt_hz")]
    require(all(len(col) == 123 for col in cols), "preamp sweep length")
    for i, (f, gain, vin, vout) in enumerate(zip(*cols)):
        require(math.isclose(f, min(hi, lo * 10**(i / 40))), "preamp frequency")
        h = 1 / math.hypot(a, f / gbw)
        density = math.sqrt(white + flicker / f)
        require(math.isclose(gain, h, rel_tol=1e-6) and math.isclose(vin, density, rel_tol=1e-6)
                and math.isclose(vout, h * density, rel_tol=1e-6), "preamp noise density or gain")
    # Integrate the closed-loop transfer analytically over the exact band.
    bw = gbw / a * (math.atan(hi / (a * gbw)) - math.atan(lo / (a * gbw)))
    lf = math.log(hi / lo * math.hypot(a, lo / gbw) / math.hypot(a, hi / gbw)) / a**2
    require(math.isclose(noise["input_rms"], math.sqrt(white * (hi - lo) + flicker * math.log(hi / lo)),
                         rel_tol=1e-6) and
            math.isclose(noise["output_rms_v"], math.sqrt(white * bw + flicker * lf), rel_tol=1e-6),
            "preamp integrated noise")
    return dict(input_rms_v=noise["input_rms"], output_rms_v=noise["output_rms_v"])


def _adc_quality(result):
    q, bins = result["quality"], result["bins"]
    n, fs, cycles, lsb = 4096, 125000, 31, 3.3 / 4096
    freq = cycles * fs / n
    require(result["samples"] == n and len(bins) == n // 2 + 1 and result["window"] == "rectangular"
            and math.isclose(result["sample_rate_hz"], fs) and q["coherent"] is True
            and q["quantizer_bits"] == 12 and q["overrange_samples"] == 0
            and math.isclose(q["lsb"], lsb), "12-bit ADC capture")
    # Reconstruct the ideal ADC independently in the time domain. The two
    # samples exactly on a code threshold may round either way across hosts.
    sine = [math.sin(math.tau * cycles * i / n) for i in range(n)]
    samples = [(math.floor((1.65 + 1.5 * s) / lsb) + .5) * lsb for s in sine]
    dc = math.fsum(samples) / n
    peak = 2 * math.fsum(x * s for x, s in zip(samples, sine)) / n
    residual = math.sqrt(math.fsum((x - dc - peak * s)**2 for x, s in zip(samples, sine)) / n)
    tone = q["fundamental"]
    require(abs(q["dc"] - dc) < 1e-6 and abs(tone["peak"] - peak) < 1e-6
            and math.isclose(tone["frequency_hz"], freq) and abs(tone["phase_deg"] + 90) < .001
            and math.isclose(bins[cycles]["peak"], tone["peak"])
            and math.isclose(q["signal_rms"], peak / math.sqrt(2), rel_tol=1e-6), "ADC fundamental")
    # Parseval's identity on a one-sided spectrum. Nyquist has no mirror.
    require(all(math.isclose(b["frequency_hz"], i * fs / n) and b["peak"] >= 0
                for i, b in enumerate(bins)), "ADC bins")
    band = q["in_band"]
    require(band["band_hz"] == [20, 20000] and math.isclose(band["first_bin_hz"], fs / n)
            and math.isclose(band["last_bin_hz"], 655 * fs / n), "ADC analysis band")
    for row, stop in [(q, n // 2), (band, 655)]:
        rms = math.sqrt(math.fsum(bins[i]["peak"]**2 / (1 if i == n // 2 else 2)
                                  for i in range(1, stop + 1) if i != cycles))
        require(rms > 0 and math.isclose(row["noise_distortion_rms"], rms, rel_tol=1e-6)
                and abs(row["sinad_db"] - 20 * math.log10(q["signal_rms"] / rms)) < 1e-4
                and math.isclose(row["thdn_percent"], 100 * rms / q["signal_rms"], rel_tol=1e-6),
                "ADC integrated residual")
    require(abs(q["enob_bits"] - math.log2(lsb * n / (math.sqrt(12) * residual))) < .002
            and abs(q["noise_distortion_rms"] - residual) < 2e-7 and 77.5 < band["sinad_db"] < 78.2,
            "ADC quantization error")
    return dict(sinad_db=q["sinad_db"], in_band_sinad_db=band["sinad_db"], enob_bits=q["enob_bits"])


def _two_tone(result):
    imd, bins = result["intermodulation"], result["bins"]
    # Expand x + 0.05 x² + 0.02 x³ for two equal 0.5 V peak sine waves.
    carrier = .5 + 2.25 * .02 * .5**3
    second, third = .05 * .5**2, .75 * .02 * .5**3
    require(len(bins) == 501 and imd["coherent"] is True and abs(imd["dc"] - second) < 1e-8,
            "two-tone DC or record")

    def verify_tone(tone, freq, peak, phase):
        for sample in (tone, bins[freq // 100]):
            require(math.isclose(sample["frequency_hz"], freq) and abs(sample["peak"] - peak) < 1e-8
                    and abs(math.remainder(sample["phase_deg"] - phase, 360)) < .001, "two-tone phasor")

    verify_tone(imd["lower"], 900, carrier, -90)
    verify_tone(imd["upper"], 1100, carrier, -90)
    remaining = {200: 0, 2000: 180, 700: -90, 1300: -90, 2900: 90, 3100: 90}
    for product in imd["products"]:
        f = round(product["tone"]["frequency_hz"])
        order, peak = (2, second) if f in (200, 2000) else (3, third)
        require(f in remaining and product["order"] == order
                and abs(product["dbc"] - 20 * math.log10(peak / carrier)) < 1e-5, "IM product")
        verify_tone(product["tone"], f, peak, remaining.pop(f))
    require(not remaining and abs(imd["worst_close_in_im3_dbc"] - 20 * math.log10(third / carrier)) < 1e-5,
            "third-order intermodulation")
    return dict(carrier_peak_v=imd["lower"]["peak"], im3_dbc=imd["worst_close_in_im3_dbc"])


def _three_pole(result):
    # L(f) = 4 / (1 + j f/1kHz)^3. Compare unwrapped phase and both crossings.
    points = result["points"]
    require(len(points) == 601 and result["status"] == "margins_available", "loop sweep")
    for i, row in enumerate(points):
        f = 10**(i / 100)
        gain = 4 / math.hypot(1, f / 1000)**3
        require(math.isclose(row["frequency_hz"], f) and abs(row["gain_db"] - 20 * math.log10(gain)) < 1e-5
                and abs(row["phase_deg"] + 3 * math.degrees(math.atan(f / 1000))) < 1e-5, "loop response")
    unity = math.sqrt(4**(2 / 3) - 1)
    for key, f, metric, expected in [
        ("unity_gain_crossings", 1000 * unity, "phase_margin_deg", 180 - 3 * math.degrees(math.atan(unity))),
        ("phase_crossings", 1000 * math.sqrt(3), "gain_margin_db", 20 * math.log10(2)),
    ]:
        crossings = result[key]
        require(len(crossings) == 1 and crossings[0]["direction"] == "falling"
                and math.isclose(crossings[0]["frequency_hz"], f, rel_tol=1e-4)
                and abs(crossings[0][metric] - expected) < .01
                and math.isclose(crossings[0][metric], result["minimum_" + metric]), "loop margin")
    return dict(phase_margin_deg=result["minimum_phase_margin_deg"], gain_margin_db=result["minimum_gain_margin_db"])


def _buck_cycle(result):
    cycle, stats = result["last_cycle"], result["steady_state"]
    t, v, a = cycle["time_s"], cycle["voltage_v"], cycle["current_a"]
    require(math.isclose(t[0], 348e-6) and math.isclose(t[-1], 350e-6) and math.isclose(result["period_s"], 2e-6)
            and result["cycles_in_tolerance"] >= 3 and result["drift_detected"] is False, "buck settling")

    def mean(points):
        return math.fsum((p + q) * (end - start) / 2 for p, q, start, end in
                         zip(points, points[1:], t, t[1:])) / (t[-1] - t[0])

    voltage, current = mean(v), mean(a)
    ripple = max(v) - min(v)
    checks = dict(mean_v=voltage, mean_a=current, ripple_v_pp=ripple,
                  rms_a=math.sqrt(mean([i*i for i in a])), peak_abs_a=max(map(abs, a)))
    require(all(abs(stats[k] - value) < 2e-6 for k, value in checks.items()), "buck waveform integrals")
    # Approximately 2.5 V across 10 µH for each 1 µs half-cycle.
    require(abs(current - (voltage / 2.5 + .24)) < 1e-4 and abs(voltage - 2.4) < .03
            and .013 < ripple < .015 and .24 < max(a) - min(a) < .26
            and checks["peak_abs_a"] < 1.5, "buck steady-state load balance")
    require(result["status"] == "out_of_spec" and sorted(result["violations"]) == ["peak_current", "peak_voltage"]
            and 2.7 < result["peak_v"] < 5 and result["peak_current_a"] > 1.7, "buck startup violations")
    return dict(**checks, peak_v=result["peak_v"], peak_current_a=result["peak_current_a"])


def _rc_ramp(initial, start, end, duration, tau):
    # First-order response to a linear ramp, with time in any consistent unit.
    u = duration / tau
    return end + (initial - start) * math.exp(-u) + (end - start) * math.expm1(-u) / u


def _mixed_capture(result, divider):
    t, volts, amps = result["time_s"], result["voltages_v"], result["currents_a"]
    bits, indices = result["digital"], result["tick_indices"]
    if divider:
        q = [bool(i % 2) for i in range(11)]
        require(bits["q"] == q and bits["q_bar"] == [not b for b in q] and indices == list(range(0, 61, 6))
                and len(t) == 61, "toggle divider")
        prev, voltage = 0., 0.
        for i, (time, out, drive) in enumerate(zip(t, volts["out"], volts["clk"])):
            tick, k = divmod(i, 6)
            us = tick * 10 + [0, 1, 2, 4, 6, 8][k]
            require(abs(time - us * 1e-6) < 1e-12 and abs(drive - 3.3 * q[tick if k else max(0, tick-1)]) < 1e-8,
                    "divider clock timing")
            if i:
                voltage = _rc_ramp(voltage, prev, drive, time - t[i-1], 10e-6)
            prev = drive
            require(abs(out - voltage) < 1e-5 and abs(amps["C1"][i] - (drive - out) / 1000) < 1e-9,
                    "divider RC response")
        return dict(high_ticks=sum(q), final_v=voltage)

    # Recreate every tick before decimation. The load ramps to 500 µA from
    # 200 to 200.1 ms. Each 100 µs tick starts with a 10 µs drive transition.
    sense, drive, heat = 0., 0., True
    history = []
    for j in range(4001):
        if sense <= 1.4 or sense >= 1.8:
            heat = sense <= 1.4
        target = 3.3 * heat
        drop = .5 if j > 2000 else 0.
        after = .5 if j >= 2000 else 0.
        edge = _rc_ramp(sense, drive - drop, target - drop - .1 * (after - drop), 10, 1000)
        if j >= 3800:
            history.append((heat, drive, sense, edge))
        sense = _rc_ramp(edge, target - drop - .1 * (after - drop), target - after, 90, 1000)
        drive = target
    cap = result["capture"]
    clocks = list(range(0, 200, 13)) + [200]
    flags = [p[0] for p in history]
    require(len(t) == 401 and indices == [2*j for j in clocks] and bits["heat"] == [flags[j] for j in clocks]
            and cap["tick_numbers"] == [3800 + j for j in clocks], "feedback tick alignment")
    for i, time in enumerate(t):
        j, half = divmod(i, 2)
        bit, prev, sample, edge = history[j]
        target = 3.3 * bit
        expected = _rc_ramp(edge, target - .5, target - .5, 38, 1000) if half else sample
        require(abs(time - (.38 + j * 1e-4 + half * 48e-6)) < 1e-12
                and abs(volts["sense"][i] - expected) < 1e-5 and abs(amps["Iload"][i] - .0005) < 1e-10
                and abs(volts["drive"][i] - (target if half else prev)) < 1e-8, "feedback RC response")
    changes = sum(a != b for a, b in zip(flags, flags[1:]))
    repeat = cap["comparison"]
    require(cap["activity"]["heat"] == dict(high_ticks=sum(flags), transitions=changes, drive_intervals=200,
                                           high_intervals=sum(flags[:-1])) and flags[8:] == flags[:-8]
            and cap["repeat"]["period_ticks"] == 8 and repeat["passed"] is True
            and repeat["compared_ticks"] == 193 and repeat["digital_mismatches"] == 0, "feedback activity")
    return dict(high_ticks=sum(flags), transitions=changes, period_ticks=8)


def _captured_trace(result, long_record):
    t, v = result["time_s"], result["voltages_v"]["out"]
    amps = result["currents_a"]["C1"]
    if not long_record:
        diode = result["currents_a"]["D1"]
        require(len(t) == 201 and abs(v[0]) < 1e-8 and .64 < max(v) < .65, "diode transient")
        errors = []
        thermal_v = 1.380649e-23 * 300.15 / 1.602176634e-19
        for i, (time, out, ic, current) in enumerate(zip(t, v, amps, diode)):
            supply = 3.3 if 1 <= i % 100 <= 51 else 0.
            errors.append(abs((supply - out) / 100 - ic - current))
            # The diode includes 1 Ω in series with a 1 pA junction.
            require(abs(time - i * 1e-6) < 1e-12 and 0 <= current <= .033
                    and abs(out - current - thermal_v * math.log1p(current / 1e-12)) < 1e-6, "diode voltage")
        require(max(errors) < 1e-8, "diode KCL")
        # Integrate displayed samples, allowing for unrecorded substeps near
        # the diode knee. KCL alone would also accept a DC sweep of the pulse.
        charge, worst = 0., 0.
        for i in range(1, len(t)):
            charge += .5 * (amps[i-1] + amps[i]) * (t[i] - t[i-1])
            worst = max(worst, abs(charge - 1e-6 * (v[i] - v[0])))
        require(worst < 2e-9, "capacitor charge")
        return dict(peak_v=max(v), max_kcl_error_a=max(errors), max_charge_error_c=worst)
    # A 50 µs dip with 10 µs recovery falls between 200 µs display samples.
    end = _rc_ramp(3.3, 3.3, 2.8, 50, 100)
    recovery = [_rc_ramp(end, 2.8, 2.8 + .05 * i, i, 100) for i in range(1, 11)]
    low = result["extrema"]["V(out)"]
    require(result["check"]["grid_samples"] == 250001 and len(t) == 151 and min(v) > 3.25
            and abs(low["min"] - min(recovery)) < .0003
            and abs(low["min_time_s"] - (.230051 + recovery.index(min(recovery)) * 1e-6)) < 1e-12,
            "long trace narrow dip")
    for i, (time, out, current) in enumerate(zip(t, v, amps)):
        expected = 3.3 if i <= 50 else 3.3 + (recovery[-1] - 3.3) * math.exp(-(i * 200 - 10060) / 100)
        require(abs(time - (.22 + i * .0002)) < 1e-12 and abs(result["voltages_v"]["in"][i] - 3.3) < 1e-8
                and abs(out - expected) < 1e-5 and abs(current - (3.3 - out) / 1000) < 1e-9, "long trace RC tail")
    return dict(grid_min_v=low["min"], grid_min_s=low["min_time_s"], captured_min_v=min(v))


def signal_checks(name, result):
    if name in ("divider.json", "settling.json"):
        return _mixed_capture(result, name == "divider.json")
    if name in ("trace.json", "long-trace.json"):
        return _captured_trace(result, name == "long-trace.json")
    return {"adc-quality.json": _adc_quality, "two-tone.json": _two_tone,
            "three-pole.json": _three_pole, "buck.json": _buck_cycle}[name](result)


def analog_checks(name, result):
    """Check circuit-specific terminal behavior independently of report dimensions."""
    analyses = result["analyses"]
    expected = {
        "orion-reset.cir": ["op", "ac", "tran"],
        "driver.cir": ["op", "ac", "tran"],
        "instrumentation.cir": ["op", "dc", "ac"],
        "comparator.cir": ["tran"],
        "acquisition.cir": ["tran"],
        "preamp.cir": ["op", "noise"],
    }
    require([a["kind"] for a in analyses] == expected.get(name), "unexpected analog analyses")
    if name == "preamp.cir":
        return _analog_noise(*analyses)

    def sweep(ac, node, start, decades, steps, transfer, tolerance):
        freq, values = ac["frequency_hz"], ac["voltages_v"][node]
        require(len(values) == len(freq) == decades * steps + 1, "AC sweep length")
        for i, (f, pair) in enumerate(zip(freq, values)):
            require(math.isclose(f, start * 10**(i / steps)), "AC frequency")
            require(abs(complex(*pair) / transfer(f) - 1) < tolerance, "AC gain or phase")

    if name == "instrumentation.cir":
        op, dc, ac = analyses
        # The two cascaded stages have noise gains 11 and 2. Allow finite
        # open-loop gain, input resistance and output loading.
        gain = 1 + 2 * 10000 / 2000
        bias = op["voltages_v"]["out"][0]
        require(abs(bias - (1.65 + gain * .01)) < 1e-4, "instrumentation bias")
        x, y = dc["values"], dc["voltages_v"]["out"]
        require(len(x) == len(y) == 21 and all(
            abs(v - (i - 10) * .01) < 1e-12 and abs(out - (1.65 + gain * v)) < 2e-4
            for i, (v, out) in enumerate(zip(x, y))), "instrumentation differential sweep")
        sweep(ac, "out", 100, 5, 12, lambda f: gain / (1 + 1j * gain * f / 1e7)
              / (1 + 2j * f / 1e7), 4e-4)
        return dict(bias_v=bias, differential_gain_v_per_v=(y[-1] - y[0]) / (x[-1] - x[0]))

    t, volts = analyses[-1]["time_s"], analyses[-1]["voltages_v"]
    step, n = {"orion-reset.cir": (10e-6, 5001), "comparator.cir": (10e-9, 3201)}.get(name, (10e-9, 1001))
    require(len(t) == n and all(abs(time - i * step) < 1e-13 for i, time in enumerate(t)),
            "unexpected transient grid")
    if name == "orion-reset.cir":
        op, ac, _ = analyses
        tau, ramp = 10000 * 1e-6, 100e-6
        require(op["voltages_v"]["RESET"] == [0], "RESET bias")
        sweep(ac, "RESET", 1, 3, 10, lambda f: 1 / (1 + 2j * math.pi * f * tau), 1e-7)
        for time, measured in zip(t, volts["RESET"]):
            up = min(time, ramp)
            response = up + tau * math.expm1(-up / tau) * math.exp(-(time - up) / tau)
            require(abs(measured - 3.3 * response / ramp) < 1e-6, "RESET ramp response")
        return dict(reset_50ms_v=volts["RESET"][-1])

    if name == "driver.cir":
        op, ac, _ = analyses
        # Loaded unity feedback with a 50 Hz open-loop pole.
        k, load = 10 / 1e9, 1 + 10 / 10000 + 10 / 1e9

        def follower(f):
            gain = 1e5 / (1 + 1j * f / 50)
            return (gain + k) / (gain + load)

        sweep(ac, "out", 10, 7, 20, follower, 1e-7)
        out, bias = volts["out"], op["voltages_v"]["out"][0]
        low, high = [(1e5 * (v + .001) + k * v) / (1e5 + load) for v in (.5, 2.5)]
        require(abs(bias - low) < 1e-6 and abs(out[450] - high) < 1e-6 and abs(out[950] - low) < 1e-6,
                "follower offset or settling")
        rise, fall = out[250] - out[150], out[750] - out[650]
        require(.995 < rise < 1.001 and -1.001 < fall < -.995, "follower slew rate")
        return dict(bias_v=bias, rise_v_per_us=rise, fall_v_per_us=fall)

    if name == "comparator.cir":
        out = volts["out"]
        high = 3.3 * 100000 / 100020
        # Half-rail crossings follow the +/-50 mV hysteresis thresholds and
        # 100 ns delay. The inner reversal at 15–18 us must not toggle.
        edges = [t[i] + step * (high / 2 - a) / (b - a)
                 for i, (a, b) in enumerate(zip(out, out[1:])) if (a >= high / 2) != (b >= high / 2)]
        require(len(edges) == 2 and abs(edges[0] - 5.6e-6) < 11e-9 and
                abs(edges[1] - (18.1 + .06 / .051) * 1e-6) < 21e-9, "comparator hysteresis or delay")
        require(all(abs(out[i]) < 1e-6 for i in [0, 2800]) and
                all(abs(out[i] - high) < 1e-6 for i in [1000, 1500, 1800]), "comparator rails")
        return dict(rising_s=edges[0], falling_s=edges[1])

    # The two 20 pF capacitors share a clock but see different source resistances.
    for node, rs in (("sampled", 1000), ("lag", 100000)):
        out = volts[node]
        tau = (rs + 80) * 20e-12
        require(all(abs(v - .25) < 1e-6 for v in out[:201]), "hold capacitor bias")
        for start, stop, value in [(200, 700, 2.5), (700, 1000, .5)]:
            # Once fully on, charge follows a first-order RC response.
            first = out[start + 1]
            for j in range(start + 1, start + 100):
                expected = value + (first - value) * math.exp(-(t[j] - t[start + 1]) / tau)
                require(abs(out[j] - expected) < 2e-6, "acquisition RC response")
            # Both 10 ns clock ramps bound the full-on time to 980–1000 ns.
            bounds = [value + (out[start] - value) * math.exp(-dt / tau) for dt in (980e-9, 1e-6)]
            held = out[start + 100]
            require(min(bounds) - 1e-6 <= held <= max(bounds) + 1e-6 and
                    all(abs(v - held) < 1e-6 for v in out[start+100:stop+1]),
                    "acquisition time or hold voltage")
    return dict(fast_3p1us_v=volts["sampled"][310], slow_3p1us_v=volts["lag"][310])


# Reference parameters are independent of the fitted values in the CLI report.
# Analysis, physical component, unit, axis, nominal, known truth, points per set.
CALIBRATION_CASES = {
    "dc-divider": ("dc", "R2", "ohm", "V", 10e3, 12e3, 5),
    "ac-inductor": ("ac", "L1", "H", "Hz", 1e-3, 2e-3, 5),
    "rc-step": ("tran", "C1", "F", "s", 1e-6, 1.2e-6, 6),
}
CALIBRATION_FORMAT = "circuitcraft.calibration/1"


def _calibration_voltage(mode, at, component):
    if mode == "dc":
        return at * component / (10e3 + component)
    if mode == "ac":
        return 10 / math.hypot(10, math.tau * at * component)
    # All RC observations start at or after the 100 us ramp.
    tau, rise = 1e3 * component, 100e-6
    require(at >= rise, "unexpected RC observation before the ramp ends")
    return 3.3 + (_rc_ramp(0., 0., 3.3, rise, tau) - 3.3) * math.exp((rise-at)/tau)


def _calibration_set(dataset, actual, mode, nominal, truth, fitted, n, tolerance, degraded):
    source, points = dataset["source"], dataset["points"]
    require(source["kind"] == "synthetic" and "instrument" not in source and
            isinstance(source["id"], str) and source["id"] and actual["source"] == source and
            len(points) == len(actual["residuals"]) == n, "calibration provenance or point count")
    axis([p["at"] for p in points])
    # The negative example agrees only with the original component.
    passing = "baseline" if degraded else "calibrated"
    errors = {"baseline": [], "calibrated": []}
    for point, row in zip(points, actual["residuals"]):
        x, y, u = (point[k] for k in ("at", "value", "uncertainty"))
        require(all(numeric(v) and numeric(row[k]) and v == row[k] for k, v in point.items())
                and math.isclose(u, 2e-5 if mode == "ac" else 5e-5, rel_tol=1e-12) and
                math.isclose(y, _calibration_voltage(mode, x, nominal if degraded else truth),
                             rel_tol=1e-10, abs_tol=1e-12), "calibration observation or units")
        band = tolerance["absolute"] + tolerance["relative"] * abs(y)
        require(all(numeric(row[k]) for k in ("baseline", "prediction", "residual", "allowed"))
                and math.isclose(row["allowed"], band) and
                math.isclose(row["residual"], row["prediction"]-y, abs_tol=1e-13) and
                row["status"] == ("out_of_spec" if degraded else "pass"),
                "calibration residual or status")
        for phase, field, value in (("baseline", "baseline", nominal), ("calibrated", "prediction", fitted)):
            error = abs(row[field]-y)
            require(math.isclose(row[field], _calibration_voltage(mode, x, value),
                                 abs_tol=1e-6 if mode == "tran" else 1e-10)
                    and (error + u <= band if phase == passing else error > band + u),
                    "calibration prediction or tolerance")
            errors[phase].append(error)
    for phase, values in errors.items():
        metrics = actual[phase]
        passed = n if phase == passing else 0
        counts = dict(points=n, passed=passed, failed=n-passed, uncertain=0)
        require(all(type(metrics[k]) is int and metrics[k] == v for k, v in counts.items()) and
                numeric(metrics["rmse"]) and math.isclose(metrics["rmse"], math.hypot(*values)/math.sqrt(n),
                                                          abs_tol=1e-14), "calibration error statistics")


def _calibrate(cli, cwd, version, case, data, regression=False):
    mode, reference, unit, xunit, nominal, truth, n = CALIBRATION_CASES[case]
    req = record(data)
    require(all(req[r]["source"]["kind"] == "synthetic" for r in ("fit", "validation")),
            "preview requires synthetic calibration data")
    result = invoke(cli, cwd, ["calibrate", "--matrix", "auto", "-"], data)
    digest = sha256(data).hexdigest()
    status = "validation_regression" if regression else "pass"
    require(result["format"] == CALIBRATION_FORMAT and result["version"] == version and
            result["input_sha256"] == digest and result["analysis"] == mode and
            result["netlist_sha256"] == sha256(req["netlist"].encode()).hexdigest() and
            result["matrix"] == dict(unknowns=4 if mode == "dc" else 5, backend="dense") and
            result["source_kind"] == "synthetic" and result["hardware_verified"] is False and
            result["status"] == status and result["validation_degraded"] is regression and
            result["identifiable"] is True and result["at_bound"] is False, "calibration metadata or status")
    estimate = result["parameter"]
    fitted = estimate["fitted"]
    expected_tolerance = dict(absolute=1e-4 if mode == "ac" else 2e-4, relative=.001)
    require(estimate["reference"] == reference and estimate["unit"] == unit and estimate["nominal"] == nominal
            and all(estimate[k] == v for k, v in req["parameter"].items())
            and numeric(fitted) and math.isclose(fitted, truth, rel_tol=1e-5)
            and req["probe"] == result["probe"] == dict(kind="voltage", target="out", unit="V", axis_unit=xunit)
            and req["tolerance"] == result["tolerance"] == expected_tolerance,
            "calibration parameter, units or tolerance")
    require(req["fit"]["source"]["id"] != req["validation"]["source"]["id"] and
            len({p["at"] for role in ("fit", "validation") for p in req[role]["points"]}) == 2*n,
            "overlapping calibration observations")
    for role in ("fit", "validation"):
        _calibration_set(req[role], result[role], mode, nominal, truth, fitted, n, req["tolerance"],
                         regression and role == "validation")
    validation = result["validation"]["calibrated"]
    return dict(status=status, source_kind=result["source_kind"], hardware_verified=False, input_sha256=digest,
                parameter=reference, fitted=fitted, unit=unit, validation_rmse=validation["rmse"],
                validation_failed=validation["failed"])


def calibration_checks(root, cli, cwd, doc):
    # Older previews can have the command but no bundled calibration data.
    if "calibrate" not in doc["commands"] or not (root / "calibration").exists():
        return {}
    require(doc["commands"]["calibrate"] == CALIBRATION_FORMAT and
            doc["limits"]["calibration_bytes"] == LIMITS["request_bytes"], "incompatible calibration protocol")
    files = {}
    names = [case + ".json" for case in CALIBRATION_CASES]
    for name in names + ["rc-template.json", "rc-fit.csv", "rc-validation.csv"]:
        path = member(root, Path("calibration") / name)
        require(0 < path.stat().st_size <= LIMITS["request_bytes"], "invalid calibration input size")
        files[name] = path
    version = doc["version"]
    cases = {case: _calibrate(cli, cwd, version, case, files[case+".json"].read_bytes())
             for case in CALIBRATION_CASES}

    # Exercise the shipped converter, including units, source IDs and byte hashes.
    output = Path(cwd) / "rc-import.json"
    csv = subprocess.run([sys.executable, "-B", member(root, "calibration_csv.py"),
                          "--template", files["rc-template.json"], "--fit", files["rc-fit.csv"],
                          "--validation", files["rc-validation.csv"], "--kind", "synthetic", "--out", output],
                         cwd=cwd, capture_output=True, timeout=15)
    require(csv.returncode == 0 and not csv.stdout and not csv.stderr and output.is_file()
            and output.stat().st_size <= LIMITS["request_bytes"], "calibration CSV conversion failed")
    converted = output.read_bytes()
    request, original = record(converted), record(files["rc-step.json"].read_bytes())
    require(all(request[k] == original[k] for k in ("parameter", "netlist", "probe", "tolerance")),
            "calibration CSV template mismatch")
    for role in ("fit", "validation"):
        path = files["rc-"+role+".csv"]
        require(request[role]["source"] == dict(kind="synthetic", id=path.stem,
                artifact_sha256=sha256(path.read_bytes()).hexdigest()) and
                all(numeric(p[k]) and math.isclose(p[k], q[k], rel_tol=1e-12)
                    for p, q in zip(request[role]["points"], original[role]["points"]) for k in q),
                "calibration CSV provenance or scaling")
    cases["rc-csv"] = _calibrate(cli, cwd, version, "rc-step", converted)

    # Change only the held-out points to the 10 kOhm nominal response. The
    # fitted resistance must stay fixed while the validation verdict reverses.
    bad = record(files["dc-divider.json"].read_bytes())
    bad["validation"]["source"]["id"] = "nominal-holdout"
    for p in bad["validation"]["points"]:
        p["value"] = p["at"]/2
    negative = _calibrate(cli, cwd, version, "dc-divider", json.dumps(bad, allow_nan=False).encode(),
                          regression=True)
    require(negative["fitted"] == cases["dc-divider"]["fitted"], "validation data changed calibration")
    cases["validation_regression"] = negative
    return cases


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
        verify = "verify" in doc["commands"]
        if system == "macOS" and b"verification.js" in (app.parents[1]/"Resources/ui/index.html").read_bytes():
            require(verify, "verification UI needs the verify command")
        if verify:
            require(doc["commands"]["verify"] == "circuitcraft.verification/1",
                    "incompatible verification protocol")
        calibration = calibration_checks(root.resolve(), cli, tmp, doc)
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
                    rows.append(exercise(cli, tmp, command, examples[name], version, verify))
                except (ValueError, KeyError, TypeError, AttributeError, IndexError, ArithmeticError) as exc:
                    raise ValueError(f"{name}: {exc}") from exc
        require({kind for row in rows for kind in row.get("analyses", [])} == ANALYSES,
                "missing analysis family")
        return dict(format="circuitcraft.preview-checks/1", platform=system, version=version,
                    solver_sha256=sha256(cli.read_bytes()).hexdigest(), probe=PROBES,
                    rejected=rejected, examples=rows, passed=len(rows),
                    verification_supported=verify,
                    calibration_supported=bool(calibration), calibration=calibration,
                    out_of_spec=[r["name"] for r in rows if r.get("analysis_status") == "out_of_spec"],
                    studies_with_failed_runs=[r["name"] for r in rows
                                              if r["measurements"].get("failed_runs")])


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
