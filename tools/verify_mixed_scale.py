"""Offline mixed-feedback scaling, sampled-data oracles and optional baseline RSS comparison.

Use --out DIR to retain the generated requests, reports and measurements. Only
fixed repository and generated synthetic inputs are passed to the native CLI.
"""
import argparse
from hashlib import sha256
import json
import math
import os
from pathlib import Path
import platform
import re
import statistics
import subprocess
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]


def require(ok, message):
    if not ok:
        raise ValueError(message)


def digest(raw):
    return sha256(raw).hexdigest()


def bank(n, cycles, depth, stride, start, dynamic):
    lines = ["Bank with sampled feedback", "Vsrc bus 0 0"]
    for i in range(n):
        lines.append(f"Ra{i} bus p{i} 1k")
        lines.append(f"Cb{i} p{i} 0 1u" if dynamic else f"Rb{i} p{i} 0 1k")
    lines += [f".tran 1u {cycles}u", ".end", ""]
    return dict(netlist="\n".join(lines), period_s=1e-6, transition_s=125e-9 if dynamic else 1e-6,
                inputs=[dict(name="high", node=f"p{n-1}", low_v=.28 if dynamic else .5,
                             high_v=.325 if dynamic else 1.)],
                registers=[dict(name=f"delay{i}", input=f"delay{i-1}" if i else "high")
                           for i in range(depth)],
                gates=[dict(name="enable", op="not", inputs=["high"])],
                outputs=[dict(source="Vsrc", signal="enable", low=0., high=3.3)],
                capture=dict(voltages=["bus", "p0", f"p{n-1}"], currents=["Vsrc"],
                             digital=["enable", "high", f"delay{depth-1}"],
                             stride=stride, start_s=start*1e-6))


def ramp():
    lines = ["Slow ramp", "Vbank bus 0 PWL(0 0 2m 3.3)"]
    for i in range(260):
        lines += [f"Ra{i} bus p{i} 1k", f"Rb{i} p{i} 0 1k"]
    lines += [".tran 1u 2m", ".end"]
    return dict(netlist="\n".join(lines), period_s=1e-6,
                inputs=[dict(name="valid", node="p0", low_v=.4, high_v=1.1)])


def measure(work, exe, label, req, repeat=1):
    raw = json.dumps(req, allow_nan=False).encode()
    src = work/(label+".json")
    dst = work/(label+"-result.json")
    src.write_bytes(raw)
    check = json.loads(subprocess.check_output([exe, "check-mixed", src], timeout=30))
    require(check["input_sha256"] == digest(raw), f"{label} preflight")
    timer = []
    if Path("/usr/bin/time").is_file() and platform.system() in ("Linux", "Darwin"):
        timer = ["/usr/bin/time"]+(["-l"] if platform.system() == "Darwin" else ["-f", "%M"])
    elapsed, rss = [], []
    result_digest = None
    for _ in range(repeat):
        with dst.open("wb") as out:
            t = time.perf_counter()
            p = subprocess.run([*timer, exe, "mixed", src], stdout=out, stderr=subprocess.PIPE,
                               text=True, timeout=120, env=dict(os.environ, LC_ALL="C"))
            elapsed.append(time.perf_counter()-t)
        require(p.returncode == 0, f"{label} solve: {p.stderr[:400]}")
        if timer:
            if platform.system() == "Darwin":
                peak = int(re.search(r"(\d+)\s+maximum resident set size", p.stderr)[1])
            else:
                peak = int(p.stderr.strip().splitlines()[-1])*1024
            rss.append(peak/2**20)
        current = digest(dst.read_bytes())
        require(result_digest in (None, current), f"{label} changed between repetitions")
        result_digest = current
    data = json.loads(dst.read_bytes())
    require(data["input_sha256"] == check["input_sha256"] and data["matrix"] == check["matrix"]
            and len(data["time_s"]) == check["samples"] and len(data["tick_indices"]) == check["ticks"]
            and all(data["capture"][k] == v for k, v in check.get("capture", {}).items()), label)
    return data, dict(matrix=data["matrix"], saved_samples=check["samples"], saved_ticks=check["ticks"],
                      output_bytes=dst.stat().st_size, max_rss_mib=round(max(rss), 3) if rss else None,
                      seconds=[round(t, 5) for t in elapsed], median_s=round(statistics.median(elapsed), 5),
                      input_sha256=check["input_sha256"], output_sha256=result_digest)


