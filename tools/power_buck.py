"""Closed-loop switching regression for the C311983 application, without TI model bytes.

See https://www.ti.com/lit/ds/symlink/tps54302.pdf (SLVSDG6C, sections 5 and 6).
The 0.596 V reference, 5 ms soft start and nominal 400 kHz switching frequency
come from TI. The PI gains, current feedback and pulse shaping are engineering
assumptions. This fixture does not characterize the IC's proprietary controller.
"""
from bisect import bisect_left, bisect_right
import math

from check_library_passives import require

_PWM = [
    ".SUBCKT CC_BUCK boot en g sw vin fb",
    "Rpull vin en 1meg",
    "Eboot bias sw VALUE={MIN(5,V(vin))}",
    "Rboot bias boot 5",
    "Vref ref g PWL(0 0 100u 0 5100u .596)",
    "Vtri ramp g PULSE(0 1 0 2300n 100n 100n 2500n)",
    "Eerr err g ref fb 1",
    "Gamp g integral err g .22",
    "Cint integral g 1u",
    "Rint integral g 1meg",
    "Ecmd duty g VALUE={LIMIT((5.5*V(ref)+16*V(err)+V(integral)-1.2*V(amp))/MAX(4.5,V(vin)),0,.96)}",
    "Egate gate g VALUE={IF(V(en)>1.23,LIMIT(20*(V(duty)-V(ramp)),0,1),0)}",
    # A finite-edge switching bridge draws the corresponding source current.
    # Lump the template's 338 mOhm DCR and about 62 mOhm switch loss into Rpath.
    # Keeping L1 at the external SW pin preserves the reviewed passive network.
    "Ebridge drive g VALUE={V(vin)*V(gate)}",
    "Rpath drive sense .4",
    "Vmeas sense sw 0",
    "Hsen amp g Vmeas 1",
    "Ginput vin g VALUE={V(gate)*V(amp)}",
    ".ENDS CC_BUCK",
]

CASES = {
    "buck_proxy": dict(
        pid="C311983", mpn="TPS54302DDCR", pins="GND SW VIN FB - BOOT",
        nodes=dict(VIN="in", VOUT="out", GND="0", SW="sw", BOOT="boot", FB="fb",
                   DIV1="div1", DIV2="div2", DIV3="div3"),
        passives=("C1 in 0 22u", "C2 in 0 0.1u", "C3 boot sw 0.1u", "L1 sw out 10u",
                  "C4 out 0 22u", "C5 out 0 22u", "R1 out fb 100k", "R2 fb div1 10k",
                  "R3 div1 div2 10k", "R4 div2 div3 1.1k", "R5 div3 0 1.1k",
                  "C6 out fb 16p", "C7 out fb 16p", "C8 out fb 16p"),
        ports="boot nc5 0 sw in fb", entry="CC_BUCK", basis="engineering",
        voltages=["in", "out", "fb", "sw"], currents=["L1"],
        lines=_PWM + [
            "V1 in 0 PWL(0 0 100u 8)",
            "Rload out 0 4.125",
            "Irelease 0 out PWL(0 0 5600u 0 5605u .4 6350u .4 6355u 0)",
        ],
        step_ns=100, stop_us=7100, reference_ns=[50, 25],
        notes=("Engineering PI/PWM approximation, TI SLVSDG6C nominal timing and reference only. "
               "Ideal capacitors, 0.4 ohm combined series loss, simplified EN pull-up and boot bias. "
               "No vendor bytes, spread spectrum, pulse skipping, fault limits or thermal prediction."),
    ),
}

VSET = .596 * (1 + 100 / 22.2)
LOAD_OHM = 4.125
FREQ_HZ = 400_000
WINDOWS_US = {"nominal": (5400, 5550), "lighter": (6150, 6300), "restored": (6950, 7100)}


