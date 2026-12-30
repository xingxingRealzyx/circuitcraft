"""Offline external reference for a reviewed TPS62162DSGR application.

Requires a trusted local craft-library SDK, a PCBCraft-Library release, the
authorized SLVM430B model and ngspice 47 with PSpice support. No data or scripts
from a project or a template are executed. See docs/vendor-startup.md.
"""
import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import re
import struct
import subprocess
import tempfile

VENDOR_SHA = "3b45f99c732bd4f46f6ef279a404f931ff6f47d860fc4aa79257f1b8eb1d3a82"
APP_ID = "typical-c40256"
PINS = "PGND VIN EN AGND FB VOS SW PG EP".split()
PORTS = "VIN EN AGND PGND ETPAD PG FB VOS SW".split()
NODES = {"VIN": "in", "VOUT": "out", "SW": "sw", "PG": "pg", "GND": "0"}
PASSIVES = {"C1": ("in", "0", 10e-6, "10u"), "C2": ("out", "0", 22e-6, "22u"),
            "L1": ("sw", "out", 2.2e-6, "2.2u"), "R1": ("out", "pg", 1e5, "100k")}
STOP = 800e-6


def check(ok, message):
    if not ok:
        raise ValueError(message)


def digest(path):
    h = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def vendor_bytes(path):
    check(path.is_file() and path.stat().st_size == 29946, "wrong SLVM430B size")
    raw = path.read_bytes()
    check(hashlib.sha256(raw).hexdigest() == VENDOR_SHA, "unrecognized TI library")
    logical = re.sub(rb"\r?\n\+", b" ", raw)
    header, = re.findall(rb"(?im)^\.subckt[ \t]+TPS62162_TRANS[ \t]+(.+)$", logical)
    check(header.decode("ascii").split() == PORTS, "unexpected TI port order")
    return raw


def application(library):
    release = library / "release"
    manifest = json.loads((release / "manifest.json").read_bytes())
    catalog = digest(release / "catalog.json")
    check(manifest["format"] == "pcbcraft.library-release/2"
          and manifest["file"] == "catalog.json" and type(manifest["revision"]) is int
          and manifest["revision"] > 0
          and manifest["catalog_sha256"] == catalog, "invalid library snapshot")
    apps = json.loads((release / "applications.json").read_bytes())
    check(apps["format"] == "pcbcraft.applications/1"
          and apps["library_sha256"] == manifest["sha256"], "incorrect application binding")
    item, = [item for item in apps["items"] if item["id"] == APP_ID]
    template = item["template"]
    check(item["part_id"] == "C40256" and template["id"] == APP_ID
          and type(item["revision"]) is int and item["revision"] > 0
          and item["revision"] == template["revision"]
          and template["format"] == "pcbcraft.application/1" and template["state"] == "reviewed",
          "reviewed TPS62162 application required")
    for key, value, unit in (("vin", 5, "V"), ("vout", 3.3, "V"), ("iout", .3, "A")):
        spec = template["inputs"][key]
        check(spec["default"] == value and spec["unit"] == unit, f"unexpected {key} rating")
    return manifest, template