def rc(y, a, b, dt):
    """Exact state transition with a linearly varying Thevenin voltage, tau = 1 ms."""
    h = dt/1e-3
    return b+(y-a)*math.exp(-h)+(b-a)*math.expm1(-h)/h


def verify_ticks(run, first, last, stride, period, expected):
    cap = run["capture"]
    numbers = list(range(first, last+1, stride))
    if numbers[-1] != last:
        numbers.append(last)
    require(cap["clock_ticks"] == last+1 and cap["window_ticks"] == last-first+1
            and cap["tick_numbers"] == numbers, "clock grid")
    for k, tick in enumerate(numbers):
        require(abs(run["time_s"][run["tick_indices"][k]]-tick*period) < 1e-14, "tick alignment")
    for name, bits in expected.items():
        sample = bits[first:]
        require(run["digital"][name] == [bits[i] for i in numbers], "saved "+name)
        counts = dict(high_ticks=sum(sample), drive_intervals=len(sample)-1,
                      high_intervals=sum(sample[:-1]),
                      transitions=sum(a != b for a, b in zip(sample, sample[1:])))
        require(cap["activity"][name] == counts, "activity "+name)


def check_bank(run, n, cycles, depth, stride, start, dynamic):
    cap = run["capture"]
    require(cap["algebraic"] != dynamic and cap["grid_samples"] == 1+cycles*(2 if dynamic else 1)
            and run["matrix"]["unknowns"] == 3+n*(2 if dynamic else 1), "bank topology")
    errors = [0., 0.]
    ticks = []
    states = {}
    y, bus, high = 0., 0., False
    for k in range(cycles+1):
        if dynamic:
            if y >= .325:
                high = True
            elif y <= .28:
                high = False
            states[k*1000] = bus, y
        else:
            high = k % 2 == 1
        ticks.append(high)
        if k < cycles and dynamic:
            target = 0. if high else 3.3
            y = rc(y, bus, target, 125e-9)
            bus = target
            states[k*1000+125] = bus, y
            y = rc(y, bus, bus, 875e-9)
    verify_ticks(run, start, cycles, stride, 1e-6, {
        "high": ticks, "enable": [not b for b in ticks],
        f"delay{depth-1}": [False]*depth+ticks[:-depth],
    })
    for i, t in enumerate(run["time_s"]):
        if dynamic:
            rail, node = states[round(t*1e9)]
        else:
            rail = 3.3 if round(t*1e6) % 2 else 0.
            node = rail*.5
        for key, value in [("bus", rail), ("p0", node), (f"p{n-1}", node)]:
            errors[0] = max(errors[0], abs(run["voltages_v"][key][i]-value))
        errors[1] = max(errors[1], abs(run["currents_a"]["Vsrc"][i]+n*(rail-node)/1000.))
    if dynamic:
        levels = [v for ns, (_, v) in states.items() if ns >= start*1000]
        for key, value in [("min", min(levels)), ("max", max(levels))]:
            errors[0] = max(errors[0], abs(cap["extrema"]["V(p0)"][key]-value))
    require(max(errors) < (1e-7 if dynamic else 1e-10), "bank mismatch")
    return dict(max_abs_v=errors[0], max_abs_a=errors[1], enable=cap["activity"]["enable"])


