#!/usr/bin/env python3
"""Measure both margins from opposite transient drives on a known three-pole loop."""
import argparse
import json
import math
from pathlib import Path

from check_library_passives import require
from check_tps62162_native import invoke
from power_response import loop
from power_run import validate
from power_sweep import FREQUENCIES


def fixture(sign, cap_ns, switched=False, amplitude=1.):
    # Three buffered RC poles at 100 kHz, DC loop gain four. The feedback
    # connection is closed throughout startup and both measurement periods.
    lines = ["Closed loop gain test", "E1 a 0 sense 0 -4", "R1 a b 1k",
             "E2 c 0 b 0 1", "R2 c d 1k", "E3 e 0 d 0 1", "R3 e out 1k"]
    for i, node in enumerate(("b", "d", "out")):
        lines.append(f"C{i+1} {node} 0 {1/(2*math.pi*1e8):.16e}")
    if switched:
        deck = (Path(__file__).resolve().parents[1]/"examples/power/closed-loop.cir").read_text()
        error_amp = "Eerr err 0 out ref -1"
        require(deck.count(error_amp) == 1 and deck.count(".tran") == 1, "unexpected PWM bench")
        # An explicit feedback RC both limits switching feedthrough and
        # places the phase crossing below half the 1.6 MHz switching rate.
        lines = deck.split(".tran")[0].replace(error_amp,
                "Rfb sense filtered 1k\nCfb filtered 0 820p\nEerr err 0 filtered ref -1").splitlines()
    left = "sense"
    for i, hz in enumerate(FREQUENCIES, 1):
        right = "out" if i == len(FREQUENCIES) else f"add{i}"
        lines.append(f"Vinj{i} {left} {right} SIN(0 {sign*amplitude:g}m {hz} 500u)")
        left = right
    return dict(netlist="\n".join([*lines, ".tran 25n 2m", ".end", ""]),
                voltages=["out", "sense"], currents=[], integration="gear",
                max_internal_step_s=cap_ns*1e-9, gear_control=dict(relative_tolerance=1e-4 if switched else 1e-5, affine_events=switched))


def run(binary, cap, switched=False, amplitude=1.):
    def acquire(sign):
        req = fixture(sign, cap, switched, amplitude)
        payload = json.dumps(req, separators=(",", ":")).encode()
        check = invoke(binary, "check-trace", payload, 30)
        result = invoke(binary, "trace", payload, 240)
        return validate(check, payload, result, 2000, 25)
    return dict(loop(acquire(1), acquire(-1), amplitude), max_step_ns=cap, amplitude_mv=amplitude)


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--bin", type=Path, required=True)
    ap.add_argument("--pwm", action="store_true", help="Also run the closed-loop synchronous buck")
    args = ap.parse_args()
    x = math.sqrt(4**(2/3)-1)
    expected = dict(hz=1e5*x, phase_margin_deg=180-3*math.degrees(math.atan(x)),
                    gain_margin_db=20*math.log10(2), phase_crossing_hz=1e5*math.sqrt(3))
    rows = [run(args.bin.resolve(), cap) for cap in (25, 12.5)]
    for row in rows:
        u = row["unity"]
        require(row["repeatable"] and u and row["gain_margin_status"] == "measured"
                and abs(u["hz"]/expected["hz"]-1) < .02
                and abs(u["phase_margin_deg"]-expected["phase_margin_deg"]) < 1.
                and len(row["phase_crossings"]) == 1
                and abs(row["phase_crossings"][0]["hz"]/expected["phase_crossing_hz"]-1) < .02
                and abs(row["gain_margin_db"]-expected["gain_margin_db"]) < .3,
                "closed-loop identification outside analytic tolerances")
    result = dict(expected=expected, runs=rows)
    if args.pwm:
        result["pwm"] = pwm = [run(args.bin.resolve(), cap, True, amp)
                                for cap, amp in ((25, 1.), (10, 1.), (25, .5))]
        require(all(r["both_margins_pass"] and abs(r["gain_margin_db"]-pwm[0]["gain_margin_db"]) < 1.
                    and abs(r["unity"]["phase_margin_deg"]-pwm[0]["unity"]["phase_margin_deg"]) < 5
                    and abs(r["unity"]["hz"]/pwm[0]["unity"]["hz"]-1.) < .1 for r in pwm),
                "PWM margin outside limits or not reproducible")
    print(json.dumps(result, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
