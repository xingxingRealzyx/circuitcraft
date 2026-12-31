#!/usr/bin/env python3
"""Joint, bounded TPS63000 component search with two-engine revalidation."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
from pathlib import Path
import subprocess
import tempfile

from check_library_passives import require
from check_power_corners import ERROR_LIMITS, summary, trial_key
from check_power_devices import reference
from check_power_tree import APPS_SHA, PIN
from power_cases import bind, CASES
from power_optimizer import BASELINE, PREVIOUS, candidates, estimates, inspect_options, neighbors, seeds
from power_response import performance, loop
from power_run import arguments, bindings, binaries, save, solve
from power_sweep import NOMINAL, LOOP_STRESSES, corners, external
from power_waveforms import compare

STRESS = LOOP_STRESSES[0]
POINTS = (NOMINAL, *corners())
INJECTIONS = ((NOMINAL, 20, 1), (NOMINAL, 10, .5), (STRESS, 20, 1),
              (STRESS, 10, .5), (LOOP_STRESSES[1], 20, 1))
ERRORS = (RuntimeError, ValueError, subprocess.TimeoutExpired)
CRITERIA = {"startup", "peak", "regulation", "excursion", "ripple", "recovery"}


def describe(d):
    return dict(key=d.key, parts=d.parts(), values=asdict(d), estimates=estimates(d))


def run_trial(args, ports, model, d, c, step):
    """Keep input, reference and trace hashes, discard the large temporary waveforms."""
    req = d.request(ports, model, c, step)
    deck = external(req, model, 10)
    probes = dict(voltages=req["voltages"], currents=req["currents"], stop_us=1000)
    row = {}
    with tempfile.TemporaryDirectory(dir=args.out) as tmp:
        root = Path(tmp)
        try:
            other, row["reference_record"] = reference(args.ngspice, probes, model, deck, 10, root/"ref.raw")
            row["reference"] = performance(other, c[1])
        except ERRORS as exc:
            row["reference_error"] = str(exc)[:300]
        try:
            cols, row["record"] = solve(args.bin, req, root/"native.json", 1000, max(12.5, step), c[2])
            row["native"] = performance(cols, c[1])
            if "reference" in row:
                row["difference"] = compare(cols, other)
        except ERRORS as exc:
            row["native_error"] = str(exc)[:300]
    return row


def run_injection(args, ports, model, d, c, step, mv):
    row = {}
    with tempfile.TemporaryDirectory(dir=args.out) as tmp:
        def inject(polarity, name):
            req = d.request(ports, model, c, step, mv*polarity)
            data, row[name] = solve(args.bin, req, Path(tmp)/(name+".json"), 2000, 25, c[2])
            return data
        try:
            row.update(loop(inject(1, "positive"), inject(-1, "negative"), mv))
        except ERRORS as exc:
            row.update(error=str(exc)[:300], screening_pass=False)
    return row


def violations(row):
    flags = set()
    for engine in ("native", "reference"):
        metrics = row.get(engine, {})
        if set(metrics.get("criteria", {})) != CRITERIA or engine+"_error" in row:
            flags.add("incomplete")
        elif metrics.get("status") != "PASS":
            flags.add(engine)
        flags.update(k for k, passed in metrics.get("criteria", {}).items() if passed is not True)
    error = row.get("difference", {}).get("out", {})
    if not ERROR_LIMITS.keys() <= error.keys():
        flags.add("incomplete")
    elif any(not 0 <= error[k] <= limit for k, limit in ERROR_LIMITS.items()):
        flags.add("agreement")
    return sorted(flags)


def budget(row):
    """Largest fraction of a pointwise comparison limit. Missing evidence ranks last."""
    if "incomplete" in row["faults"]:
        return float("inf")
    return max(row["difference"]["out"][k]/limit for k, limit in ERROR_LIMITS.items())


def rank(rows):
    physical = sum(any(f != "agreement" for f in row["faults"]) for row in rows)
    return (physical, sum(not row["passed"] for row in rows),
            max(max(row.get(engine, {}).get("score", float("inf")) for engine in ("native", "reference"))
                for row in rows), max(map(budget, rows)))


def optimize(rounds, pool, evaluate, inject):
    """Screen on observed weak points. Only full, feasible designs can be selected."""
    opts = list(candidates())
    report = dict(options=len(opts), designs={}, records={}, rounds=[], selected=None,
                  template_changed=False, status="HOLD")
    records = report["records"]

    def run(spec):
        d, c, step = spec
        key = d.key+"-"+trial_key(d.pf, c, step, 0)
        if key in records:
            return records[key]
        row = dict(evaluate(d, c, step), design=d.key, corner=c, step_ns=step)
        row["faults"] = violations(row)
        row["passed"] = not row["faults"]
        records[key] = row
        return row

    def register(d):
        report["designs"][d.key] = describe(d)

    def loops(spec):
        d, c, step, mv = spec
        return dict(inject(d, c, step, mv), corner=c, step_ns=step, drive_mv=mv)

    def verify(d):
        trials = list(pool.map(run, [(d, c, 20) for c in POINTS]))
        # Keep both grids. Check agreement on the refined nominal as in the
        # previous study and never hide a failed coarse nominal.
        fine = run((d, NOMINAL, 10))
        if "native" in trials[0] and "native" in fine:
            delta = {k: abs(trials[0]["native"][k]-fine["native"][k]) for k in ("peak_v", "ripple_v")}
            fine["refinement_v"] = delta
            if any(v >= .0033 for v in delta.values()):
                fine["faults"].append("refinement")
                fine["passed"] = False
        injections = list(pool.map(loops, [(d, *p) for p in INJECTIONS]))
        counts = summary(trials, injections)
        counts.update(refinement_pass=fine["passed"], nominal_pass=trials[0]["passed"])
        counts["both_margins_pass"] = all(i.get("both_margins_pass", False) for i in injections)
        counts["transient_pass"] = counts["transient_pass"] and fine["passed"]
        failed = [r for r in (*trials, fine) if not r["passed"]]
        faults = {k for row in failed for k in row["faults"]}
        if not counts["loop_pass"]:
            faults.add("loop")
        # Pick the weakest non-nominal point for the next iteration. Functional
        # failures take precedence over pointwise differences alone.
        stress = max((r for r in failed if r["corner"] != NOMINAL),
                     key=lambda r: (any(f != "agreement" for f in r["faults"]), budget(r)), default=None)
        return dict(design=d.key, summary=counts, loops=injections, faults=sorted(faults),
                    retry_corner=stress["corner"] if stress else NOMINAL)

    register(BASELINE)
    if run((BASELINE, NOMINAL, 20))["passed"]:
        report["baseline"] = verify(BASELINE)
        if not report["baseline"]["faults"]:
            report["status"] = "BASELINE_PASS"
            return report
    register(PREVIOUS)
    run((PREVIOUS, STRESS, 20))
    batch, probes, seen = seeds(opts), [STRESS], set()
    for _ in range(rounds):
        if not batch:
            break
        for d in batch:
            register(d)
        seen.update(batch)
        rows = list(pool.map(run, [(d, c, 20) for d in batch for c in probes]))
        results = {d: [r for r in rows if r["design"] == d.key] for d in batch}
        order = sorted(batch, key=lambda d: (rank(results[d]), d.key))
        entry = dict(probes=probes, order=[d.key for d in order], design=order[0].key)
        report["rounds"].append(entry)
        best = order[0]
        # Infeasible points still guide further search, never promotion.
        if all(r["passed"] for r in results[best]):
            verified = verify(best)
            entry.update(verified)
            if not verified["faults"]:
                report.update(status="SCREEN_PASS", selected=best.key)
                break
            probes = list(dict.fromkeys([STRESS, verified["retry_corner"]]))
        else:
            entry["faults"] = sorted({k for r in results[best] for k in r["faults"]})
        batch = neighbors(best, opts, seen, entry["faults"])
    return report


def study(args):
    apps, inspect = bindings(args.library, args.sdk)
    app, = [a for a in apps if a["part_id"] == "C24966"]
    identity, ports, model = bind(args.library, args.sdk, PIN, app, CASES["filtered"], args.vendor_dir)
    parts = inspect_options(inspect)
    hashes = binaries(args)

    def trial(d, c, step):
        row = run_trial(args, ports, model, d, c, step)
        print(d.key, c, step, violations(row) or "PASS", flush=True)
        return row

    def injection(d, c, step, mv):
        return run_injection(args, ports, model, d, c, step, mv)

    with ThreadPoolExecutor(max_workers=args.jobs) as pool:
        report = optimize(args.rounds, pool, trial, injection)
    require(hashes == binaries(args), "binaries changed during optimization")
    report.update(format="circuitcraft.power-optimizer/1", pin=PIN, applications_sha256=APPS_SHA,
                  identity=identity, binaries=hashes, parts=parts, output_error_limits_v=ERROR_LIMITS,
                  limitations=["Grouped tolerance stresses and ideal passives. Check DC bias, DCR and saturation.",
                               "Candidate model and band-limited injection. Hardware margins are unverified."])
    save(args.out/"report.json", report)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--jobs", type=int, default=2, choices=range(1, 5))
    parser.add_argument("--rounds", type=int, default=2, choices=range(1, 9))
    parser.add_argument("--ngspice", type=Path, required=True)
    result = study(arguments(parser))
    print(result["status"], result["selected"], [r.get("summary", r.get("faults")) for r in result["rounds"]])
    return int(result["status"] == "HOLD")


if __name__ == "__main__":
    raise SystemExit(main())