def _window(columns, start_us, end_us):
    """Clip to exact endpoints before integrating data on either solver's grid."""
    t = columns["time"]
    start, end = start_us * 1e-6, min(end_us * 1e-6, t[-1])
    a, b = bisect_right(t, start), bisect_left(t, end)

    def clip(name):
        y = columns[name]

        def at(i, x):
            return y[i-1] + (y[i]-y[i-1]) * ((x-t[i-1]) / (t[i]-t[i-1]))

        return [at(a, start), *y[a:b], at(b, end)]

    times = [start, *t[a:b], end]
    dt = [y-x for x, y in zip(times, times[1:])]

    def mean(values):
        return math.fsum(h * (x+y) / 2 for h, x, y in zip(dt, values, values[1:])) / (end-start)

    out, amp, sw = clip("out"), clip("L1"), clip("sw")
    # Exact RMS of the piecewise linear current, including the triangular ripple.
    energy = math.fsum(h * (x*x + x*y + y*y) / 3 for h, x, y in zip(dt, amp, amp[1:]))
    return dict(mean_v=mean(out), mean_a=mean(amp), rms_a=math.sqrt(energy / (end-start)),
                ripple_v=max(out)-min(out), ripple_a=max(amp)-min(amp), fb_v=mean(clip("fb")),
                sw_min_v=min(sw), sw_max_v=max(sw), rises=sum(x < 4 <= y for x, y in zip(sw, sw[1:])))


def measure(key, columns):
    """Apply the same engineering limits to native and ngspice traces."""
    require(key in CASES, "unknown buck fixture")
    case = CASES[key]
    require(set(columns) == {"time", *case["voltages"], *case["currents"]}, "unexpected buck probes")
    t = columns["time"]
    require(len(t) >= 2 and t[0] == 0. and abs(t[-1]-case["stop_us"]*1e-6) <= 1e-15
            and all(len(values) == len(t) and all(map(math.isfinite, values)) for values in columns.values())
            and all(0 < t[i]-t[i-1] <= case["step_ns"]*1e-9 + 1e-15 for i in range(1, len(t))),
            "invalid or incomplete buck trace")
    out, amp = columns["out"], columns["L1"]
    t90 = next((x for x, y in zip(t, out) if y >= .9*3.3), None)
    windows = {name: _window(columns, *times) for name, times in WINDOWS_US.items()}
    peak_a = max(map(abs, amp))
    peak_v = max(out)
    release = bisect_left(t, 5600e-6)
    restore = bisect_left(t, 6350e-6)
    release_peak = max(out[release:restore])
    restore_min = min(out[restore:])
    # These are fixture regression limits, not manufacturer specifications.
    # 90% of the 5 ms ramp follows a 100 us input rise. The ±5% transient
    # envelope is relative to the fitted divider. The L1 limits are from R30.
    criteria = dict(
        input=all(abs(x-8) < .01 for x in columns["in"][bisect_left(t, 100e-6):]),
        soft_start=t90 is not None and 4.4e-3 <= t90 <= 4.8e-3 and min(out) > -.02,
        transient=peak_v <= 1.05*VSET and min(out[bisect_left(t, 5100e-6):]) >= .95*VSET,
        load_response=release_peak > VSET+.01 and restore_min < VSET-.01,
        inductor=peak_a < 1.90 and all(w["rms_a"] < 1.64 for w in windows.values()),
    )
    for name, w in windows.items():
        target_a = VSET/LOAD_OHM - (.4 if name == "lighter" else 0.)
        duty = (VSET + .4*target_a) / 8
        # Ideal CCM ripple from volt-second balance and capacitor charge.
        # Allow for smoothed PWM edges and grid sampling of the extrema.
        delta_a = 8*duty*(1-duty) / (FREQ_HZ*10e-6)
        delta_v = delta_a / (8*FREQ_HZ*44e-6)
        criteria[name+"_regulation"] = (abs(w["mean_v"]-VSET) <= .01*VSET
                                        and abs(w["fb_v"]-.596) <= .006
                                        and abs(w["mean_a"]-target_a) <= .02)
        criteria[name+"_switching"] = (w["sw_min_v"] < .5 and w["sw_max_v"] > 7.
                                       and 59 <= w["rises"] <= 61)  # 60 cycles in 150 us
        criteria[name+"_ripple"] = (.75*delta_a <= w["ripple_a"] <= 1.25*delta_a
                                    and .6*delta_v <= w["ripple_v"] <= 1.4*delta_v)
    return dict(status="PASS" if all(criteria.values()) else "FAIL", criteria=criteria,
                target_v=VSET, t90_s=t90, peak_v=peak_v, peak_a=peak_a,
                release_peak_v=release_peak, restore_min_v=restore_min, windows=windows)
