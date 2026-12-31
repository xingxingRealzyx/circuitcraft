"""Protection fixtures bound to the reviewed applications. See docs/power-protection.md."""

from bisect import bisect_left, bisect_right
import hashlib
import math
import re


# Engineering models are deliberately local to their fixtures. They do not
# describe other pin straps, replace part-library models or claim TI validation.
_LATCH = [
    ".SUBCKT CC_LATCH en ov pg pgth vin vo dv g ilm timer",
    "Rov ov g 1T", "Rtimer timer g 1T",
    # The 100 uA test current measures R_ILM. V(ilm) is an internal proxy.
    "Itest g ilm 100u",
    # State storage gives independent UVP and EN rising/falling thresholds.
    "Cvalid valid g 1n", "Rvalid valid g 1T",
    "Gvalid g valid VALUE={IF(V(vin)<2.42,-V(valid)/1k,IF(V(vin)>2.53,(1-V(valid))/1k,0))}",
    "Cenable ena g 1n", "Renable ena g 1T",
    "Genable g ena VALUE={IF(V(en)<1.09,-V(ena)/1k,IF(V(en)>1.2,(1-V(ena))/1k,0))}",
    "Eon run g VALUE={IF(V(valid)>.5,IF(V(ena)>.5,IF(V(memory)<.5,1,0),0),0)}",
    "Gdv g dv VALUE={IF(V(run)>0.5,LIMIT((6-V(dv))/1k,0,2u),-V(dv)/1k)}",
    "Rdv dv g 1T",
    "Rgate run gate 1k", "Cgate gate g 5n",
    "Epath amps g VALUE={LIMIT(V(gate),0,1)*LIMIT((MIN(V(vin),MIN(5.74,V(dv)))-V(vo))/.0283,0,.3334/MAX(.001,V(ilm)))}",
    "Gpass vin vo amps g 1",
    # Thermal analogy, 1 V/K, 1 A/W, 25 C ambient. Cth is a test parameter.
    "Gheat g rise VALUE={MAX(0,V(amps)*V(vin,vo))}",
    "Rth rise g 41.7", "Cth rise g 22u",
    "Cmem memory g 1n", "Rmem memory g 1T",
    "Gmem g memory VALUE={IF(V(rise)>129,(1-V(memory))/1k,IF(V(rise)<119,IF(MIN(V(en)-.45,V(vin)-.001)<0,-V(memory)/1k,0),0))}",
    # Hysteretic PGTH with inrush interlock. RC response approximates deglitch.
    "Cok ok g 17n", "Rok ok g 1T",
    "Gok g ok VALUE={IF(V(run)<.5,-V(ok)/1k,IF(V(pgth)<1.09,-V(ok)/1k,IF(V(pgth)>1.2,IF(V(dv)>5,(1-V(ok))/1k,0),0)))}",
    "Gpg pg g VALUE={MIN(V(pg)/10,(1-LIMIT(V(ok),0,1))*.33m)}",
    ".ENDS CC_LATCH",
]

_MUX = [
    ".SUBCKT CC_VCOMP vo b cp2 ov2 ov1 pr1 a vo2 st ilm ss g",
    "Itest g ilm 10u",
    # Only the light-load, both-inputs-valid VCOMP mode is exercised.
    "Gss g ss VALUE={IF(V(a)>2.8,LIMIT((5.5-V(ss))/1k,0,78u),-V(ss)/1k)}",
    "Rss ss g 1T",
    "Csel sel g 68n", "Rsel sel g 1T",
    "Gsel g sel VALUE={IF(V(b)<2.8,-V(sel)/1k,IF(V(b,a)>-.28,(1-V(sel))/1k,IF(V(b,a)<-.28-.035*V(a),-V(sel)/1k,0)))}",
    # Non-overlapping enables. The 20/80 % crossing interval is about 94 us.
    "Ea sa g VALUE={LIMIT((.2-V(sel))/.15,0,1)}",
    "Eb sb g VALUE={LIMIT((V(sel)-.8)/.15,0,1)}",
    "Elim lim g VALUE={65.2*(MAX(.18,V(ilm))*100)**(-.861)}",
    "Ga a vo VALUE={V(sa)*LIMIT((MIN(V(a),V(ss))-V(vo))/.056,0,V(lim))}",
    "Gb b vo2 VALUE={V(sb)*LIMIT((MIN(V(b),V(ss))-V(vo2))/.056,0,V(lim))}",
    ".ENDS CC_VCOMP",
]

