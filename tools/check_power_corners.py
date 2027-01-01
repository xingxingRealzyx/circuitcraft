#!/usr/bin/env python3
"""Rank R30 feedforward options and recheck the two best against switched transients."""
import argparse
import concurrent.futures
import subprocess
from pathlib import Path

from check_library_passives import require
from check_power_devices import reference
from check_power_tree import APPS_SHA
from power_cases import bind, CASES
from power_metrics import LIMITS
from power_run import arguments, bindings, binaries, save, solve
from power_response import performance, choose, loop
from power_sweep import NOMINAL, LOOP_STRESSES, corners, inspect_caps, stimulus, external
from power_waveforms import compare

# Keep the pointwise 1% peak and 0.1% RMS output budgets of power_metrics.
VOUT = 3.3
ERROR_LIMITS = dict(rms=LIMITS["grid_rms_fraction"]*VOUT, max_abs=LIMITS["grid_peak_fraction"]*VOUT)


def trial_key(pf, c, step, drive):
    vin, load, temp, group = c
    return f"c{pf:g}-v{vin:g}-i{load}-t{temp}-g{group}-s{step}-d{drive:g}"


def margin_comparison(a, b):
    if not (a["screening_pass"] and b["screening_pass"]):
        return False
    x, y = a["unity"], b["unity"]
    return (abs(x["hz"]/y["hz"]-1) < .1 and abs(x["phase_margin_deg"]-y["phase_margin_deg"]) < 5)


def score_pair(native, other, error):
    return (native["status"] == other["status"] == "PASS"
            and all(0 <= error[k] <= limit for k, limit in ERROR_LIMITS.items()))


def summary(trials, loops):
    require(len(trials) == 17 and len(loops) == 5, "incomplete set of corners")
    return dict(native_pass=sum(t.get("native", {}).get("status") == "PASS" for t in trials[1:]),
                reference_pass=sum(t.get("reference", {}).get("status") == "PASS" for t in trials[1:]),
                agreement=sum(t.get("passed", False) for t in trials[1:]),
                transient_pass=all(t.get("passed", False) for t in trials),
                loop_pass=all(s.get("screening_pass", False) for s in loops)
                and margin_comparison(loops[0], loops[1]) and margin_comparison(loops[2], loops[3]))


def study(args, native_solver=solve, reference_solver=reference):
    apps, inspect, pin = bindings(args.library, args.sdk)
    app, = [a for a in apps if a["part_id"] == "C24966"]
    identity, ports, model = bind(args.library, args.sdk, pin, app, CASES["filtered"], args.vendor_dir)
    parts = inspect_caps(inspect)
    records = {}

    def run(pf, c, step=20, drive=0):
        key = trial_key(pf, c, step, drive)
        req = stimulus(ports, model, pf, *c, step, drive)
        path = args.out/(key+".json")
        cols, record = native_solver(args.bin, req, path, 2000 if drive else 1000,
                                     max(25 if drive else 12.5, step), c[2])
        records[key] = record
        return cols, req

    def nominal(pf):
        data, _ = run(pf, NOMINAL)
        return performance(data, NOMINAL[1])

    def validate_point(spec):
        pf, c = spec
        report = dict(pf=pf, vin=c[0], load_ma=c[1], temp_c=c[2], stress_group=c[3], passed=False)
        key = trial_key(pf, c, 20, 0)
        try:
            # Nominal is deliberately solved again on a tighter integration grid.
            fine = c == NOMINAL
            cols, req = run(pf, c, 10 if fine else 20)
            report["native"] = performance(cols, c[1])
            if fine:
                # The reference simulation uses the original output interval.
                req = stimulus(ports, model, pf, *c, 20, 0)
                report["refinement"] = dict(peak_difference_v=abs(screen[pf]["peak_v"]-report["native"]["peak_v"]),
                                            ripple_difference_v=abs(screen[pf]["ripple_v"]-report["native"]["ripple_v"]))
            deck = external(req, model, 10)
            probes = dict(voltages=req["voltages"], currents=req["currents"], stop_us=1000)
            other, reference_record = reference_solver(args.ngspice, probes, model, deck, 10, args.out/(key+".raw"))
            report["reference_record"] = reference_record
            report["reference"] = performance(other, c[1])
            report["difference"] = compare(cols, other)
            report["passed"] = (score_pair(report["native"], report["reference"], report["difference"]["out"])
                                and all(v < .0033 for v in report.get("refinement", {}).values()))
        except (RuntimeError, ValueError, subprocess.TimeoutExpired) as exc:
            report["error"] = str(exc)[:300]
        return report

    def injection(spec):
        pf, c, step, mv = spec
        params = dict(pf=pf, vin=c[0], load_ma=c[1], temp_c=c[2], stress_group=c[3], step_ns=step, drive_mv=mv)
        try:
            positive, _ = run(pf, c, step, mv)
            negative, _ = run(pf, c, step, -mv)
            return dict(params, **loop(positive, negative, mv))
        except (RuntimeError, ValueError, subprocess.TimeoutExpired) as exc:
            return dict(params, error=str(exc)[:300], screening_pass=False)

    with concurrent.futures.ThreadPoolExecutor(max_workers=args.jobs) as pool:
        baseline = nominal(0)
        screen = {0: baseline}
        options = list(parts)
        if baseline["status"] == "FAIL":
            screen.update(zip(options, pool.map(nominal, options)))
        chosen = choose(screen)
        ranked = sorted((pf for pf in screen if pf and screen[pf]["status"] == "PASS"),
                        key=lambda pf: (screen[pf]["score"], pf))
        original_loop = injection((0, NOMINAL, 20, 1))
        runs = []
        for pf in ranked[:2] if chosen else []:
            trials = list(pool.map(validate_point, [(pf, c) for c in (NOMINAL, *corners())]))
            points = [(NOMINAL, 20, 1), (NOMINAL, 10, .5), (LOOP_STRESSES[0], 20, 1),
                      (LOOP_STRESSES[0], 10, .5), (LOOP_STRESSES[1], 20, 1)]
            loops = list(pool.map(injection, [(pf, *point) for point in points]))
            counts = summary(trials, loops)
            runs.append(dict(candidate=parts[pf], summary=counts, trials=trials, loops=loops))
            if counts["transient_pass"] and counts["loop_pass"]:
                break
    qualified = next((r["candidate"]["pf"] for r in runs if r["summary"]["transient_pass"]
                      and r["summary"]["loop_pass"]), None)
    report = dict(format="circuitcraft.power-corners/1", pin=pin, applications_sha256=APPS_SHA,
                  identity=identity, binaries=binaries(args), parts=parts, screen=screen, first_choice_pf=chosen,
                  ranked_pf=ranked, original_loop=original_loop, candidates=runs, records=records,
                  output_error_limits_v=ERROR_LIMITS, screened_pf=qualified, template_changed=False,
                  status="BASELINE_PASS" if chosen == 0 else "SCREEN_PASS" if qualified else "HOLD",
                  limitations=["Engineering stress groups, not independent or measured part tolerances.",
                               "Temperature affects supported primitive equations only.",
                               "Input power and apparent ratio exclude unmodelled losses. No efficiency signoff.",
                               "Band-limited transient injection. No gain-margin or hardware signoff."])
    save(args.out/"report.json", report)
    return report


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--jobs", type=int, default=2, choices=range(1, 5))
    ap.add_argument("--ngspice", type=Path, required=True)
    result = study(arguments(ap))
    print(result["status"], result["ranked_pf"], [c["summary"] for c in result["candidates"]])
    return int(result["status"] == "HOLD")


if __name__ == "__main__":
    raise SystemExit(main())