def deck(template, inspect):
    parts = {p["ref"]: p for p in template["parts"]}
    check(set(parts) == {"U1", *PASSIVES} and len(parts) == len(template["parts"]),
          "unexpected circuit members")
    info = {}
    for ref, component in parts.items():
        pid = component["part_id"]
        check(re.fullmatch("C[0-9]{1,12}", pid), "invalid catalog ID")
        row = inspect(pid)
        part = row["part"]
        check(part["part_id"] == pid and part["mpn"] == component["mpn"]
              and set(part["pin_names"]) == set(component["pins"])
              and part["pin_pads"] == {key: [key] for key in component["pins"]},
              "symbol or part mismatch")
        info[ref] = row
    chip = info["U1"]["part"]
    check(chip["part_id"] == "C40256" and chip["mpn"] == "TPS62162DSGR"
          and chip["pin_names"] == {str(i): s for i, s in enumerate(PINS, 1)},
          "unexpected regulator pinout")
    by_name = {name: NODES[parts["U1"]["pins"][i]] for i, name in chip["pin_names"].items()}
    by_name["ETPAD"] = by_name["EP"]
    ports = [by_name[name] for name in PORTS]
    check(ports == "in in 0 0 0 pg 0 out sw".split(), "unexpected regulator connections")
    # All interpolated SPICE tokens come from the local allowlist.
    lines = ["TPS62162 isolated buck transient", ".include vendor.lib",
             "V1 in 0 PWL(0 0 100u 5)", "XU1 " + " ".join(ports) + " TPS62162_TRANS"]
    for ref, (a, b, value, token) in PASSIVES.items():
        spec = info[ref]["nominal"]
        check(spec["part_id"] == parts[ref]["part_id"] and spec["basis"] == "nominal"
              and spec["element"] == ref[0] and spec["symbol_pins"] == ["1", "2"]
              and math.isclose(spec["value_si"], value, rel_tol=1e-12),
              f"unexpected {ref} nominal")
        pins = parts[ref]["pins"]
        check([NODES[pins[k]] for k in spec["symbol_pins"]] == [a, b],
              f"unexpected {ref} connections")
        lines.append(f"{ref} {a} {b} {token}")
    lines += ["Rload out 0 11", "Irelease 0 out PWL(0 0 500u 0 502u 150m 620u 150m 622u 0)",
              ".options method=gear reltol=0.001", ".save v(in) v(out) v(sw) v(pg) i(L1)",
              ".tran 100n 800u 0 10n", ".end"]
    return ("\n".join(lines) + "\n").encode("ascii")


def environment(directory):
    env = {"HOME": str(directory), "USERPROFILE": str(directory), "LC_ALL": "C"}
    if os.name == "nt":
        env["SYSTEMROOT"] = os.environ["SYSTEMROOT"]
    return dict(cwd=directory, env=env, stdin=subprocess.DEVNULL, capture_output=True)


def make_deck(library, sdk, directory):
    manifest, template = application(library)

    def inspect(part_id):
        proc = subprocess.run([sdk, "inspect", library, part_id], **environment(directory),
                              check=True, timeout=60)
        row = json.loads(proc.stdout)
        check(row["pin"]["library_sha256"] == manifest["sha256"]
              and row["pin"]["library_revision"] == manifest["revision"],
              "SDK snapshot differs from application")
        return row

    return deck(template, inspect)


def run_solver(binary, directory, netlist):
    opts = environment(directory)
    version = subprocess.run([binary, "-n", "--version"], **opts, check=True, timeout=20)
    check(b"ngspice-47 " in version.stdout + version.stderr, "expected ngspice 47")
    (directory / "startup.cir").write_bytes(netlist)
    proc = subprocess.run([binary, "-n", "-D", "ngbehavior=psa", "-b",
                           "-r", "startup.raw", "startup.cir"], **opts, timeout=900)
    log = (proc.stdout + proc.stderr).decode("utf-8", errors="replace")
    check(proc.returncode == 0 and not re.search(r"error|warning|failed|aborted|fatal", log, re.I),
          "ngspice reported a warning or failure")
    check("Compatibility modes selected: ps a" in log, "expected PSpice mode")
    if re.search(rb"(?im)^\.options\b[^\r\n]*\bklu\b", netlist):
        check("Using KLU as Direct Linear Solver" in log, "expected ngspice KLU solver")
    return directory / "startup.raw"


def records(stream):
    """Accept only one real transient plot from this fixed probe list."""
    header, separator, _ = stream.read(4096).partition(b"Binary:\n")
    check(separator, "missing binary plot")
    stream.seek(len(header) + len(separator))
    fields, variables = header.decode("ascii").split("Variables:\n", 1)
    meta = dict(row.split(": ", 1) for row in fields.splitlines() if ": " in row)
    expected = ["time", "v(in)", "v(out)", "v(sw)", "v(pg)", "i(l1)"]
    check(meta["Plotname"] == "Transient Analysis" and meta["Flags"] == "real"
          and int(meta["No. Variables"]) == len(expected), "unexpected plot type")
    check([row.split()[1] for row in variables.splitlines()] == expected, "unexpected probes")
    count = int(meta["No. Points"])
    row = struct.Struct("=6d")
    check(80_000 <= count <= 10_000_000 and
          os.fstat(stream.fileno()).st_size == stream.tell() + count * row.size,
          "unexpected plot length")
    for _ in range(0, count, 8192):
        yield from row.iter_unpack(stream.read(8192 * row.size))