CASES = {
    "usb": dict(
        pid="C24593", mpn="TPS2051BDBVR",
        pins="VOUT GND OC_N EN VIN",
        nodes=dict(VIN="in", VOUT="out", GND="0", OC_N="fault", EN="en", VLOGIC="vio"),
        passives=("C1 in 0 0.1u", "C2 out 0 0.1u", "R1 vio fault 10k"),
        ports="0 in in en out out out fault 0", entry="TPS2051B_TRANS",
        basis="vendor", filename="TPS2051B_TRANS.lib",
        model_sha256="1203a242b8215b35965ad1f837ba6628b39bee755fcbacd3d66d934b79a29da8",
        voltages=["in", "out", "en", "fault"], currents=["V1"],
        lines=[
            "V1 in 0 PWL(0 0 100u 5)",
            "Ven en 0 PWL(0 0 200u 0 210u 3.3 35000u 3.3 35010u 0)",
            "Vio vio 0 PWL(0 0 100u 3.3)",
            "Rload out 0 25",
            "Vp press 0 PWL(0 0 4000u 0 4050u 0.46 18000u 0.46 18050u 0)",
            "Gload out 0 VALUE={V(press)*V(out)}",
        ],
        step_ns=500, stop_us=40000,
        notes="TI TPS2051B_TRANS family model. Input/output groups are tied for DBV. PWPD uses GND only.",
    ),
    "latch": dict(
        pid="C2870148", mpn="TPS259472LRPWR",
        pins="EN - PG PGTH VIN VOUT DVDT GND ILM -",
        nodes=dict(VIN="in", VOUT="out", GND="0", EN="en", PG="pg", PGTH="pgth",
                   DVDT="dv", ILM="ilm", VIO="vio", DIV="div"),
        passives=("C1 in 0 0.1u", "C2 out 0 1u", "R1 ilm 0 1.8k", "R2 vio pg 10k",
                  "R3 out div 10k", "R4 div pgth 10k", "R5 pgth 0 10k", "C3 dv 0 10n"),
        ports="en nc2 pg pgth in out dv 0 ilm nc10", entry="CC_LATCH",
        basis="engineering", voltages=["in", "out", "en", "pg", "pgth"], currents=["V1"],
        lines=_LATCH + [
            "V1 in 0 PWL(0 0 100u 5 32000u 5 32500u 7 34500u 7 35000u 5)",
            "Ven en 0 PWL(0 0 200u 0 210u 3.3 43000u 3.3 43020u .9 43500u .9 43520u 3.3 46000u 3.3 46020u 0 47000u 0 47020u 3.3)",
            "Vio vio 0 PWL(0 0 100u 3.3)",
            "Rload out 0 10",
            "Vp press 0 PWL(0 0 37000u 0 37500u .5 41000u .5 41500u 0)",
            "Gload out 0 VALUE={V(press)*V(out)}",
        ],
        step_ns=1000, stop_us=75000,
        notes="Engineering model. TI SLVMDJ6A is encrypted. Assumed thermal capacitance tests latch behavior only.",
    ),
    "mux": dict(
        pid="C485916", mpn="TPS2121RUXR",
        pins="VOUT IN2 GND GND GND GND VIN VOUT GND ILIM SS GND",
        nodes=dict(VIN="in", IN2="in2", VOUT="out", GND="0", ILIM="ilim", SS="ss"),
        passives=("C1 in 0 0.1u", "C2 in2 0 0.1u", "C3 out 0 10u", "R1 ilim 0 100k", "C4 ss 0 0.1u"),
        ports="out in2 0 0 0 0 in out 0 ilim ss 0", entry="CC_VCOMP",
        basis="engineering", voltages=["in", "out", "in2"], currents=["V1", "V2"],
        lines=_MUX + [
            "V1 in 0 PWL(0 0 100u 5)",
            "V2 in2 0 PWL(0 0 100u 4.1 24000u 4.1 26000u 5 29000u 5 31000u 4.1)",
            "Rload out 0 250",
        ],
        step_ns=500, stop_us=33000,
        notes="Engineering VCOMP approximation for settled inputs. TI TPS2121_TRANS has unresolved convergence issues.",
    ),
}

