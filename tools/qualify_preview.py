#!/usr/bin/env python3
"""Run the development regression suites against an extracted, trusted desktop preview."""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

TOOLS = Path(__file__).resolve().parent
ROOT = TOOLS.parent
sys.path.insert(0, str(ROOT / "release"))
import manage_preview as manager
import check_preview as preview
from check_preview import require, record
import check_semiconductor
import compare_ngspice
import compare_noise

MODES = ("dense", "sparse")
CALIBRATIONS = {"dc-divider", "ac-inductor", "rc-step"}
PRECISION = b"""precision
Vref lo 0 1e9
V1 in lo PWL(0 0 1m 1m)
R1 in a 1k
C1 a lo 1u
.tran 10u 1m
.end
"""


def examples(doc, binary):
    require(doc["solver_sha256"] == binary and doc["passed"] == len(doc["examples"]) == 16
            and doc["verification_supported"] is True and doc["calibration_supported"] is True,
            "missing preview coverage or wrong solver")
    required = {(kind, name) for kind, names in preview.EXAMPLES.items() for name in names}
    require({(r["command"], r["name"]) for r in doc["examples"]} == required,
            "missing, duplicate or misclassified desktop example")
    full = {"orion-reset.cir", "comparator.cir", "acquisition.cir"}
    expected = {name: "pass" if name in full else "partial"
                for name in preview.EXAMPLES["solve"]}
    actual = {r["name"]: r["verification"]["status"] for r in doc["examples"] if r["command"] == "solve"}
    require(actual == expected, "unexpected numerical coverage")
    require(doc["out_of_spec"] == ["buck.json"] and
            sorted(doc["studies_with_failed_runs"]) == ["hot-switch.json", "matched-divider.json"],
            "unexpected engineering limits")
    cases = doc["calibration"]
    require(set(cases) == CALIBRATIONS | {"rc-csv", "validation_regression"} and all(
        r["status"] == ("validation_regression" if k == "validation_regression" else "pass")
        and r["hardware_verified"] is False and r["source_kind"] == "synthetic"
        for k, r in cases.items()), "missing or mislabeled calibration control")
    return dict(examples=16, numerical=actual, out_of_spec=doc["out_of_spec"],
                studies_with_failed_runs=doc["studies_with_failed_runs"],
                calibration={k: r["status"] for k, r in cases.items()})


def negative_control(cli):
    # A large common-mode voltage makes a millivolt signal lose precision.
    # Both numerical failures and the CLI exit-code contract must survive packaging.
    with TemporaryDirectory() as work:
        solution, digest = preview.invoke(cli, work, ["solve", "-"], PRECISION, with_digest=True)
        doc = preview.invoke(cli, work, ["verify", "-"], PRECISION)
    require(doc["format"] == "circuitcraft.verification/1" and doc["status"] == "fail"
            and doc["result_sha256"] == digest and doc["input_sha256"] == solution["input_sha256"]
            == sha256(PRECISION).hexdigest() and doc["violations"] > 0
            and any(c["id"] == "kcl" and c["violations"] > 0 for c in doc["analyses"][0]["checks"]),
            "numerical failure was lost")
    return doc


def samples(checks, count, total):
    require(len(checks) == count and sum(c["samples"] for c in checks) == total
            and all(c["passed"] is True and type(c["samples"]) is int and c["samples"] > 0
                    for c in checks), "failed or incomplete reference checks")
    return dict(checks=count, samples=total)


def analog_probes(checks):
    expected = {(name + ".cir", kind, node, None, None): limit
                for name, (node, limits) in compare_ngspice.CASES.items()
                for kind, limit in limits.items()}
    expected.update({(name + ".cir", kind, None, element, probe): limit
                     for name, (element, probe, limits) in compare_ngspice.CURRENTS.items()
                     for kind, limit in limits.items()})
    for row in checks:
        key = (row["example"], row["kind"], row.get("node"), row.get("current"), row.get("probe"))
        unit = "v" if row.get("node") else "a"
        require(key in expected and row["limit_" + unit] == expected.pop(key)
                and 0 <= row["max_abs_error_" + unit] <= row["limit_" + unit],
                "duplicate, invalid or out-of-spec analog probe")
    require(not expected, "missing analog probe")


