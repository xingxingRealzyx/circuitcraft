"""Run a native, pin-checked TI transient with only five output probes.

The default checks the first microsecond, before regulation. Use --ramp
for 60 us of input ramp, or --full for startup and load steps on a 10 ns
output grid. Gear chooses internal steps. Use --max-internal-step-s 5e-9
to repeat with a tighter cap while preserving all output times.
"""
import argparse
import hashlib
import json
import math
from pathlib import Path
import subprocess
import tempfile

import check_tps62162_startup as ref


def request(original, vendor, full, ramp=False, max_internal_step_s=None):
    ref.check(not (full and ramp), "ambiguous simulation length")
    lines = original.decode("ascii").splitlines()
    ref.check(lines[-3:] == [".save v(in) v(out) v(sw) v(pg) i(L1)",
                              ".tran 100n 800u 0 10n", ".end"]
              and lines[-4] == ".options method=gear reltol=0.001"
              and lines[1] == ".include vendor.lib", "unexpected oracle directives")
    # Only the native solver controls integration. Never import .control or
    # .include directives from a user-specified netlist.
    lines[1] = vendor.decode("ascii").replace("\r\n", "\n")
    tran = ".tran 10n 800u" if full else (".tran 10n 60u" if ramp else ".tran 100n 1u")
    lines[-4:] = [tran, ".end", ""]
    data = dict(netlist="\n".join(lines), integration="gear",
                voltages=["in", "out", "sw", "pg"], currents=["L1"])
    if max_internal_step_s is not None:
        ref.check(math.isfinite(max_internal_step_s) and max_internal_step_s > 0.,
                  "invalid internal step cap")
        data["max_internal_step_s"] = max_internal_step_s
    return json.dumps(data, separators=(",", ":")).encode()


def verify_check(check, payload, count, unknowns=660):
    req = json.loads(payload)
    ref.check(check["format"] == "circuitcraft.trace-check/1" and check["version"]
              and check["input_sha256"] == hashlib.sha256(payload).hexdigest()
              and check["netlist_sha256"] == hashlib.sha256(req["netlist"].encode()).hexdigest()
              and check["matrix"] == {"backend": "sparse", "unknowns": unknowns}
              and check["temperature_c"] == 27. and check["samples"] == count
              and check["integration"] == req["integration"] == "gear"
              and check.get("max_internal_step_s") == req.get("max_internal_step_s")
              and check["voltages"] == req["voltages"] and check["currents"] == req["currents"],
              "incorrect preflight")


def diagnostics(check, stats, step_s):
    # Trial counters include the discarded attempts; these are diagnostics,
    # not additional solution samples.
    keys = ("trials", "accepted", "newton_retries", "error_rejections",
            "event_splits", "first_order_steps", "symbolic_reuses")
    ref.check(isinstance(stats, dict)
              and all(type(stats.get(k)) is int and stats[k] >= 0 for k in keys)
              and stats["accepted"] >= check["samples"] - 1
              and stats["accepted"] >= stats["first_order_steps"]
              and stats["trials"] == sum(stats[k] for k in keys[1:5])
              and 0. <= stats["max_scaled_error"] <= 1.
              and 0. < stats["smallest_step_s"] <= stats["largest_step_s"]
              <= min(step_s, check.get("max_internal_step_s", step_s)) + 2e-18,
              "invalid Gear diagnostics")
    return stats


def invoke(binary, command, payload, timeout):
    run = subprocess.run([binary, command, "--matrix", "sparse", "-"], input=payload,
                         capture_output=True, timeout=timeout)
    if run.returncode != 0:
        raise RuntimeError(json.loads(run.stderr)["error"][:2048])
    return json.loads(run.stdout)


def analyze(result, preflight, full, ramp=False):
    ref.check(result["check"] == preflight and result["format"] == "circuitcraft.trace/1",
              "trace identity mismatch")
    t = result["time_s"]
    v = result["voltages_v"]
    ref.check(set(v) == {"in", "out", "sw", "pg"} and set(result["currents_a"]) == {"L1"},
              "unexpected probe set")
    i = result["currents_a"]["L1"]
    signals = [t, v["in"], v["out"], v["sw"], v["pg"], i]
    ref.check(all(len(a) == preflight["samples"] for a in signals), "incomplete pin set")
    if full:
        ref.check(len(t) == 80001 and all(abs(x - k * 1e-8) < 1e-16 for k, x in enumerate(t)),
                  "wrong 10 ns time grid")
        return ref.analyze(zip(*signals))
    step, count = (1e-8, 6001) if ramp else (1e-7, 11)
    ref.check(len(t) == count, "wrong early sample count")
    for k, row in enumerate(zip(*signals)):
        ref.check(all(map(math.isfinite, row))
                  and abs(row[0] - k * step) < 1e-17 and abs(row[1] - k * step * 5e4) < 1e-9,
                  "invalid initial ramp")
    return dict(status="RAMP_ONLY", time_s=t, voltages_v=v, current_l1_a=i)


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    for key in ("bin", "sdk", "library", "ti-model"):
        ap.add_argument("--" + key, type=Path, required=True)
    length = ap.add_mutually_exclusive_group()
    length.add_argument("--full", action="store_true")
    length.add_argument("--ramp", action="store_true", help="first 60 us of the VIN ramp at 10 ns")
    ap.add_argument("--check-only", action="store_true")
    ap.add_argument("--timeout", type=int, default=7200, help="trace timeout in seconds")
    ap.add_argument("--max-internal-step-s", type=float, help="positive Gear cap, e.g. 5e-9")
    args = ap.parse_args()
    ref.check(args.timeout > 0, "timeout must be positive")
    root = args.library.resolve(strict=True)
    manifest, template = ref.application(root)
    binary = args.bin.resolve(strict=True)
    sdk = args.sdk.resolve(strict=True)
    with tempfile.TemporaryDirectory() as tmp:
        original = ref.make_deck(root, sdk, Path(tmp).resolve())
        payload = request(original, ref.vendor_bytes(args.ti_model), args.full, args.ramp,
                          args.max_internal_step_s)
    preflight = invoke(binary, "check-trace", payload, 45)
    verify_check(preflight, payload, 80001 if args.full else (6001 if args.ramp else 11))
    data = dict(format="circuitcraft.native-vendor/1", vendor_sha256=ref.VENDOR_SHA,
                library_sha256=manifest["sha256"], library_revision=manifest["revision"],
                reference_deck_sha256=hashlib.sha256(original).hexdigest(), application=template["id"],
                revision=template["revision"], preflight=preflight, status="PREFLIGHT_ONLY")
    if not args.check_only:
        try:
            result = invoke(binary, "trace", payload, args.timeout)
            step_s = 1e-8 if args.full or args.ramp else 1e-7
            data["diagnostics"] = diagnostics(preflight, result.get("diagnostics"), step_s)
            data.update(analyze(result, preflight, args.full, args.ramp))
        except RuntimeError as error:
            data.update(status="SOLVER_ERROR", diagnostic=str(error))
        except subprocess.TimeoutExpired:
            data.update(status="TIMEOUT", timeout_s=args.timeout)
    ref.check(ref.application(root) == (manifest, template), "application changed")
    print(json.dumps(data, indent=2, allow_nan=False))
    if data["status"] in {"FAIL", "TIMEOUT", "SOLVER_ERROR"}:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