def check_settling(run):
    cap = run["capture"]
    require(cap["grid_samples"] == 104001 and cap["window_samples"] == 5201
            and not cap["algebraic"], "settling grid")
    y, bus, heat = 0., 0., True
    ticks, levels = [], {}
    for k in range(4001):
        if y >= 1.8:
            heat = False
        elif y <= 1.4:
            heat = True
        ticks.append(heat)
        target = 3.3 if heat else 0.
        # The extra 10 us DAC corner is not a regular 4 us sample.
        offsets = sorted([*range(0, 100, 4), 10]) if k < 4000 else [0]
        for t in offsets:
            u = bus+(target-bus)*min(1., t/10)
            load = .5*min(1., max(0., (k-2000)+t/100))
            now = k*100+t
            voltage = u-load
            if now:
                y = rc(y, previous, voltage, (now-us)*1e-6)
            previous, us = voltage, now
            if k >= 3800:
                levels[now] = y, u
        bus = target
    verify_ticks(run, 3800, 4000, 13, 1e-4, {"heat": ticks})
    err = 0.
    for t, v, u in zip(run["time_s"], run["voltages_v"]["sense"], run["voltages_v"]["drive"]):
        y, bus = levels[round(t*1e6)]
        err = max(err, abs(v-y), abs(u-bus))
    values = [v for v, _ in levels.values()]
    bounds = cap["extrema"]["V(sense)"]
    err = max(err, abs(bounds["min"]-min(values)), abs(bounds["max"]-max(values)))
    require(err < 1.5e-7, "settling mismatch")
    comparison = cap["comparison"]
    require(comparison["passed"] and comparison["compared_ticks"] == 193
            and comparison["digital_mismatches"] == 0 and comparison["voltage"]["delta"] <= 1e-6
            and comparison["current"]["delta"] <= 1e-9, "repeating feedback pattern")
    return dict(max_abs_v=err, sense=bounds, heat=cap["activity"]["heat"], comparison=comparison)


def verify(work, args):
    exe = args.bin.resolve()
    report = dict(binary_sha256=digest(exe.read_bytes()), cases={})
    rows = report["cases"]
    for label, params in [
        ("resistor-bank", (8192, 128, 64, 5, 0, False)),
        ("register-chain", (4, 500000, 512, 500, 490000, False)),
        ("capacitor-bank", (256, 2048, 64, 29, 1000, True)),
    ]:
        run, row = measure(work, exe, label, bank(*params))
        row.update(check_bank(run, *params))
        rows[label] = row
    run, row = measure(work, exe, "settling",
                       json.loads((ROOT/"examples/mixed/settling.json").read_bytes()))
    row.update(check_settling(run))
    rows["settling"] = row
    if args.baseline:
        old = args.baseline.resolve()
        report["baseline_sha256"] = digest(old.read_bytes())
        req = ramp()
        _, before = measure(work, old, "before", req, args.repeat)
        full, after = measure(work, exe, "after", req, args.repeat)
        require(before["output_sha256"] == after["output_sha256"], "baseline output changed")
        req["capture"] = dict(voltages=["bus", "p0", "p259"], currents=["Vbank"], digital=["valid"])
        probes, selected = measure(work, exe, "selected", req, args.repeat)
        for key in ["time_s", "tick_indices", "digital"]:
            require(full[key] == probes[key], "window mismatch "+key)
        for key in ["voltages_v", "currents_a"]:
            for name, values in probes[key].items():
                require(full[key][name] == values, "probe mismatch "+name)
        rows.update(before=before, after=after, selected=selected)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bin", type=Path, default=ROOT/"target/release/circuitcraft")
    parser.add_argument("--baseline", type=Path, help="optional earlier CLI for unchanged-output comparison")
    parser.add_argument("--repeat", type=int, choices=range(1, 10), default=3, help="ramp comparison repetitions")
    parser.add_argument("--out", type=Path, help="new directory to retain raw inputs and reports")
    args = parser.parse_args()
    if args.out:
        args.out.mkdir(mode=0o700, parents=True, exist_ok=False)
        report = verify(args.out, args)
    else:
        with tempfile.TemporaryDirectory() as tmp:
            report = verify(Path(tmp), args)
    text = json.dumps(report, indent=2, allow_nan=False)
    if args.out:
        (args.out/"summary.json").write_text(text+"\n", encoding="utf-8")
    print(text)


if __name__ == "__main__":
    main()
