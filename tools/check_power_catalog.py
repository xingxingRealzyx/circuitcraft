#!/usr/bin/env python3
"""Solve every R30 power fixture, keeping engineering and historical evidence separate."""
import argparse
from bisect import bisect_left, bisect_right
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import csv
import hashlib
import io
import json
import math
from pathlib import Path
import subprocess
import tempfile

from check_library_passives import read, require
from check_power_templates import category
from check_power_tree import APPS_SHA
from check_tps62162_startup import digest, run_solver
import power_catalog as model
from power_run import binaries, bindings, save, solve
from power_waveforms import compare, read_raw

ARCHIVE_SHA = "73ffc50327a7e54f9d584b268f7c68f1d43156c024e111eab31afe05390a7f15"
POLICIES = {
    26: ("112a57a02790a02c245d8197b52c64f27bde51e5524f184bf6318d63942e535b", 1),
    27: ("68a2890d7a4e6717dca32956d8c5afa0b94876d3f44187a5bcab616e9f82c53c", 18),
}
LIMITS = dict(window_fraction=.04, peak_fraction=.1, comparison_rms_fraction=.005,
              comparison_peak_fraction=.02, current_peak_fraction=.03, min_source_power_fraction=.90)
WINDOWS = dict(nominal=(1800, 1900), half=(2300, 2400), recovered=(2900, 3000),
               line=(3450, 3550), final=(3950, 4050))


def archive(path, cases):
    """P1-D is an optional immutable inventory. No waveform or metric reuse."""
    if path is None:
        return {c["part_id"]: "NOT_PROVIDED" for c in cases}
    require(path.is_file() and path.stat().st_size < 100000, "invalid P1-D inventory")
    data = path.read_bytes()
    require(hashlib.sha256(data).hexdigest() == ARCHIVE_SHA, "P1-D inventory hash mismatch")
    records = list(csv.DictReader(io.StringIO(data.decode("utf-8-sig"))))
    rows = {r["主器件"]: r for r in records}
    require(len(rows) == len(records) == len(cases) and set(rows) == {c["part_id"] for c in cases},
            "P1-D inventory coverage mismatch")
    result = {}
    for case in cases:
        pid = case["part_id"]
        row = rows[pid]
        require(row["应用模板"] == case["application"] and row["料号"] == case["mpn"],
                "P1-D inventory identity mismatch")
        prior = row["本轮原件"] or row["归档批次"]
        require((prior in ("PASS", "VENDOR_PASS")) == (row["完整原件对照通过"] == "1"),
                "P1-D inventory status mismatch")
        result[pid] = prior
    return result


def inventory(library, sdk, jobs):
    apps, inspect, pin = bindings(library, sdk)
    policy, policy_hash = read(library, "models/spice-files.json")
    expected_hash, count = POLICIES[pin["models_revision"]]
    require(policy_hash == expected_hash, "distribution policy changed")
    with ThreadPoolExecutor(max_workers=jobs) as pool:
        mains = list(pool.map(inspect, [a["part_id"] for a in apps]))
        selected = [app for app, raw in zip(apps, mains) if category(raw["part"]) is not None]
        cases = list(pool.map(lambda app: model.bind(app, inspect), selected))
    require(len(cases) == len({c["part_id"] for c in cases}) == 116, "R30 coverage mismatch")
    require(Counter(c["kind"] for c in cases) == dict(buck=52, boost=10, buck_boost=8, ldo=20,
            load=6, usb=13, mux=2, fuse=2, pd=2, gauge=1), "unexpected R30 power categories")
    linked = {c["part_id"] for c in cases if c["parts"]["U1"]["reviewed_spice_binding"]}
    require(linked == set(policy["external"]) and len(linked) == count, "controller inventory mismatch")
    return cases, pin, policy_hash


def window(data, key, start, end):
    t = data["time"]
    lo = bisect_left(t, start*1e-6)
    hi = bisect_right(t, end*1e-6)
    require(hi > lo + 1 and t[lo] - start*1e-6 <= 1.01e-6 and end*1e-6 - t[hi-1] <= 1.01e-6,
            "incomplete measurement window")
    values = data[key][lo:hi]
    area = math.fsum((t[i+1]-t[i])*(data[key][i+1]+data[key][i]) for i in range(lo, hi-1))/2
    return dict(min=min(values), max=max(values), mean=area/(t[hi-1]-t[lo]))