# The same passive network with a second, independent fault-clear path.
CASES["power_cycle"] = dict(CASES["latch"], lines=_LATCH + [
    "V1 in 0 PWL(0 0 100u 5 32000u 5 32500u 7 34500u 7 35000u 5 "
    "43000u 5 43020u 1.5 43500u 1.5 43520u 5 46000u 5 46020u 0 47000u 0 47020u 5)",
    "Ven en 0 PWL(0 0 200u 0 210u 3.3)",
    *CASES["latch"]["lines"][len(_LATCH)+2:],
])

# Keep this trial separate. Convergence or missing current observability cannot
# be repaired by silently substituting the engineering model.
MUX_VENDOR = {
    **CASES["mux"], "ports": "0 0 ilim in in2 0 0 0 ss 0 out out", "entry": "TPS2121_TRANS",
    "lines": CASES["mux"]["lines"][len(_MUX):], "basis": "vendor", "filename": "TPS2121_TRANS.lib",
    "model_sha256": "e3bacc9dfb1cf6c5b855d0773ce791ea6a2471fe951b1e08be78380b363c5e40",
    "options": "method=trap reltol=0.001 klu",
    "notes": "TI original diagnostic only. Removes two empty continuation lines. No quiescent or thermal model.",
}


def prepare(key, data):
    if key != "mux_vendor":
        return data
    if hashlib.sha256(data).hexdigest() != MUX_VENDOR["model_sha256"]:
        raise ValueError("unexpected TPS2121 model")
    normalized, count = re.subn(rb"(?m)^\+[ \t]*\r?\n", b"", data)
    if count != 2 or hashlib.sha256(normalized).hexdigest() != "f30aa36ae4ea7698ae0e4f18a4d79aa277af1468efe1da9ca98523a007048b5f":
        raise ValueError("unexpected TPS2121 continuations")
    return normalized


class _Trace:
    """Window extrema include every saved point, even on an adaptive grid."""

    def __init__(self, case, columns):
        if not {"time", *case["voltages"], *case["currents"]}.issubset(columns):
            raise ValueError("missing protection probes")
        self.data = columns
        self.t = columns["time"]
        stop = case["stop_us"] * 1e-6
        cap = case["step_ns"] * 1e-9 + 8 * math.ulp(stop)
        if (len(self.t) < 2 or self.t[0] != 0 or abs(self.t[-1]-stop) > 8 * math.ulp(stop)
                or any(not 0 < b-a <= cap for a, b in zip(self.t, self.t[1:]))):
            raise ValueError("missing protection waveform interval")
        for probe in (*case["voltages"], *case["currents"]):
            if len(columns[probe]) != len(self.t) or not all(map(math.isfinite, columns[probe])):
                raise ValueError(f"invalid protection waveform {probe}")

    def limits(self, name, start, end):
        values = self.data[name][bisect_left(self.t, start*1e-6):bisect_right(self.t, end*1e-6)]
        return float(min(values)), float(max(values))

    def within(self, name, start, end, low, high):
        a, b = self.limits(name, start, end)
        return low <= a and b <= high

    def edges(self, name, threshold, start, end):
        """Interpolate rising and falling crossings. Count repeats as chatter."""
        x = self.data[name]
        answer = []
        for i in range(bisect_right(self.t, start*1e-6), bisect_right(self.t, end*1e-6)):
            a, b = x[i-1], x[i]
            if (a < threshold) != (b < threshold):
                weight = (threshold-a)/(b-a)
                answer.append(float(1e6 * (self.t[i-1] + weight*(self.t[i]-self.t[i-1]))))
                if len(answer) > 3:  # even the full PG cycle has at most three
                    break
        return answer