class Window:
    """Time-weighted integrals and extrema on a constant-load window."""

    def __init__(self, start, end, release):
        self.start, self.end, self.release = start, end, release
        self.initial = self.final = None
        self.area_v = self.area_i = self.area_load = 0.
        self.low = self.min_sw = self.min_pg = math.inf
        self.high = self.max_sw = -math.inf
        self.edges = 0

    def add(self, left, right):
        t0, _, v0, sw0, pg0, i0 = left
        t1, _, v1, sw1, pg1, i1 = right
        a, b = max(self.start, t0), min(self.end, t1)
        if a >= b:
            return
        if a != t0 or b != t1:
            f, g = (a - t0) / (t1 - t0), (b - t0) / (t1 - t0)

            def clip(x, y):
                return x + f * (y - x), x + g * (y - x)

            v0, v1 = clip(v0, v1)
            sw0, sw1 = clip(sw0, sw1)
            pg0, pg1 = clip(pg0, pg1)
            i0, i1 = clip(i0, i1)
        if self.initial is None:
            self.initial = v0
        self.final = v1
        self.low, self.high = min(self.low, v0, v1), max(self.high, v0, v1)
        self.min_sw, self.max_sw = min(self.min_sw, sw0, sw1), max(self.max_sw, sw0, sw1)
        self.min_pg = min(self.min_pg, pg0, pg1)
        self.edges += sw0 < 2.5 <= sw1
        self.area_v += (b - a) * (v0 + v1) / 2
        self.area_i += (b - a) * (i0 + i1) / 2
        # Include the PG pull-up current drawn at the output rail.
        self.area_load += (b - a) * ((v0 + v1) / 22 - self.release
                                     + (v0 + v1 - pg0 - pg1) / 200_000)

    def result(self):
        check(self.initial is not None and self.final is not None, "empty measurement window")
        width = self.end - self.start
        residual = (self.area_i - self.area_load - 22e-6 * (self.final - self.initial)) / width
        criteria = dict(regulated=self.low >= 3.3 * .97 and self.high <= 3.3 * 1.03,
                        switching=self.edges >= 5 and self.min_sw < 1 and self.max_sw > 4,
                        power_good=self.min_pg > 3., balance=abs(residual) < .002)
        return dict(window_s=[self.start, self.end], mean_v=self.area_v / width,
                    min_v=self.low, max_v=self.high, ripple_pp_v=self.high - self.low,
                    mean_inductor_a=self.area_i / width, mean_load_a=self.area_load / width,
                    residual_a=residual, rising_edges=self.edges, min_pg_v=self.min_pg,
                    criteria=criteria)