def semiconductor_probes(name, checks):
    if name == "mos-weak":
        expected = {(kind, "VD", "A"): 1e-16 for kind in ("op", "dc")}
    else:
        current = "Q1" if name.startswith("bjt-") else "M1"
        expected = {(kind, probe, unit): limit for kind in ("op", "dc", "ac", "tran")
                    for probe, unit, limit in [(current, "A", 2e-7), ("out", "V", 5e-6)]}
    for row in checks:
        key = (row["kind"], row["signal"], row["unit"])
        require(key in expected and row["limit"] == expected.pop(key)
                and 0 <= row["max_abs_error"] <= row["limit"],
                "duplicate, invalid or out-of-spec semiconductor probe")
    require(not expected, "missing semiconductor probe")


def noise_sources(name, case):
    sources = {f"{element}.{kind}" for element in compare_noise.CASES[name][3].split()
               for kind in compare_noise.SOURCES[element[0]]}
    required = {"output_spectrum", "input_spectrum", "gain", "output_rms", "input_rms_quadrature"}
    for mode in MODES:
        row = case[mode]
        errors, parts = row["errors"], row["source_rms_errors"]
        require(required <= errors.keys() and set(parts) == sources
                and all(0 <= error <= compare_noise.REL_LIMIT
                        for error in (*errors.values(), *parts.values())),
                "missing or invalid noise checks")
    return len(sources)


def validate(name, doc, binary, reference):
    family, _, mode = name.partition("-")
    if family == "advanced":
        require(doc["matrix"] == mode and doc["status"] == "pass" and len(doc["checks"]) == 13
                and doc["checks"]["power/buck"]["status"] == "out_of_spec"
                and doc["checks"]["power/buck-ramp"]["status"] == "within_limits",
                "advanced controls did not reproduce")
        return dict(cases=13)
    if family == "signal":
        require(doc["matrix"] == "auto" and doc["binary_sha256"] == binary
                and doc["matched"] == 983 and doc["independent"] == 522
                and doc["identical_transients"] == 288
                and len(doc.get("two_tone_reference", [])) == (8 if reference else 0),
                "missing signal chain reference or changed seeded runs")
        if reference:
            tones = doc["two_tone_reference"]
            require({t["frequency_hz"] for t in tones} == {900, 1100, 200, 2000, 700, 1300, 2900, 3100}
                    and all(t["error_v"] == abs(t["peak_v"] - t["reference_v"]) < 1e-7 for t in tones),
                    "missing or invalid two-tone products")
        return dict(transients=288, reference_tones=len(doc.get("two_tone_reference", [])))
    require(reference, "missing reference engine")
    if family == "calibration":
        require(doc["status"] == "pass" and doc["binary_sha256"] == binary
                and doc["ngspice_sha256"] == reference and doc["hardware_verified"] is False
                and set(doc["cases"]) == CALIBRATIONS, "calibration provenance mismatch")
        errors = [c[m]["relative_error"] for c in doc["cases"].values() for m in MODES]
        require(all(0 <= e <= 1e-5 for e in errors), "calibration mismatch")
        return dict(estimates=len(errors), max_relative_error=max(errors))
    if family == "analog":
        names = {n + ".cir" for n in compare_ngspice.CASES}
        require(set(doc["matrices"]) == set(doc["inputs_sha256"]) == names
                and all(v["backend"] == mode for v in doc["matrices"].values())
                and {c["example"] for c in doc["checks"]} == names, "analog coverage mismatch")
        analog_probes(doc["checks"])
        return samples(doc["checks"], 49, 11538)
    cases = doc["cases"]
    require(doc["passed"] is True, "reference comparison failed")
    if family == "semiconductor":
        require(doc["native_sha256"] == binary and doc["matrix"] == mode
                and {n: r["input_sha256"] for n, r in cases.items()} == check_semiconductor.FIXTURES,
                "semiconductor coverage mismatch")
        for name, case in cases.items():
            semiconductor_probes(name, case["checks"])
        return samples([c for r in cases.values() for c in r["checks"]], 42, 12722)
    require(family == "noise" and set(cases) == set(compare_noise.CASES)
            and all(type(r["points"]) is int and r["points"] > 0 for r in cases.values())
            and doc["points_per_backend"] == 748 == sum(r["points"] for r in cases.values())
            and doc["sources_per_backend"] == 26 == sum(noise_sources(n, r) for n, r in cases.items())
            and all(r[m]["passed"] is True for r in cases.values() for m in MODES),
            "noise comparison incomplete")
    return dict(cases=len(cases), points_per_backend=748, sources_per_backend=26)