def _usb(w):
    ok = w.within
    edges = w.edges("fault", 1.65, 300, 40000)
    low, high = w.limits("V1", 4500, 18000)
    criteria = dict(
        enable=ok("in", 200, 40000, 4.99, 5.01) and ok("en", 300, 35000, 3.2, 3.4),
        nominal=ok("out", 2500, 4000, 4.9, 5.01) and ok("V1", 2500, 4000, -.205, -.19),
        limiting=.7 <= -high <= -low <= 1.3 and ok("out", 4500, 18000, 1.4, 2.6),
        oc_deglitch=len(edges) == 2 and 4000 <= edges[0]-4000 <= 15000
        and 4000 <= edges[1]-18000 <= 15000,
        open_drain=ok("fault", 300, 7900, 3.1, 3.4) and ok("fault", 17000, 21900, -.05, .4)
        and ok("fault", 33500, 40000, 3.1, 3.4),
        recovered=ok("out", 19500, 35000, 4.9, 5.01) and ok("V1", 19500, 35000, -.205, -.19),
        disabled=ok("en", 35100, 40000, -.01, .01) and ok("out", 38000, 40000, -.05, .05)
        and ok("V1", 38000, 40000, -.001, .001),
    )
    return dict(criteria=criteria, oc_edges_us=edges, limit_a=[-high, -low],
                peak_input_a=-w.limits("V1", 4000, 4500)[0],
                overload_v=w.limits("out", 4500, 18000), recovered_v=w.limits("out", 19500, 35000))


def _latch(w, cycle=False):
    ok = w.within
    pg = w.edges("pg", 1.65, 300, 75000)
    trip = w.edges("out", .1, 38000, 46000)
    low, high = w.limits("V1", 37600, 38500)
    criteria = dict(
        rated=ok("in", 300, 31500, 4.99, 5.01) and ok("out", 26000, 32000, 4.95, 5.01)
        and ok("V1", 26000, 32000, -.51, -.49),
        dvdt=ok("out", 12000, 12500, 2.30, 2.50) and ok("out", 19000, 19500, 3.7, 3.9),
        divider=max(abs(3*x-y) for x, y in zip(w.data["pgth"], w.data["out"])) < .005,
        pg_sequence=len(pg) == 3 and 24900 <= pg[0] <= 25600 and 37300 <= pg[1] <= 37700
        and 71700 <= pg[2] <= 72600 and ok("pg", 300, 24800, -.05, .4)
        and ok("pg", 26000, 37000, 3.1, 3.4) and ok("pg", 37700, 71500, -.05, .4),
        overvoltage=ok("in", 33000, 34000, 6.99, 7.01) and ok("out", 33000, 34000, 5.6, 5.8)
        and ok("out", 32000, 35000, 4.9, 5.8) and ok("out", 35500, 37000, 4.95, 5.01),
        limiting=1.82 <= -high <= -low <= 1.88 and ok("out", 37600, 38500, 3.02, 3.15),
        trip=len(trip) == 1 and 38500 < trip[0] < 40000 and ok("en", 37000, 43000, 3.2, 3.4),
        remains_latched=ok("in", 35500, 75000, 4.99, 5.01) and ok("out", 40000, 47000, -.05, .05)
        and ok("V1", 40000, 47000, -.001, .001),
        partial_toggle=ok("en", 43100, 43400, .89, .91) and ok("en", 43600, 46000, 3.2, 3.4),
        full_reset=ok("en", 46100, 46900, -.01, .01) and ok("en", 47100, 75000, 3.2, 3.4)
        and ok("out", 55000, 55500, 1.55, 1.75) and ok("out", 73000, 75000, 4.95, 5.01)
        and ok("V1", 73000, 75000, -.51, -.49) and ok("pg", 73000, 75000, 3.1, 3.4),
    )
    if cycle:
        criteria.pop("partial_toggle")
        criteria.pop("full_reset")
        criteria["brownout"] = (ok("in", 43100, 43400, 1.49, 1.51)
                                and ok("in", 43600, 46000, 4.99, 5.01))
        criteria["remains_latched"] = (ok("en", 41000, 75000, 3.2, 3.4)
                                       and ok("out", 40000, 47000, -.05, .05)
                                       and ok("V1", 43600, 46000, -.001, .001))
        criteria["full_cycle"] = (ok("in", 46100, 46900, -.01, .01)
                                   and ok("in", 47100, 75000, 4.99, 5.01)
                                   and ok("out", 55000, 55500, 1.55, 1.75)
                                   and ok("out", 73000, 75000, 4.95, 5.01)
                                   and ok("V1", 73000, 75000, -.51, -.49)
                                   and ok("pg", 73000, 75000, 3.1, 3.4))
    return dict(criteria=criteria, pg_edges_us=pg, limit_a=[-high, -low],
                clamp_v=w.limits("out", 33000, 34000), model_trip_us=trip[0] if len(trip) == 1 else None,
                after_partial_toggle_v=w.limits("out", 43600, 46000), reset_v=w.limits("out", 73000, 75000))