def analyze(rows, *, max_step=10.001e-9, pg_modeled=True):
    windows = {"nominal": Window(.00045, .0005, 0.), "lighter": Window(.00057, .00062, .15),
               "restored": Window(.00075, STOP, 0.)}
    prior = t90 = None
    trace = []
    peak = peak_i = -math.inf
    n = 0
    jumps = {k: dict(min_v=math.inf, max_v=-math.inf) for k in ("release", "reapply")}
    for n, row in enumerate(rows, 1):
        t, vin, out, sw, pg, current = row
        check(all(map(math.isfinite, row)), "non-finite trace")
        check(abs(vin - 5 * min(t / 100e-6, 1.)) < 1e-5, "invalid input ramp")
        if prior is None:
            check(t == 0. and abs(out) < .01, "unexpected initial state")
        else:
            dt = t - prior[0]
            check(0. < dt <= max_step, "non-monotone or incomplete data")
            if t90 is None and out >= 2.97:
                t90 = prior[0] + (2.97 - prior[2]) / (out - prior[2]) * dt
            if t > .00045:
                for win in windows.values():
                    if win.start < t and prior[0] < win.end:
                        win.add(prior, row)
            if t >= .0005:
                jump = jumps["release" if t < .00062 else "reapply"]
                jump["min_v"] = min(jump["min_v"], out)
                jump["max_v"] = max(jump["max_v"], out)
        peak, peak_i = max(peak, out), max(peak_i, current)
        if t >= 5e-6 * len(trace) - 1e-15:
            trace.append([t, vin, out, pg])
        prior = row
    check(prior and abs(prior[0] - STOP) < 1e-14, "transient did not reach stop time")
    stats = {key: win.result() for key, win in windows.items()}
    if not pg_modeled:
        # The generic controller has no PG output. Its pull-up follows VOUT.
        for row in stats.values():
            del row["criteria"]["power_good"]
            del row["min_pg_v"]
        trace = [row[:3] for row in trace]
    criteria = dict(started=t90 is not None and .0001 < t90 < .00045,
                    output_peak=peak <= 3.3 * 1.05,
                    load_step_min=min(j["min_v"] for j in jumps.values()) >= 3.3 * .95,
                    load_changed=stats["lighter"]["mean_load_a"] < .17 and
                    min(stats[k]["mean_load_a"] for k in ("nominal", "restored")) > .28,
                    windows=all(all(w["criteria"].values()) for w in stats.values()))
    return dict(status="PASS" if all(criteria.values()) else "FAIL", criteria=criteria,
                samples=n, t90_s=t90, peak_v=peak, peak_inductor_a=peak_i,
                windows=stats, load_transients=jumps, columns=["time_s", "vin_v", "vout_v"] + (["vpg_v"] if pg_modeled else []),
                preview=trace)


def summarize(inputs, library, hashes, netlist, raw):
    with raw.open("rb") as stream:
        result = analyze(records(stream))
    check(hashes == {k: digest(p) for k, p in inputs.items()}, "inputs changed during experiment")
    manifest, template = application(library)
    return dict(format="circuitcraft.external-startup/1", scope="external_reference_only",
                solver="ngspice-47", native_circuitcraft="NOT_TESTED",
                library_revision=manifest["revision"], library_sha256=manifest["sha256"],
                application_id=template["id"], application_revision=template["revision"],
                input_sha256=hashes, deck_sha256=hashlib.sha256(netlist).hexdigest(),
                raw_sha256=digest(raw), supply_v=5., ramp_s=.0001, nominal_load_ohm=11,
                release_a=.15, release_ramp_s=[.0005, .000502], reapply_ramp_s=[.00062, .000622],
                external_reference=result)


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    for option in ("library", "sdk", "ti-model", "ngspice", "result"):
        ap.add_argument("--" + option, type=Path, required=True)
    args = ap.parse_args()
    for key in ("library", "sdk", "ti_model", "ngspice"):
        setattr(args, key, getattr(args, key).resolve(strict=True))
    check(args.library not in args.result.resolve().parents and not args.result.exists()
          and args.result.parent.is_dir(), "use a new result path outside the library")
    release = args.library / "release"
    inputs = dict(sdk=args.sdk, ngspice=args.ngspice, vendor=args.ti_model,
                  catalog=release / "catalog.json", manifest=release / "manifest.json",
                  applications=release / "applications.json")
    vendor = vendor_bytes(args.ti_model)
    hashes = {key: digest(p) for key, p in inputs.items()}
    check(hashes["vendor"] == VENDOR_SHA, "unexpected vendor file")
    with tempfile.TemporaryDirectory(prefix="circuitcraft-external-") as temp:
        directory = Path(temp).resolve()
        netlist = make_deck(args.library, args.sdk, directory)
        (directory / "vendor.lib").write_bytes(vendor)
        raw = run_solver(args.ngspice, directory, netlist)
        report = summarize(inputs, args.library, hashes, netlist, raw)
    with args.result.open("x", encoding="utf-8") as stream:
        json.dump(report, stream, ensure_ascii=False, allow_nan=False, indent=2)
        stream.write("\n")
    result = report["external_reference"]
    print(result["status"], "external reference only", result["samples"], "points")
    check(result["status"] == "PASS", "startup benchmark failed")


if __name__ == "__main__":
    main()
