"""Run a native, pin-checked TI transient with only five output probes.

The default checks the first microsecond, before regulation. Use --ramp
for 60 us of input ramp at 10 ns intervals, or --full
for the far more expensive startup and load steps on a 10 ns output grid.
"""
import argparse
import hashlib
import json
import math
from pathlib import Path
import subprocess
import tempfile

import check_tps62162_startup as ref


def request(original, vendor, full, ramp=False):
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
    return json.dumps(dict(netlist="\n".join(lines), voltages=["in", "out", "sw", "pg"],
                           currents=["L1"]), separators=(",", ":")).encode()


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
    i = result["currents_a"]["L1"]
    signals = [t, v["in"], v["out"], v["sw"], v["pg"], i]
    ref.check(all(len(a) == preflight["samples"] for a in signals), "incomplete pin set")
    if full:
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
    ap.add_argument("--timeout", type=int, default=600)
    args = ap.parse_args()
    root = args.library.resolve(strict=True)
    manifest, template = ref.application(root)
    binary = args.bin.resolve(strict=True)
    sdk = args.sdk.resolve(strict=True)
    with tempfile.TemporaryDirectory() as tmp:
        payload = request(ref.make_deck(root, sdk, Path(tmp).resolve()),
                          ref.vendor_bytes(args.ti_model), args.full, args.ramp)
    preflight = invoke(binary, "check-trace", payload, 45)
    ref.check(preflight["input_sha256"] == hashlib.sha256(payload).hexdigest()
              and preflight["matrix"]["backend"] == "sparse"
              and preflight["matrix"]["unknowns"] >= 600, "incorrect preflight")
    data = dict(format="circuitcraft.native-vendor/1", vendor_sha256=ref.VENDOR_SHA,
                library_sha256=manifest["sha256"], application=template["id"],
                revision=template["revision"], preflight=preflight, status="PREFLIGHT_ONLY")
    if not args.check_only:
        try:
            result = invoke(binary, "trace", payload, args.timeout)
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
