"""Bounded ngspice 47 raw reader and full-grid comparison for power regressions.

Use a trusted local ngspice with host-native binary doubles. The raw format
lowercases probe names. Returned mappings retain the requested spelling.
"""
from array import array
import math
import os
import re

from check_library_passives import require

MAX_POINTS = 10_000_000
MAX_BYTES = 512 * 1024 * 1024
MAX_HEADER = 16 * 1024


def _header(stream, voltages, currents):
    names = ["time", *voltages, *currents]
    require(2 <= len(names) <= 128
            and all(isinstance(n, str) and re.fullmatch(r"[A-Za-z0-9_.:+-]+", n) for n in names)
            and len({n.lower() for n in names}) == len(names), "invalid or ambiguous probes")
    text, marker, _ = stream.read(MAX_HEADER).partition(b"Binary:\n")
    require(marker and text.endswith(b"\n"), "missing binary plot")
    offset = len(text) + len(marker)
    text, marker, columns = text.decode("ascii").partition("Variables:\n")
    require(marker and text.endswith("\n"), "missing variable declarations")
    meta = {}
    for line in text.splitlines():
        key, sep, value = line.partition(": ")
        require(sep and key not in meta and value.strip(), "invalid or duplicate raw header")
        meta[key] = value.strip()
    require(set(meta) == {"Title", "Date", "Command", "Plotname", "Flags", "No. Variables", "No. Points"}
            and re.fullmatch(r"ngspice-47(?:\.\d+)?, Build.*", meta["Command"])
            and meta["Plotname"] == "Transient Analysis" and meta["Flags"] == "real"
            and meta["No. Variables"] == str(len(names)), "unexpected ngspice 47 plot")
    expected = [("time", "time")]
    expected.extend((f"v({n.lower()})", "voltage") for n in voltages)
    expected.extend((f"i({n.lower()})", "current") for n in currents)
    require([line.split() for line in columns.splitlines()] ==
            [[str(i), n, kind] for i, (n, kind) in enumerate(expected)], "unexpected probes")
    require(re.fullmatch(r"[1-9][0-9]{0,7}", meta["No. Points"]), "invalid point count")
    count = int(meta["No. Points"])
    total = count * len(names) * 8
    require(2 <= count <= MAX_POINTS and total <= MAX_BYTES, "raw data exceeds limits")
    stream.seek(offset)
    require(os.fstat(stream.fileno()).st_size == stream.tell() + total, "unexpected binary plot size")
    return names, count


def read_raw(path, voltages, currents, max_step_ns, stop_us):
    """Read all requested probes, from zero through stop, with no resampling."""
    cap, stop = max_step_ns * 1e-9, stop_us * 1e-6
    require(0 < cap < math.inf and 0 < stop < math.inf, "invalid time limits")
    require(isinstance(voltages, (list, tuple)) and isinstance(currents, (list, tuple)),
            "expected ordered probe lists")
    require(path.is_file() and not path.is_symlink(), "invalid raw path")
    with path.open("rb") as stream:
        names, count = _header(stream, voltages, currents)
        width = len(names)
        result = {k: array("d") for k in names}
        # Deinterleave a bounded block of doubles in C, without per-row lists
        # or a second copy of the full file. Validate every stored sample.
        last = None
        for base in range(0, count, 8192):
            chunk = array("d")
            try:
                chunk.fromfile(stream, min(count - base, 8192) * width)
            except EOFError as exc:
                raise ValueError("truncated raw plot") from exc
            require(all(map(math.isfinite, chunk)), "nonfinite raw value")
            for i, dest in enumerate(result.values()):
                dest.extend(chunk[i::width])
            for t in chunk[::width]:
                if last is None:
                    require(t == 0., "raw plot must begin at t=0")
                else:
                    require(0. < t - last <= cap + 8 * math.ulp(t), "nonmonotone or incomplete raw grid")
                last = t
        require(abs(last - stop) <= 8 * math.ulp(stop) and not stream.read(1), "unexpected raw endpoint")
    return result


def _validate(data):
    require(isinstance(data, dict) and "time" in data and len(data) > 1,
            "expected time and signals")
    t = data["time"]
    require(2 <= len(t) <= MAX_POINTS and 8 * len(data) * len(t) <= MAX_BYTES and t[0] == 0.
            and all(len(a) == len(t) and all(map(math.isfinite, a)) for a in data.values()),
            "incomplete or nonfinite comparison data")
    prev = -1.
    for x in t:
        require(x > prev, "nonmonotone comparison grid")
        prev = x
    return t


def compare(left, right):
    """Linearly sample right at every left time, returning RMS and peak error.

    Inputs are dicts of arrays or lists in seconds, V and A. RMS integrates
    squared sample errors by trapezoids. Both grids must cover the same run.
    """
    t, u = _validate(left), _validate(right)
    require(left.keys() == right.keys(), "comparison probe mismatch")
    require(abs(t[-1] - u[-1]) <= 8 * math.ulp(t[-1]), "comparison endpoint mismatch")
    names = [key for key in left if key != "time"]
    signals = [(left[k], right[k]) for k in names]
    peak = [0.] * len(names)
    area = [0.] * len(names)
    j = 1
    # Locate each bracket once for every channel. Trapezoid weights are
    # half the sum of adjacent intervals, including both endpoints.
    for i, x in enumerate(t):
        while j + 1 < len(u) and u[j] < x:
            j += 1
        weight = (t[i + 1] if i + 1 < len(t) else x) - (t[i - 1] if i else x)
        f = min(1., (x - u[j - 1]) / (u[j] - u[j - 1]))
        for k, (a, b) in enumerate(signals):
            error = abs(a[i] - ((1. - f) * b[j - 1] + f * b[j]))
            if error > peak[k]:
                peak[k] = error
            area[k] += weight * error * error
    result = {}
    for k, name in enumerate(names):
        rms = math.sqrt(.5 * area[k] / t[-1])
        require(math.isfinite(rms) and math.isfinite(peak[k]), "comparison overflow")
        result[name] = dict(rms=rms, max_abs=peak[k])
    return result
