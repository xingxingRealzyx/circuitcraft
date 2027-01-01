"""Build a CircuitCraft calibration request from two independent SI/metric CSV records."""
import argparse
import csv
from hashlib import sha256
import io
import json
import math
from pathlib import Path
import re
import sys

from check_preview import record, require

MAX_BYTES = 6 * 1024**2
PREFIX = {"": 1., "p": 1e-12, "n": 1e-9, "µ": 1e-6, "u": 1e-6, "m": 1e-3,
          "k": 1e3, "M": 1e6, "G": 1e9}


def read(path):
    with path.open("rb") as stream:
        data = stream.read(MAX_BYTES+1)
    require(len(data) <= MAX_BYTES, "input exceeds 6 MiB")
    return data


def scale(header, field, expected):
    match = re.fullmatch(re.escape(field)+r"\[([pnuµmkMG]?)(V|A|Hz|s)\]", header)
    require(match and match[2] == expected, f"expected {field} in {expected}")
    return PREFIX[match[1]]


def dataset(path, probe, kind, instrument):
    raw = read(path)
    rows = csv.reader(io.StringIO(raw.decode("utf-8-sig"), newline=""), strict=True)
    header = next(rows, [])
    require(len(header) == 3, "expected at[unit],value[unit],uncertainty[unit]")
    scales = [scale(header[0], "at", probe["axis_unit"]), scale(header[1], "value", probe["unit"]),
              scale(header[2], "uncertainty", probe["unit"])]
    require(kind in ("synthetic", "measured") and
            ((kind == "measured" and instrument and instrument.strip() == instrument)
             or (kind == "synthetic" and instrument is None)), "only measured data requires --instrument")
    source = dict(kind=kind, id=path.stem, artifact_sha256=sha256(raw).hexdigest())
    if instrument:
        source["instrument"] = instrument
    points = []
    direction = None
    for row in rows:
        require(len(row) == 3 and len(points) < 2048, f"invalid row or too many points at line {rows.line_num}")
        values = []
        for text, factor in zip(row, scales):
            require(re.fullmatch(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?", text.strip()),
                    f"invalid number at line {rows.line_num}")
            value = float(text)*factor
            require(math.isfinite(value) and (value != 0. or
                    not re.search("[1-9]", text.lower().split("e")[0])), "CSV numeric range exceeded")
            values.append(value)
        at, value, uncertainty = values
        require(uncertainty > 0 or (kind == "synthetic" and uncertainty == 0), "invalid uncertainty")
        if points:
            last = points[-1]["at"]
            if direction is None:
                direction = at > last
            require(at != last and (at > last) == direction, "non-monotone axis")
        points.append(dict(at=at, value=value, uncertainty=uncertainty))
    require(len(points) >= 3, "at least three samples per CSV required")
    return dict(source=source, points=points)


def convert(config, fit, validation, kind, instrument=None):
    req = record(read(config))
    require(set(req) == {"netlist", "parameter", "probe", "tolerance"}, "expected a template without observations")
    for role, path in (("fit", fit), ("validation", validation)):
        req[role] = dataset(path, req["probe"], kind, instrument)
    a, b = req["fit"]["source"], req["validation"]["source"]
    require(a["id"].casefold() != b["id"].casefold() and a["artifact_sha256"] != b["artifact_sha256"],
            "use two distinct files and recording names")
    ticks = sorted(p["at"] for role in ("fit", "validation") for p in req[role]["points"])
    require(not any(math.isclose(x, y, rel_tol=32*sys.float_info.epsilon)
                    for x, y in zip(ticks, ticks[1:])), "overlapping observation points")
    return req


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ("template", "fit", "validation", "out"):
        parser.add_argument("--"+arg, type=Path, required=True)
    parser.add_argument("--kind", choices=("synthetic", "measured"), required=True)
    parser.add_argument("--instrument")
    args = parser.parse_args()
    try:
        req = convert(args.template, args.fit, args.validation, args.kind, args.instrument)
        data = (json.dumps(req, ensure_ascii=False, allow_nan=False)+"\n").encode()
        require(len(data) <= MAX_BYTES, "calibration request exceeds 6 MiB")
        with args.out.open("xb") as out:
            out.write(data)
    except (OSError, csv.Error, ValueError, TypeError, KeyError, RecursionError) as exc:
        parser.exit(1, f"{exc}\n")


if __name__ == "__main__":
    main()