def _mux(w):
    ok = w.within
    a, b = (w.edges(source, -.01, 22000, 33000) for source in ("V1", "V2"))
    entry, back = w.limits("out", 24000, 27000), w.limits("out", 29000, 32000)
    i1, i2 = (w.limits(source, 22000, 33000) for source in ("V1", "V2"))
    criteria = dict(
        sources=ok("in", 22000, 33000, 4.99, 5.01) and ok("in2", 22000, 24000, 4.09, 4.11)
        and ok("in2", 26000, 29000, 4.99, 5.01) and ok("in2", 31100, 33000, 4.09, 4.11),
        primary=ok("out", 22000, 24000, 4.95, 5.01) and ok("V1", 22000, 24000, -.021, -.019)
        and ok("V2", 22000, 24000, -.001, .001),
        equal_prefers_in2=ok("out", 26500, 29000, 4.95, 5.01) and ok("V2", 26500, 29000, -.021, -.019)
        and ok("V1", 26500, 29000, -.001, .001),
        primary_restored=ok("out", 31300, 33000, 4.95, 5.01) and ok("V1", 31300, 33000, -.021, -.019)
        and ok("V2", 31300, 33000, -.001, .001),
        break_before_make=len(a) == len(b) == 2 and 25300 < a[0] < b[0] < 25600
        and 30000 < b[1] < a[1] < 30300,
        no_sustained_reverse=max(i1[1], i2[1]) < .0001,
        current_limited=min(i1[0], i2[0]) > -1.26,
        hold_up=4.7 <= entry[0] <= entry[1] <= 5.05 and 4.3 <= back[0] <= back[1] <= 5.05,
    )
    return dict(criteria=criteria, in1_edges_us=a, in2_edges_us=b,
                minimum_to_in2_v=entry[0], minimum_return_v=back[0],
                maximum_supply_a=[-i1[0], -i2[0]], above_4v75=min(entry[0], back[0]) >= 4.75)


def measure(key, columns):
    """Evaluate the same physical windows for both solvers. Times are in seconds."""
    if key != "mux_vendor" and key not in CASES:
        raise ValueError("unknown protection fixture")
    case = MUX_VENDOR if key == "mux_vendor" else CASES[key]
    evaluator = {"usb": _usb, "latch": _latch, "power_cycle": lambda w: _latch(w, True), "mux": _mux, "mux_vendor": _mux}[key]
    report = evaluator(_Trace(case, columns))
    report["status"] = "PASS" if all(report["criteria"].values()) else "FAIL"
    return report


# Independent stress study. Effective capacitance changes are deliberately
# excluded from CASES because they no longer describe the reviewed BOM.
def _margin_case(cap_uf, ramp_ms):
    case = CASES["mux"]
    stop = 31000 + 1000*ramp_ms
    parts = list(case["passives"])
    parts[parts.index("C3 out 0 10u")] = f"C3 out 0 {cap_uf}u"
    lines = list(case["lines"])
    i = lines.index("V2 in2 0 PWL(0 0 100u 4.1 24000u 4.1 26000u 5 29000u 5 31000u 4.1)")
    lines[i] = lines[i].replace("31000u", f"{stop-2000}u")
    return {**case, "passives": tuple(parts), "lines": lines, "stop_us": stop}


