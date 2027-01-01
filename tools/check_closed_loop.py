"""Native switching bench with an explicit generic controller, no TI model.

The default uses the public example. --library and --sdk also verify its
passive network, probe mapping and stimulus against a reviewed local BOM.
"""
import argparse
import hashlib
import json
import math
from pathlib import Path
import subprocess
import tempfile

import check_tps62162_startup as ref
from check_preview import record, verification_summary

EXAMPLE = Path(__file__).resolve().parents[1] / "examples/power/closed-loop.cir"


def verify_network(deck, original):
    """Account for the extra zero-volt inductor current sense branch."""
    fixed = deck.decode("ascii").splitlines()
    actual = original.decode("ascii").splitlines()
    required = ["V1 in 0 PWL(0 0 100u 5)", "Rload out 0 11",
                "Irelease 0 out PWL(0 0 500u 0 502u 150m 620u 150m 622u 0)"]
    for name, (a, b, _, literal) in ref.PASSIVES.items():
        required.append(f"{name} {a} {b} {literal}")
    for line in required:
        ref.check(actual.count(line) == 1, "wrong reference network")
        if line == "L1 sw out 2.2u":
            ref.check(fixed.count("Vsense tap out 0") == 1, "missing current sense")
            line = "L1 sw tap 2.2u"
        ref.check(fixed.count(line) == 1, "bench passive or stimulus mismatch")


def analyze(run, deck):
    ref.check(run["input_sha256"] == hashlib.sha256(deck).hexdigest(), "wrong bench digest")
    result, = run["analyses"]
    time = result["time_s"]
    v = result["voltages_v"]
    current = result["currents_a"]["L1"]
    signals = [time, v["in"], v["out"], v["sw"], v["pg"], current]
    ref.check(result["kind"] == "tran" and all(len(a) == len(time) for a in signals),
              "incomplete transient")
    data = ref.analyze(zip(*signals), max_step=20.001e-9, pg_modeled=False)
    data.update(format="circuitcraft.control-bench/1", input_sha256=run["input_sha256"],
                matrix=run["matrix"], version=run["version"], controller="generic_pi_pwm",
                vendor_model=False, pg_modeled=False)
    return data


def audit_solution(solution, digest, check, exit_code):
    """Preserve genuine failures and partial evidence separately from design limits."""
    ref.check(check["format"] == "circuitcraft.verification/1" and
              check["result_sha256"] == digest and
              all(check[k] == solution[k] for k in ("version", "matrix", "input_sha256")),
              "wrong solution for the closed-loop audit")
    analysis, = check["analyses"]
    n = len(solution["analyses"][0]["time_s"])
    ref.check(analysis["kind"] == "tran" and analysis["samples"] == n and
              check["status"] == analysis["status"] and analysis["index"] == 0,
              "wrong audit grid")
    rows = {c["id"]: c for c in analysis["checks"]}
    required = {"kcl", "constitutive_current", "constitutive_voltage", "backend_voltage",
                "backend_current", "refinement_voltage", "refinement_current",
                "refined_charge", "refined_flux"}
    complete = not analysis["diagnostics"] and required <= rows.keys()
    ref.check(len(rows) == len(analysis["checks"]) and
              all(type(c[k]) is int and c[k] >= 0 for c in rows.values()
                  for k in ("checked", "skipped", "violations")) and
              all(c["violations"] <= c["checked"] for c in rows.values()) and
              all(check[k] == sum(c[k] for c in rows.values())
                  for k in ("checked", "skipped", "violations")), "invalid closed-loop counts")
    status = ("fail" if check["violations"] else "not_checked" if not check["checked"] else
              "partial" if check["skipped"] else "pass")
    ref.check(exit_code == (2 if status == "fail" else 0) and status == check["status"],
              "inconsistent audit outcome")
    if complete and status != "fail":
        # This fixed bench contains C1, C2, Cint and L1. Aggregate law
        # counts alone can conceal entire intervals under a different label.
        for kind, count in (("refined_charge", 3), ("refined_flux", 1)):
            row = rows[kind]
            ref.check(row["checked"] + row["skipped"] == count * (n - 1),
                      "wrong interval count for " + kind)
        verification_summary(check, solution, digest)
    ref.check(complete or status != "pass", "incomplete audit labeled as passed")
    return ("FAIL" if status == "fail" else "PASS" if status == "pass" else "HOLD")


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--bin", type=Path, required=True)
    ap.add_argument("--library", type=Path)
    ap.add_argument("--sdk", type=Path)
    ap.add_argument("--verify", action="store_true",
                    help="require complete numerical evidence in addition to operating limits")
    args = ap.parse_args()
    if bool(args.library) != bool(args.sdk):
        ap.error("--library and --sdk must be supplied together")
    deck = EXAMPLE.read_bytes()
    binding = None
    if args.library:
        root = args.library.resolve(strict=True)
        sdk = args.sdk.resolve(strict=True)
        manifest, template = ref.application(root)
        with tempfile.TemporaryDirectory() as tmp:
            original = ref.make_deck(root, sdk, Path(tmp).resolve())
        verify_network(deck, original)
        binding = dict(scope="nominal_passives_and_excitation_only",
                       library_sha256=manifest["sha256"], application=template["id"],
                       revision=template["revision"])
    proc = subprocess.run([args.bin.resolve(strict=True), "solve", "-"],
                          input=deck, capture_output=True, timeout=900)
    ref.check(proc.returncode == 0, proc.stderr[:1024])
    solution = record(proc.stdout)
    result = analyze(solution, deck)
    if args.verify:
        digest = hashlib.sha256(proc.stdout.rstrip(b"\r\n")).hexdigest()
        verification = subprocess.run([args.bin.resolve(strict=True), "verify", "-"],
                                      input=deck, capture_output=True, timeout=1500)
        ref.check(verification.returncode in (0, 2) and not verification.stderr,
                  "closed-loop verification failed to run")
        report = record(verification.stdout)
        decision = audit_solution(solution, digest, report, verification.returncode)
        result.update(operating_status=result["status"], numerical_status=decision,
                      result_sha256=digest, verification=report)
        if result["status"] == "PASS":
            result["status"] = decision
    result["library_binding"] = binding
    if binding:
        ref.check(ref.application(root) == (manifest, template), "application changed")
    print(json.dumps(result, allow_nan=False, indent=2))
    if result["status"] != "PASS":
        raise SystemExit(1)


if __name__ == "__main__":
    main()
