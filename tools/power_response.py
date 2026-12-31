"""Time-weighted performance and switched-loop measurements on complete traces."""
from bisect import bisect_left, bisect_right
import cmath
import math

from check_library_passives import require
from power_sweep import FREQUENCIES


def window(t, start, end):
    """Trapezoid weights for a clipped interval. Interpolate the endpoints."""
    i = bisect_right(t, start)-1
    j = bisect_left(t, end)
    require(0 <= i < j < len(t), "missing integration interval")
    def weights(k):
        left, right = max(t[k], start), min(t[k+1], end)
        dx = t[k+1]-t[k]
        frac = ((right-t[k])+(left-t[k]))/(2*dx)
        return (right-left)*(1-frac), (right-left)*frac
    area = [0.]*(j-i+1)
    for k in range(i, j):
        a, b = weights(k)
        area[k-i] += a
        area[k+1-i] += b
    return [(i+k, w/(end-start)) for k, w in enumerate(area)]


def recovery(t, out, start, end, target):
    """Time to re-enter a 0.5% band through the next edge, with 20 us dwell."""
    i, j = bisect_left(t, start), bisect_left(t, end)
    require(j > i and t[-1]+1e-15 >= end, "incomplete recovery interval")
    last = next((k for k in range(j-1, i-1, -1) if abs(out[k]-target) > .005*target), None)
    if last is not None and last+1 >= j:
        return None
    entry = start if last is None else t[last+1]
    return max(0., (entry-start)*1e6) if end-entry >= 20e-6 else None


def performance(data, load):
    t, out = data["time"], data["out"]
    require(len(t) > 1 and t[0] == 0 and abs(t[-1]-.001) < 1e-15
            and all(0 < y-x <= 20.001e-9 for x, y in zip(t, t[1:]))
            and all(len(v) == len(t) and all(map(math.isfinite, v)) for v in data.values()),
            "incomplete performance grid")
    windows = {}
    for name, start, fraction in (("nominal", 550, 0), ("lighter", 700, .5), ("restored", 950, 0)):
        weights = window(t, start*1e-6, (start+50)*1e-6)
        v = [out[k] for k, w in weights if w > 0]
        mean = sum(w*out[k] for k, w in weights)
        pin = -sum(w*data["in"][k]*data["V1"][k] for k, w in weights)
        # The parallel current source removes part of the resistive load.
        pout = sum(w*out[k]*(out[k]*load/3300-fraction*load/1000) for k, w in weights)
        ratio = pout/pin if pin > 0 else None
        windows[name] = dict(mean_v=mean, min_v=min(v), max_v=max(v), ripple_v=max(v)-min(v),
                             input_w=pin, load_w=pout, apparent_ratio=ratio,
                             plausible_energy=ratio is not None and 0 < ratio <= 1.)
    t90 = next((x for x, y in zip(t, out) if y >= 2.97), None)
    peak = max(out)
    ripple = max(w["ripple_v"] for w in windows.values())
    error = max(abs(w["mean_v"]-3.3) for w in windows.values())
    delays = [recovery(t, out, a, b, windows[key]["mean_v"])
              for a, b, key in [(.0006, .00075, "lighter"), (.00075, .001, "restored")]]
    criteria = dict(startup=abs(out[0]) < .1 and t90 is not None and 0 < t90 < .00055,
                    peak=peak <= 3.465, regulation=error <= .099,
                    excursion=min(out[bisect_left(t, .00055):]) >= 3.135,
                    ripple=ripple <= .0165, recovery=all(d is not None and d <= 100 for d in delays))
    # Rank only feasible solutions. Normalize by the voltage budgets.
    score = max(0., peak-3.3)/.165 + error/.099 + ripple/.0165
    return dict(status="PASS" if all(criteria.values()) else "FAIL", criteria=criteria, score=score,
                peak_v=peak, t90_s=t90, ripple_v=ripple, max_mean_error_v=error, recovery_us=delays,
                windows=windows, peak_a=max(map(abs, data["L1"])))


def choose(metrics):
    """Do not change a passing circuit. Never choose an infeasible replacement."""
    if metrics[0]["status"] == "PASS":
        return 0
    feasible = ((m["score"], pf) for pf, m in metrics.items() if m["status"] == "PASS")
    return min(feasible, default=(None, None))[1]


def crossings(points):
    """Flag ambiguous, rising or absent unity crossings instead of guessing phase margin."""
    if len(points) < 2 or points[0]["db"] <= 0. or points[-1]["db"] >= 0.:
        return None
    hits = []
    for a, b in zip(points, points[1:]):
        y, z = a["db"], b["db"]
        if y*z > 0:
            continue
        if y == z:
            return None
        alpha = y/(y-z)
        phase = a["deg"] + alpha*(b["deg"]-a["deg"])
        hits.append(dict(hz=a["hz"]*(b["hz"]/a["hz"])**alpha,
                         phase_margin_deg=180+phase, falling=y > z))
    if len(hits) == 2 and hits[0]["falling"] and hits[1]["falling"] and math.isclose(hits[0]["hz"], hits[1]["hz"]):
        return hits[0]
    return hits[0] if len(hits) == 1 and hits[0]["falling"] else None