def _margin_metrics(case, data):
    trace = _Trace(case, data)
    stop = case["stop_us"]
    ok = trace.within
    first = trace.limits("out", 24000, 29000)[0]
    second = trace.limits("out", 29000, stop)[0]
    peak = -trace.limits("V1", 29000, stop)[0]
    criteria = dict(
        primary=ok("in", 22000, stop, 4.99, 5.01) and ok("in2", 22000, 24000, 4.09, 4.11)
        and ok("V1", 22000, 24000, -.021, -.019) and ok("V2", 22000, 24000, -.001, .001),
        equal=ok("in2", 26500, 29000, 4.99, 5.01) and ok("V1", 26500, 29000, -.001, .001)
        and ok("V2", 26500, 29000, -.021, -.019),
        restored=ok("in2", stop-1500, stop, 4.09, 4.11) and ok("out", stop-1500, stop, 4.95, 5.01)
        and ok("V1", stop-1500, stop, -.021, -.019) and ok("V2", stop-1500, stop, -.001, .001),
        current=all(ok(p, 22000, stop, -1.26, .0001) for p in ("V1", "V2")),
    )
    return dict(criteria=criteria, minimum_to_in2_v=first, minimum_return_v=second,
                return_peak_input_a=peak, above_4v75=min(first, second) >= 4.75)


def _margin_trial(binary, oracle, cap_uf, ramp_ms):
    from pathlib import Path
    from tempfile import TemporaryDirectory

    import check_tps62162_startup as ref
    from power_run import solve
    from power_waveforms import compare, read_raw

    c = _margin_case(cap_uf, ramp_ms)
    step, stop = c["step_ns"], c["stop_us"]
    body = ["VCOMP margin", f"XU1 {c['ports']} {c['entry']}", *c["lines"], *c["passives"]]
    tran = f".tran {step}n {stop}u"
    request = dict(netlist="\n".join([*body, tran, ".end", ""]), integration="gear",
                   voltages=c["voltages"], currents=c["currents"])
    reference = "\n".join([*body, ".options method=gear reltol=0.001 klu",
                            ".save v(in) v(out) v(in2) i(V1) i(V2)",
                            tran+f" 0 {step//2}n", ".end", ""]).encode("ascii")
    with TemporaryDirectory() as tmp:
        path = Path(tmp).resolve()
        native, record = solve(binary, request, path/"trace.json", stop, step)
        raw = ref.run_solver(oracle, path, reference)
        fine = read_raw(raw, c["voltages"], c["currents"], step/2, stop)
    left, right = _margin_metrics(c, native), _margin_metrics(c, fine)
    delta = compare(native, fine)
    verified = (all(left["criteria"].values()) and all(right["criteria"].values())
                and left["above_4v75"] == right["above_4v75"] and delta["out"]["rms"] < .005
                and abs(left["minimum_return_v"]-right["minimum_return_v"]) < .01)
    return dict(effective_uf=cap_uf, fall_ms=ramp_ms, native=left, reference=right,
                deltas=delta, native_sha256=record["check"]["netlist_sha256"],
                reference_sha256=hashlib.sha256(reference).hexdigest(), verified=verified)


def main():
    import argparse
    import json
    from pathlib import Path

    from power_run import binaries

    parser = argparse.ArgumentParser(description="VCOMP hold-up study, engineering model only")
    parser.add_argument("--bin", type=Path, required=True)
    parser.add_argument("--ngspice", type=Path, required=True)
    args = parser.parse_args()
    identity = binaries(args)
    trials = [_margin_trial(args.bin.resolve(), args.ngspice.resolve(), cap, duration)
              for cap, duration in ((10, 2), (47, 2), (100, 2), (100, 8))]
    valid = all(row["verified"] for row in trials) and identity == binaries(args)
    report = dict(format="circuitcraft.vcomp-margin/1", basis="engineering", binaries=identity,
                  verified=valid, trials=trials)
    print(json.dumps(report, indent=2, allow_nan=False))
    return int(not valid)


if __name__ == "__main__":
    raise SystemExit(main())