def suites(cli, ngspice):
    for mode in MODES:
        yield "advanced-" + mode, "verify_advanced", ["--bin", cli, "--matrix", mode]
    ref = ["--ngspice", ngspice] if ngspice else []
    yield "signal", "verify_signal_chain", ["--bin", cli, *ref]
    if ngspice:
        yield "calibration", "check_calibration", ["--bin", cli, *ref]
        yield "noise", "compare_noise", ["--circuitcraft", cli, *ref]
        for mode in MODES:
            yield "analog-" + mode, "compare_ngspice", ["--circuitcraft", cli, "--matrix", mode, *ref]
            yield "semiconductor-" + mode, "check_semiconductor", ["--bin", cli, "--matrix", mode, *ref]


def save(out, name, obj):
    path = out / (name + ".json")
    with path.open("x", encoding="utf-8") as stream:
        json.dump(obj, stream, indent=2, allow_nan=False)
        stream.write("\n")
    return manager.digest(path)


def qualify(root, out, ngspice=None):
    root, out = root.resolve(strict=True), out.resolve()
    require(root != out and root not in out.parents, "output must be outside the package")
    out.mkdir(parents=True, exist_ok=False)
    summary = dict(format="circuitcraft.qualification/1", status="fail", hardware_verified=False,
                   external_reference="pending" if ngspice else "not_run", reports={}, checks={})
    stage = "package"
    try:
        version, pin = manager.inspect_package(root)
        verified = manager.verify(root, version, pin)
        cli = Path(verified["cli"])
        binary = manager.digest(cli)
        summary.update(version=version, platform=manager.host(), manifest_sha256=pin,
                       solver_sha256=binary, reset_v=verified["reset_v"])
        if ngspice:
            ngspice = ngspice.resolve(strict=True)
        reference = manager.digest(ngspice) if ngspice else None
        summary["ngspice_sha256"] = reference
        stage = "examples"
        doc = preview.check(root)
        summary["reports"][stage] = save(out, stage, doc)
        summary["checks"][stage] = examples(doc, binary)
        stage = "numerical-failure"
        doc = negative_control(cli)
        summary["reports"][stage] = save(out, stage, doc)
        summary["checks"][stage] = dict(expected="fail", violations=doc["violations"])
        for stage, script, args in suites(cli, ngspice):
            command = [sys.executable, "-B", TOOLS / (script + ".py"), *args]
            p = subprocess.run(command, cwd=ROOT, capture_output=True, timeout=600)
            if p.returncode or p.stderr:
                (out / (stage + ".log")).write_bytes(p.stderr + p.stdout)
                raise ValueError(f"{script} exited {p.returncode} or emitted diagnostics")
            doc = record(p.stdout)
            summary["reports"][stage] = save(out, stage, doc)
            summary["checks"][stage] = validate(stage, doc, binary, reference)
        stage = "integrity"
        manager.inspect_package(root, version, pin)
        require(manager.digest(cli) == binary and (not ngspice or manager.digest(ngspice) == reference),
                "solver or reference changed during qualification")
        if reference:
            summary["external_reference"] = "pass"
        summary["status"] = "pass"
    except Exception as exc:
        summary.update(failed_stage=stage, error=str(exc))
        if ngspice:
            summary["external_reference"] = "incomplete"
        raise
    finally:
        save(out, "summary", summary)
    return summary


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True, help="extracted native preview")
    parser.add_argument("--out", type=Path, required=True, help="new directory outside the package")
    parser.add_argument("--ngspice", type=Path, help="also require independent ngspice comparisons")
    args = parser.parse_args()
    try:
        result = qualify(args.root, args.out, args.ngspice)
    except Exception as exc:
        parser.exit(1, f"Qualification failed: {exc}\n")
    print(json.dumps(result, indent=2))
