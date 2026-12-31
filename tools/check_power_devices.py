#!/usr/bin/env python3
"""Exercise five power devices with candidate and independent engineering models."""
import argparse
import math
import concurrent.futures
from pathlib import Path
from hashlib import sha256
import shutil
import subprocess
import tempfile

from check_library_passives import require
from check_power_tree import PIN, APPS_SHA
from power_devices import CASES, bind, decks, measure
from power_metrics import LIMITS
import check_tps62162_startup as ref
from power_run import arguments, bindings, binaries, save, solve
from power_waveforms import compare, read_raw


def reference(binary, c, model, deck, step, path):
    with tempfile.TemporaryDirectory() as name:
        root = Path(name).resolve()
        if model:
            (root/"vendor.lib").write_bytes(model)
        raw = ref.run_solver(binary, root, deck)
        cols = read_raw(raw, c["voltages"], c["currents"], step, c["stop_us"])
        shutil.move(str(raw), str(path))
    return cols, dict(samples=len(cols["time"]), raw_sha256=ref.digest(path),
                      deck_sha256=sha256(deck).hexdigest(), max_step_ns=step)


def verdict(key, runs, deltas):
    if set(runs) != {"native", "reference", "fine"} or set(deltas) != {"reference", "fine"}:
        return "INCOMPLETE"
    for run in runs.values():
        metrics = run.get("metrics", {})
        criteria = metrics.get("criteria")
        if ("error" in run or metrics.get("status") not in ("PASS", "FAIL")
                or not isinstance(criteria, dict) or not criteria
                or not all(isinstance(flag, bool) for flag in criteria.values())):
            return "INCOMPLETE"
    for error in deltas.values():
        for k in ("rms", "max_abs"):
            value = error.get("out", {}).get(k)
            if type(value) not in (int, float) or not 0 <= value < math.inf:
                return "INCOMPLETE"
    passed = all(v["metrics"]["status"] == "PASS"
                 and all(v["metrics"]["criteria"].values()) for v in runs.values())
    limit = {"transition": .03, "buck": .03, "buck_proxy": .01}.get(key, .005)
    if not passed or not all(d["out"]["rms"] <= limit for d in deltas.values()):
        return "FAIL"
    if CASES[key]["basis"] != "vendor":
        return "ENGINEERING_PASS"
    rail = 3.3 if key in ("transition", "buck") else 5.
    if any(d["out"]["rms"] > LIMITS["grid_rms_fraction"] * rail
           or d["out"]["max_abs"] > LIMITS["grid_peak_fraction"] * rail for d in deltas.values()):
        return "FUNCTION_ONLY"
    return "VENDOR_PASS"


def experiment(args, key, identity, model):
    folder = args.out/key
    folder.mkdir(mode=0o700)
    c = CASES[key]
    steps = c.get("reference_ns", [c["step_ns"], c["step_ns"]/2])
    runs, deltas = {}, {}
    native = None
    for engine, step in zip(("native", "reference", "fine"), (c["step_ns"], *steps)):
        request, deck = decks(key, model, step)
        try:
            if engine == "native":
                columns, record = solve(args.bin, request, folder/"native.json", c["stop_us"], step)
                native = columns
            else:
                columns, record = reference(args.ngspice, c, model, deck, step, folder/(engine+".raw"))
                if native:
                    deltas[engine] = compare(native, columns)
            runs[engine] = dict(record, metrics=measure(key, columns))
            del columns
        except (ValueError, RuntimeError, subprocess.TimeoutExpired) as exc:
            runs[engine] = dict(error=str(exc)[:400])
        print(key, engine, runs[engine].get("error", "complete"), flush=True)
    result = dict(identity, runs=runs, deltas=deltas, outcome=verdict(key, runs, deltas))
    save(folder/"report.json", result)
    return result


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--ngspice", type=Path, required=True)
    ap.add_argument("--case", action="append", choices=CASES)
    ap.add_argument("--jobs", type=int, choices=range(1, 5), default=2)
    args = arguments(ap)
    apps, inspect = bindings(args.library, args.sdk)
    keys = args.case or list(CASES)
    require(len(set(keys)) == len(keys), "duplicate case")
    bound = {}
    results = {}
    for key in keys:
        try:
            bound[key] = bind(key, args.library, args.vendor_dir, apps, inspect)
        except FileNotFoundError as exc:
            results[key] = dict(outcome="MISSING", error=str(exc))
    with concurrent.futures.ThreadPoolExecutor(max_workers=args.jobs) as pool:
        tasks = {key: pool.submit(experiment, args, key, *values) for key, values in bound.items()}
        results.update((key, task.result()) for key, task in tasks.items())
    verified = [c["application"] for c in results.values() if c["outcome"] == "VENDOR_PASS"]
    save(args.out/"report.json", dict(format="circuitcraft.power-devices/1", pin=PIN, applications_sha256=APPS_SHA,
                                      binaries=binaries(args), cases=results, vendor_pass=verified))
    print({k: v["outcome"] for k, v in results.items()})
    return int(any(not c["outcome"].endswith("_PASS") for c in results.values()))


if __name__ == "__main__":
    raise SystemExit(main())