def inside(stats, target, tolerance):
    return (target-tolerance <= stats["min"] <= stats["max"] <= target+tolerance
            and abs(stats["mean"]-target) <= tolerance)


def interface_metrics(case, data):
    """Test external stimulus and passive response, never protocol state."""
    if case["kind"] == "gauge":
        ranges = [("charged", 500, 700, {"vbat": 4.2, "scl": 3.3, "sda": 3.3, "alrt_n": 3.3}),
                  ("sink", 1000, 1200, {"scl": 0., "sda": 0., "alrt_n": 0., "Vio": -.00161}),
                  ("released", 2000, 2200, {"vbat": 3.4, "scl": 3.3, "sda": 3.3, "alrt_n": 3.3})]
    else:
        ranges = []
        for name, lo, hi, bus in [("initial", 1300, 1400, 5), ("high", 2700, 2800, 9),
                                  ("restored", 3800, 4000, 5)]:
            targets = dict(vbus=bus, vdd=3.3, cc1=5*5100/61100, cc2=0.)
            if case["part_id"] == "C970725":
                targets.update(sense=bus*1000/1001, pg_n=3.3)
            else:
                targets.update(cfg=.68)
            ranges.append((name, lo, hi, targets))
    checks, stats = {}, {}
    for name, start, end, targets in ranges:
        stats[name] = {}
        for pin, target in targets.items():
            m = window(data, pin, start, end)
            stats[name][pin] = m
            tol = {"Vio": .0001, "vdd": .1}.get(pin, .05)
            checks[f"{name}_{pin}"] = inside(m, target, tol)
    return dict(windows=stats, checks=checks)


def power_metrics(case, data):
    p, kind = case["parameters"], case["kind"]
    target = p["vout"]
    out = data["vout"]
    startup = next((t*1e6 for t, v in zip(data["time"], out) if v >= .9*target), None)
    shift = case["stop_us"] - model.STOP_US
    checks = dict(startup=abs(out[0]) < .01*target and startup is not None and startup < 1800+shift,
                  peak=min(out) > -.02*target and max(out) < (1+LIMITS["peak_fraction"])*target)
    stats = {}
    if kind not in model.REGULATORS:
        stress = {key: window(data, key, 1450, 1490) for key in ("vout", "Vdrive", "stress", "maxa")}
        checks.update(limiter=inside(stress["Vdrive"], -p["limit_a"], .03*p["limit_a"]),
                      overload=stress["stress"]["min"] > 0 and stress["vout"]["max"] < .97*target)
        stats["stress"] = stress
    for name, (left, right) in WINDOWS.items():
        lo, hi = left+shift, right+shift
        rail = p["line_test_v"] if name == "line" else p["vin"]
        expected = target
        if kind not in model.REGULATORS:
            expected = p["backup_v"] if kind == "mux" and name == "line" else rail
        g = p["iout"]/target * (.5 if name == "half" else 1)
        keys = ["vin", "vout", "Vdrive", "conductance"]
        keys.extend(k for k in ("fb", "L1", "in2", "Vbackup") if k in data)
        m = {key: window(data, key, lo, hi) for key in keys}
        checks[name+"_output"] = inside(m["vout"], expected, LIMITS["window_fraction"]*expected)
        checks[name+"_stimulus"] = inside(m["vin"], rail, 1e-5) and inside(m["conductance"], g, g*1e-5)
        source_w = -rail*m["Vdrive"]["mean"]
        if kind == "mux":
            source_w -= p["backup_v"]*m["Vbackup"]["mean"]
            active, other = ("Vbackup", "Vdrive") if name == "line" else ("Vdrive", "Vbackup")
            checks[name+"_selection"] = m[active]["max"] < 0 and abs(m[other]["mean"]) < 1e-5
        load_w = g * m["vout"]["mean"]**2
        checks[name+"_source"] = LIMITS["min_source_power_fraction"]*load_w <= source_w <= 5*load_w
        if "fb" in m:
            checks[name+"_fb"] = inside(m["fb"], p["reference_v"], .04*p["reference_v"])
        if "L1" in m:
            checks[name+"_inductor"] = m["L1"]["min"] > 0
        stats[name] = dict(**m, estimated_input_w=source_w, estimated_load_w=load_w)
    return dict(t90_us=startup, peak_v=max(out), windows=stats, checks=checks)


