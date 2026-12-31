"""Separate sample-wise reproducibility from engineering envelopes."""
import math

from check_library_passives import require
from power_metrics import LIMITS
from power_waveforms import compare


def transition_control():
    return dict(relative_tolerance=.0007, event_tolerance_s=5e-13, affine_events=True,
                windows=[dict(start_s=a*1e-6, end_s=b*1e-6, max_step_s=8e-9)
                         for a, b in ((50, 110), (380, 480), (1200, 1400), (1800, 2000))])


def reference_check(left, right, rail):
    """Neither adaptive reference grid is privileged."""
    require(0 < rail < math.inf, "expected positive nominal voltage")
    a, b = ({key: c[key] for key in ("time", "out")} for c in (left, right))
    errors = [compare(x, y)["out"] for x, y in ((a, b), (b, a))]
    limits = dict(rms=LIMITS["grid_rms_fraction"]*rail, max_abs=LIMITS["grid_peak_fraction"]*rail)
    return dict(errors_v=errors, limits_v=limits,
                repeatable=all(row[k] <= limit for row in errors for k, limit in limits.items()))


def envelope(runs):
    """Read only metrics from complete, independently validated transition traces."""
    if set(runs) != {"native", "reference", "fine"} or any("error" in r for r in runs.values()):
        return None
    rows = [r["metrics"] for r in runs.values()]
    if not all(r["status"] == "PASS" and all(r["criteria"].values()) for r in rows):
        return None

    def spread(values):
        vals = list(values)
        require(all(map(math.isfinite, vals)), "invalid operating point")
        return max(vals)-min(vals)
    keys = ("mean_v", "ripple_v", "min_v", "max_v")
    by_mode = {mode: {key: spread(row["windows"][mode][key] for row in rows) for key in keys}
               for mode in ("buck", "boost", "restored")}
    return dict(t90_spread_s=spread(r["t90_s"] for r in rows), by_mode_spread=by_mode,
                maximum_mean_spread_v=max(m["mean_v"] for m in by_mode.values()),
                maximum_ripple_spread_v=max(m["ripple_v"] for m in by_mode.values()))
