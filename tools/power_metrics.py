"""Time-weighted transient measurements shared by the native and PSpice-mode runs."""
import math
import struct

from check_library_passives import require


LIMITS = dict(mean_v=0.010, steady_current_a=0.003, t90_relative=0.05,
              transient_v=0.020, shutdown_v=0.020, grid_peak_fraction=.01, grid_rms_fraction=.001)
PHASES = ("nominal", "lighter", "restored")


def reference_rows(stream, case):
    """Read a single, complete ngspice real binary transient, never a preview."""
    header, marker, _ = stream.read(4096).partition(b"Binary:\n")
    require(marker, "missing binary plot")
    offset = len(header) + len(marker)
    fields, variables = header.decode("ascii").split("Variables:\n", 1)
    meta = dict(row.split(": ", 1) for row in fields.splitlines() if ": " in row)
    vs, currents = case.probes
    names = ["time", *(f"v({n})" for n in vs), f"i({currents[0].lower()})"]
    require(meta["Plotname"] == "Transient Analysis" and meta["Flags"] == "real"
            and int(meta["No. Variables"]) == len(names)
            and [row.split()[1] for row in variables.splitlines()] == names, "unexpected reference plot")
    count = int(meta["No. Points"])
    row = struct.Struct(f"={len(names)}d")
    require(case.count <= count <= 10_000_000 and stream.seek(0, 2) == offset + count * row.size,
            "invalid reference size")
    stream.seek(offset)
    for _ in range(0, count, 8192):
        yield from row.iter_unpack(stream.read(8192 * row.size))


class OutputGrid:
    """Interpolate only VOUT to the public native grid, without storing the full adaptive trace."""
    def __init__(self, case):
        self.step = case.step_ns * 1e-9
        self.count = case.count
        self.values = []

    def capture(self, rows):
        previous = None
        for row in rows:
            yield row  # analyze() validates the row before we interpolate it.
            t, v = row[0], row[2]
            if previous is None:
                self.values.append(v)
            else:
                start, first = previous
                while len(self.values) < self.count:
                    target = len(self.values) * self.step
                    if target > t + 1e-15:
                        break
                    fraction = min(1., max(0., (target - start) / (t - start)))
                    self.values.append(first + fraction * (v - first))
            previous = t, v
        require(len(self.values) == self.count, "truncated comparison grid")

    def difference(self, samples):
        require(len(samples) == len(self.values) == self.count, "output grid mismatch")
        delta = [abs(a - b) for a, b in zip(samples, self.values)]
        peak = max(delta)
        return dict(samples=self.count, rms_v=math.sqrt(math.fsum(x * x for x in delta) / self.count),
                    max_abs_v=peak, at_s=delta.index(peak) * self.step)


class Window:
    def __init__(self, case, start, end, fraction):
        self.case = case
        self.start = start * 1e-6
        self.end = end * 1e-6
        self.target = case.load_ma * fraction / 1000
        self.area_v = self.area_i = self.elapsed = 0.
        self.low = self.min_pg = self.min_sw = math.inf
        self.high = self.max_sw = -math.inf
        self.edges = 0
        self.max_fb_error = 0.

    def add(self, left, right):
        t0, t1 = left[0], right[0]
        a, b = max(t0, self.start), min(t1, self.end)
        if b <= a:
            return
        if a != t0 or b != t1:
            f, g = (a - t0) / (t1 - t0), (b - t0) / (t1 - t0)
            delta = [y - x for x, y in zip(left, right)]
            right = [x + g * d for x, d in zip(left, delta)]
            left = [x + f * d for x, d in zip(left, delta)]
        self.elapsed += b - a
        self.area_v += (b - a) * (left[2] + right[2]) / 2
        self.area_i += (b - a) * (left[-1] + right[-1]) / 2
        self.low = min(self.low, left[2], right[2])
        self.high = max(self.high, left[2], right[2])
        if self.case.buck:
            self.edges += left[4] < 2.5 <= right[4]
            self.min_sw = min(self.min_sw, left[4], right[4])
            self.max_sw = max(self.max_sw, left[4], right[4])
            self.min_pg = min(self.min_pg, left[5], right[5])
            self.max_fb_error = max(self.max_fb_error, abs(left[3] - left[2] / 2),
                                    abs(right[3] - right[2] / 2))

    def result(self):
        width = self.end - self.start
        require(abs(self.elapsed - width) < 1e-14, "incomplete steady window")
        v = self.area_v / width
        # Negative I(V1) denotes current drawn from the bench supply.
        current = self.area_i / width * (1 if self.case.buck else -1)
        criteria = dict(regulated=abs(v - self.case.vout) <= self.case.vout * .03,
                        extrema=self.low >= .95 * self.case.vout and self.high <= 1.05 * self.case.vout,
                        load=abs(current - self.target) <= max(.002, self.target * .05))
        result = dict(window_s=[self.start, self.end], mean_v=v, min_v=self.low, max_v=self.high,
                      mean_current_a=current, target_a=self.target, criteria=criteria)
        if self.case.buck:
            criteria.update(switching=self.edges >= 5 and self.min_sw < 1 and self.max_sw > 4,
                            power_good=self.min_pg > self.case.vout * .9, feedback=self.max_fb_error < .01)
            result.update(min_pg_v=self.min_pg, rising_edges=self.edges, max_fb_error_v=self.max_fb_error)
        return result