def measure(case, data):
    metrics = (interface_metrics if case["scope"] == "interface" else power_metrics)(case, data)
    require(metrics["checks"] and all(type(f) is bool for f in metrics["checks"].values()),
            "missing or invalid measurement")
    metrics["passed"] = all(metrics["checks"].values())
    return metrics


def verdict(case, runs, deltas):
    if set(runs) != {"native", "fine", "reference"} or set(deltas) != {"fine", "reference"}:
        return "INCOMPLETE"
    if case["scope"] == "interface":
        probes = {"pd": ["vdd", "cc1", "cc2"], "gauge": ["scl", "sda", "alrt_n"]}[case["kind"]]
        target = 3.3
    else:
        probes = ["vout"]
        target = case["parameters"]["vout"]
    if any(not run["metrics"]["checks"] or not all(v is True for v in run["metrics"]["checks"].values())
           or run["metrics"]["passed"] is not True for run in runs.values()):
        return "FUNCTION_FAIL"
    currents = runs["native"]["check"]["currents"] if case["scope"] == "engineering" else []
    for delta in deltas.values():
        if not set(probes + currents) <= set(delta):
            return "INCOMPLETE"
        for probe in probes:
            if not (0 <= delta[probe]["rms"] <= LIMITS["comparison_rms_fraction"]*target
                    and 0 <= delta[probe]["max_abs"] <= LIMITS["comparison_peak_fraction"]*target):
                return "GRID_FAIL"
        if case["scope"] == "engineering":
            p = case["parameters"]
            # Current error is scaled to a test-fixture rating, independent
            # of the measured trace. Never normalize to the observed spike.
            current = p.get("limit_a", p["iout"]*max(1, p["vout"]/p["vin"]))
            for probe in currents:
                if not (0 <= delta[probe]["rms"] <= LIMITS["comparison_rms_fraction"]*current
                        and 0 <= delta[probe]["max_abs"] <= LIMITS["current_peak_fraction"]*current):
                    return "GRID_FAIL"
    return "INTERFACE_PASS" if case["scope"] == "interface" else "ENGINEERING_PASS"


def exercise(case, args):
    folder = args.out / case["part_id"]
    folder.mkdir(mode=0o700)
    request, deck = model.decks(case)
    (folder/"reference.cir").write_bytes(deck)
    runs, deltas, errors = {}, {}, {}
    native = None
    with tempfile.TemporaryDirectory() as tmp:
        for engine in ("native", "fine", "reference"):
            step = model.STEP_NS if engine == "native" else model.STEP_NS//2
            try:
                if engine == "reference":
                    cap = model.step_limit_ns(case)/2
                    raw = run_solver(args.ngspice, Path(tmp).resolve(), deck)
                    data = read_raw(raw, request["voltages"], request["currents"], cap, case["stop_us"])
                    record = dict(samples=len(data["time"]), raw_sha256=digest(raw),
                                  deck_sha256=hashlib.sha256(deck).hexdigest(), max_step_ns=cap)
                else:
                    req = request if engine == "native" else model.decks(case, fine=True)[0]
                    (folder/(engine+".json")).write_bytes(json.dumps(req, separators=(",", ":")).encode())
                    data, record = solve(args.bin, req, Path(tmp)/(engine+".json"), case["stop_us"], step)
                runs[engine] = dict(**record, metrics=measure(case, data))
                if engine == "native":
                    native = data
                elif native is not None:
                    deltas[engine] = compare(native, data)
            except (ValueError, RuntimeError, subprocess.SubprocessError) as exc:
                errors[engine] = str(exc)[:512]
    status = verdict(case, runs, deltas) if not errors else "INCOMPLETE"
    result = dict(case=case, status=status, runs=runs, differences=deltas, errors=errors)
    samples = sum(r["check"]["samples"] if "check" in r else r["samples"] for r in runs.values())
    output_deltas = [d["vout"] for d in deltas.values() if "vout" in d]
    native_metrics = runs.get("native", {}).get("metrics", {})
    save(folder/"result.json", result)
    return dict(application=case["application"], part_id=case["part_id"], mpn=case["mpn"], kind=case["kind"],
                released_spice_binding=case["parts"]["U1"]["reviewed_spice_binding"],
                scope=case["scope"], status=status, runs=len(runs), samples=samples,
                t90_us=native_metrics.get("t90_us"), peak_v=native_metrics.get("peak_v"),
                max_output_rms_v=max((d["rms"] for d in output_deltas), default=None),
                max_output_error_v=max((d["max_abs"] for d in output_deltas), default=None),
                result_sha256=digest(folder/"result.json"))