def gain_crossings(points):
    """Find every observable odd-180° crossing of the unwrapped phase.

    A marker that just touches the target, a flat interval or a sample
    at either endpoint is ambiguous. Do not extrapolate through it.
    """
    hits = []
    for i, a in enumerate(points):
        require(a["hz"] > 0 and all(math.isfinite(a[k]) for k in ("hz", "deg", "db"))
                and (i == 0 or a["hz"] > points[i-1]["hz"]), "invalid frequency sweep")
    for i, a in enumerate(points):
        phase = a["deg"]
        target = 180. + 360.*round((phase-180.)/360.)
        if phase == target:
            if i == 0 or i == len(points)-1 or (points[i-1]["deg"]-target)*(points[i+1]["deg"]-target) >= 0.:
                return None
            hits.append(dict(hz=a["hz"], gain_margin_db=-a["db"], phase_deg=target))
        if not i:
            continue
        b = points[i-1]
        span = phase-b["deg"]
        if abs(span) >= 180.:
            return None
        if (b["deg"]-target)*(phase-target) < 0:
            f = (target-b["deg"])/span
            hz = math.exp((1-f)*math.log(b["hz"])+f*math.log(a["hz"]))
            hits.append(dict(hz=hz, gain_margin_db=-((1-f)*b["db"]+f*a["db"]), phase_deg=target))
    return hits


def margins(points):
    """Screen measured margins without assuming phase outside the band."""
    require(len(points) >= 2, "too few return-ratio measurements")
    hits = gain_crossings(points)
    consistent = all(0 <= p["injection_error"] < .02 and 0 <= p["repeat_error"] < .15 for p in points)
    unity = crossings(points) if consistent else None
    if not consistent:
        hits = None
    gm = min((h["gain_margin_db"] for h in (hits or [])), default=None)
    reason = ("not_repeatable" if not consistent else "ambiguous" if hits is None else
              "outside_band_or_absent" if not hits else "measured")
    passed = (unity is not None and 45 <= unity["phase_margin_deg"] < 180
              and hits is not None and (gm is None or gm >= 6))
    return dict(points=points, unity=unity, repeatable=consistent, phase_crossings=hits,
                gain_margin_db=gm, gain_margin_status=reason, screening_pass=passed,
                both_margins_pass=passed and gm is not None)


def loop(positive, negative, drive_mv, frequencies=FREQUENCIES):
    """Differential lock-in between regulator output and high-impedance divider.

    Use opposite drives to cancel unforced switching ripple. Compare two
    independent integer-cycle windows, not interpolated preview points.
    """
    t = positive["time"]
    require(drive_mv > 0 and len(t) > 1 and t == negative["time"] and t[0] == 0 and abs(t[-1]-.002) <= 1e-15
            and all(0 < y-x <= 25.001e-9 for x, y in zip(t, t[1:]))
            and all(len(c[k]) == len(t) and all(map(math.isfinite, c[k]))
                    for c in (positive, negative) for k in ("out", "sense")), "unpaired injection")
    periods = [window(t, a, b) for a, b in [(.001, .0015), (.0015, .002)]]
    diff = {k: [x-y for x, y in zip(positive[k], negative[k])] for k in ("out", "sense")}
    points = []
    require(2 <= len(frequencies) <= 64 and all(isinstance(hz, int) and 0 < hz < 10_000_000
            and hz % 2000 == 0 for hz in frequencies)
            and all(x < y for x, y in zip(frequencies, frequencies[1:])), "invalid lock-in frequencies")
    for hz in frequencies:
        ratios, errors = [], []
        for weights in periods:
            v, u = 0j, 0j
            for k, w in weights:
                factor = w*cmath.exp(-2j*math.pi*hz*t[k])
                v += factor*diff["out"][k]
                u += factor*diff["sense"][k]
            require(min(abs(v), abs(u)) > 1e-9, "unobservable loop signal")
            errors.append(abs((u-v)/(-1j*drive_mv*.001)-1))
            ratios.append(-v/u)
        avg = sum(ratios)/len(ratios)
        require(abs(avg) > 1e-12, "unstable estimate")
        deg = math.degrees(cmath.phase(avg))
        if points:
            prev = points[-1]["deg"]
            deg = prev + ((deg-prev+180) % 360) - 180
        points.append(dict(hz=hz, db=20*math.log10(abs(avg)), deg=deg, injection_error=max(errors),
                           repeat_error=abs(ratios[0]-ratios[1])/abs(avg)))
    return margins(points)