def analyze(case, rows, *, uniform=False, reference_step_ns=None):
    """Use the same windows on the native fixed output and the adaptive reference."""
    stop, release, restore, off = [u * 1e-6 for u in
                                   (case.stop_us, case.release_us, case.restore_us, case.disable_us)]
    ends = (case.release_us, case.restore_us, case.disable_us or case.stop_us)
    windows = {name: Window(case, end - case.window_us, end, level)
               for name, end, level in zip(PHASES, ends, (1., .5, 1.))}
    jumps = {key: dict(min_v=math.inf, max_v=-math.inf) for key in ("release", "reapply")}
    dt = (reference_step_ns if reference_step_ns is not None else case.step_ns) * 1e-9
    ncols = 1 + sum(map(len, case.probes))
    previous = t90 = None
    peak = peak_i = pre_enable = 0.
    threshold = .9 * case.vout
    preview = []
    for n, row in enumerate(rows, 1):
        require(len(row) == ncols and all(type(x) in (float, int) and math.isfinite(x) for x in row),
                "invalid trace sample")
        t, vin, out = row[:3]
        require(abs(vin - case.vin * min(t / 100e-6, 1.)) < 1e-5, "wrong input ramp")
        if case.vbias:
            require(abs(row[4] - case.vbias * min(t / 100e-6, 1.)) < 1e-5, "wrong bias ramp")
        if uniform:
            require(abs(t - (n - 1) * dt) < 1e-15, "wrong native time grid")
        if off:
            enable = 3.3 * max(0., min(1., (t - .00015) / 2e-6, (off + 2e-6 - t) / 2e-6))
            require(abs(row[3] - enable) < 1e-5, "wrong enable pulse")
            if t < .00015:
                pre_enable = max(pre_enable, abs(out))
        if previous is None:
            require(t == 0. and abs(out) < .01, "wrong initial state")
        else:
            t0 = previous[0]
            require(0 < t - t0 <= dt * 1.0001, "non-monotone or missing data")
            if t90 is None and out >= threshold:
                t90 = t0 + (threshold - previous[2]) / (out - previous[2]) * (t - t0)
            if t > windows["nominal"].start:
                for w in windows.values():
                    if w.start < t and t0 < w.end:
                        w.add(previous, row)
        if release <= t <= (off or stop):
            jump = jumps["release" if t < restore else "reapply"]
            jump["min_v"] = min(jump["min_v"], out)
            jump["max_v"] = max(jump["max_v"], out)
        peak, peak_i = max(peak, out), max(peak_i, abs(row[-1]))
        if t >= stop * len(preview) / 600 - 1e-15:
            preview.append([t, vin, out])
        previous = row
    require(previous and abs(previous[0] - stop) < 1e-14 and (not uniform or n == case.count),
            "incomplete transient")
    stats = {name: w.result() for name, w in windows.items()}
    criteria = dict(started=t90 is not None and (150e-6 if off else 0.) < t90 < windows["nominal"].start,
                    output_peak=peak <= case.vout * 1.05,
                    load_steps=all(j["min_v"] >= case.vout * .95 for j in jumps.values()),
                    windows=all(all(w["criteria"].values()) for w in stats.values()))
    if off:
        criteria.update(disabled=pre_enable < .01, discharged=abs(previous[2]) < .05)
    return dict(status="PASS" if all(criteria.values()) else "FAIL", criteria=criteria, samples=n,
                t90_s=t90, peak_v=peak, final_v=previous[2], peak_abs_current_a=peak_i,
                current_quantity="I(L1)" if case.buck else "-I(V1)", windows=stats,
                load_transients=jumps, columns=["time_s", "vin_v", "vout_v"], preview=preview)


def compare(case, actual, reference, grid):
    if actual["status"] != "PASS" or reference["status"] != "PASS":
        return dict(status="FAIL", reason="individual limits")
    def error(field):
        return max(abs(actual["windows"][p][field] - reference["windows"][p][field]) for p in PHASES)

    extrema = max(abs(actual["load_transients"][j][k] - reference["load_transients"][j][k])
                  for j in ("release", "reapply") for k in ("min_v", "max_v"))
    delta = dict(mean_v=error("mean_v"), steady_current_a=error("mean_current_a"),
                 t90_relative=abs(actual["t90_s"] / reference["t90_s"] - 1),
                 transient_v=max(extrema, abs(actual["peak_v"] - reference["peak_v"])))
    if case.disable_us:
        delta["shutdown_v"] = abs(actual["final_v"] - reference["final_v"])
    require(grid["samples"] == case.count, "wrong VOUT comparison sample count")
    delta.update(grid_peak_fraction=grid["max_abs_v"] / case.vout,
                 grid_rms_fraction=grid["rms_v"] / case.vout)
    checks = {key: value <= LIMITS[key] for key, value in delta.items()}
    return dict(status="PASS" if all(checks.values()) else "FAIL", criteria=checks, differences=delta,
                vout_grid=grid,
                observed_peak_current_difference_a=abs(actual["peak_abs_current_a"] - reference["peak_abs_current_a"]))