def audit(args):
    hashes = binaries(args)
    cases, pin, policy_hash = inventory(args.library, args.sdk, args.jobs)
    historical = archive(args.p1_d, cases)
    source = Path(__file__).resolve().parent
    modules = ("power_catalog", "check_power_catalog", "power_run", "power_waveforms",
               "check_library_passives", "check_power_templates", "check_power_tree",
               "check_tps62162_startup", "check_tps62162_native")
    files = {m+".py": digest(source/(m+".py")) for m in modules}
    args.out.mkdir(mode=0o700, parents=True, exist_ok=False)
    with ThreadPoolExecutor(max_workers=args.jobs) as pool:
        rows = list(pool.map(lambda case: exercise(case, args), cases))
    require(hashes == binaries(args) and files == {name: digest(source/name) for name in files},
            "runner changed during experiment")
    for r in rows:
        r["p1_d_vendor_history"] = historical[r["part_id"]]
    with (args.out/"templates.csv").open("x", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    parts = [p for case in cases for p in case["parts"].values()]
    summary = dict(templates=len(rows), results=Counter(r["status"] for r in rows),
                   completed_runs=sum(r["runs"] for r in rows), samples=sum(r["samples"] for r in rows),
                   instances=len(parts), distinct_parts=len({p["part_id"] for p in parts}),
                   symbol_pins=sum(len(p["pins"]) for p in parts),
                   mapped_pads=sum(len(group) for p in parts for group in p["pin_pads"].values()),
                   released_spice_bindings=sum(r["released_spice_binding"] for r in rows),
                   p1_d_vendor_history=Counter(historical.values()),
                   p1_d_unselected_results=Counter(r["status"] for r in rows if r["p1_d_vendor_history"] == "NOT_SELECTED"),
                   vendor_models_run=0, new_vendor_passes=0)
    report = dict(format="circuitcraft.power-catalog/1", pin=pin, applications_sha256=APPS_SHA,
                  p1_d_templates_sha256=ARCHIVE_SHA if args.p1_d else None, binaries=hashes, sources=files,
                  spice_policy_sha256=policy_hash, external_models_used=False, controller_basis="engineering",
                  limits=LIMITS, windows_us=WINDOWS, summary=summary, templates=rows)
    save(args.out/"report.json", report)
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("bin", "library", "sdk", "ngspice", "out", "p1-d"):
        parser.add_argument("--"+name, type=lambda s: Path(s).resolve(), required=name != "p1-d")
    parser.add_argument("--jobs", type=int, choices=range(1, 9), default=2)
    args = parser.parse_args()
    try:
        for root in (args.library, Path(__file__).resolve().parents[1]):
            require(root != args.out and root not in args.out.parents, "use private output outside both repositories")
        summary = audit(args)
    except (ValueError, RuntimeError, OSError, subprocess.SubprocessError) as exc:
        parser.error(str(exc))
    print(json.dumps(summary, indent=2))
    return int(any(key not in ("ENGINEERING_PASS", "INTERFACE_PASS") for key in summary["results"]))


if __name__ == "__main__":
    raise SystemExit(main())
