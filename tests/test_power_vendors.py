"""Synthetic fixtures for the power batch. No library or vendor files required."""
from copy import deepcopy
from dataclasses import replace
from hashlib import sha256
from io import BytesIO
import json
import math
from pathlib import Path
import struct
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))

import check_power_vendors as batch
from power_cases import CASES, MissingModel, fixtures, numbered, vendor_bytes, verify_template
import power_metrics as metrics


def fixture(key):
    case = CASES[key]
    chip = dict(part_id="C1", mpn=case.mpn, revision="r1", pin_names=numbered(case.pin_names),
                pin_pads={i: [i] for i in case.order}, symbol_sha256="symbol", land_sha256="land")
    chip["pin_pads"]["4"] = ["4"]
    data = dict(kind="spice", entry_point=case.chip + "_TRANS", file_sha256=case.model_sha256,
                ports=[dict(name=n, symbol_pin=i) for n, i in zip(case.ports.split(), case.order)])
    descriptor = dict(chip, format="craft.model/1", part_revision="r1", basis="vendor", data=data)
    catalog = {"C1": dict(part=chip)}
    parts = [dict(ref="U1", part_id="C1", mpn=case.mpn, pins=numbered(case.nets))]
    nets = {"in": "VIN", "out": "VOUT", "sw": "SW", "fb": "FB", "pg": "PG", "0": "GND"}
    for k, component in enumerate(case.passives, 2):
        name, a, b, value = component.split()
        pid = "C" + str(k)
        parts.append(dict(ref=name, part_id=pid, mpn=name, pins={"1": nets[a], "2": nets[b]}))
        catalog[pid] = dict(part=dict(part_id=pid, mpn=name, pin_names=numbered("1 2"),
                                      pin_pads={"1": ["1"], "2": ["2"]}),
                            nominal=dict(basis="nominal", part_id=pid, symbol_pins=["1", "2"],
                                         element=name[0], value_si=float(value[:-1]) *
                                         (1e3 if value.endswith("k") else 1e-6)))
    ratings = {"vin": case.vin, "iout": case.load_ma / 1000}
    if key != "switch":
        ratings["vout"] = case.vout
    inputs = {n: dict(default=x, min=x, max=x, unit="A" if n == "iout" else "V") for n, x in ratings.items()}
    ports = ["GND", "VIN", "VOUT", {"ldo": "EN", "switch": "ON", "buck": "PG"}[key]]
    return case, dict(format="pcbcraft.application/1", revision=1, state="reviewed", inputs=inputs,
                      parts=parts, ports=ports), descriptor, catalog


def signal(case):
    for k in range(case.count):
        t = k * case.step_ns * 1e-9
        us = t * 1e6
        vin = case.vin * min(1., us / 100.)
        enable = 3.3 * max(0., min(1., (us - 150.) / 2, (case.disable_us + 2 - us) / 2))
        out = case.vout if 200 <= us < case.disable_us + 2 else 0.
        fraction = .5 if case.release_us <= us < case.restore_us else 1.
        yield (t, vin, out, enable, -case.load_ma * fraction / 1000 if out else 0.)


class Fixtures(unittest.TestCase):
    def test_external_and_staged_model_must_have_identical_bytes(self):
        raw = b".subckt DEMO_TRANS A B\r\n+ C D\r\n.ends\r\n"
        case = replace(CASES["ldo"], chip="DEMO", ports="A B C D", model_sha256=sha256(raw).hexdigest())
        with tempfile.TemporaryDirectory() as work:
            root = Path(work).resolve()
            with self.assertRaises(MissingModel):
                vendor_bytes(root, case, len(raw))
            (root / "spice").mkdir()
            staged = root / "spice" / (case.model_sha256 + ".cir")
            staged.write_bytes(raw)
            self.assertEqual(vendor_bytes(root, case, len(raw)), raw)
            (root / "DEMO_TRANS.lib").write_bytes(raw.replace(b"C D", b"D C"))
            with self.assertRaises(ValueError):
                vendor_bytes(root, case, len(raw))
            (root / "DEMO_TRANS.lib").write_bytes(raw)
            with self.assertRaises(ValueError):
                vendor_bytes(root, replace(case, ports="A B D C"), len(raw))

    def test_port_order_and_nc(self):
        for key, expected in (("switch", "0 en out in out"), ("ldo", "en 0 in out nc"),
                              ("buck", "in in 0 0 0 pg fb out sw")):
            case, template, descriptor, catalog = fixture(key)
            ports = verify_template(case, template, descriptor, catalog.get)
            self.assertEqual(ports, expected)
            oracle, request = fixtures(case, ports, b"* comment\r\n")
            self.assertIn(".include vendor.lib", oracle.decode())
            self.assertNotIn(".include", request["netlist"])
            self.assertIn(f"XU1 {expected} {case.chip}_TRANS", request["netlist"])

    def test_swapped_pin_open_qod_and_bad_identity(self):
        case, t, d, catalog = fixture("switch")
        for change in (lambda t, d: t["parts"][0]["pins"].update({"5": None}),
                       lambda t, d: t["parts"][0]["pins"].update({"4": "GND"}),
                       lambda t, d: t["ports"].remove("ON"),
                       lambda t, d: t["inputs"]["vin"].update(max=2),
                       lambda t, d: t["inputs"]["iout"].update(min=math.nan),
                       lambda t, d: t["parts"].append(t["parts"][1]),
                       lambda t, d: d["data"]["ports"].reverse(),
                       lambda t, d: d.update(land_sha256="stale")):
            app, desc = deepcopy(t), deepcopy(d)
            change(app, desc)
            with self.assertRaises(ValueError):
                verify_template(case, app, desc, catalog.get)

    def test_feedback_and_passive_identity(self):
        case, t, d, catalog = fixture("buck")
        t["parts"][0]["pins"]["5"] = "VOUT"
        with self.assertRaises(ValueError):
            verify_template(case, t, d, catalog.get)
        case, t, d, catalog = fixture("ldo")
        catalog["C2"]["nominal"]["value_si"] *= 2
        with self.assertRaises(ValueError):
            verify_template(case, t, d, catalog.get)


class Waveforms(unittest.TestCase):
    def test_single_sample_dropout_cannot_hide_in_mean(self):
        case = CASES["ldo"]
        rows = list(signal(case))
        self.assertEqual(metrics.analyze(case, rows, uniform=True)["status"], "PASS")
        t, vin, _, en, i = rows[8500]
        rows[8500] = (t, vin, 0., en, i)
        result = metrics.analyze(case, rows, uniform=True)
        criteria = result["windows"]["nominal"]["criteria"]
        self.assertTrue(criteria["regulated"])
        self.assertFalse(criteria["extrema"])
        self.assertEqual(result["status"], "FAIL")

    def test_off_load_and_incomplete_data(self):
        case = CASES["ldo"]
        rows = list(signal(case))
        with self.assertRaises(ValueError):
            metrics.analyze(case, rows[:-1])
        with self.assertRaises(ValueError):
            metrics.analyze(case, rows[:9] + rows[11:])
        with self.assertRaises(ValueError):
            metrics.analyze(case, [rows[0], (1e-7, math.nan, 0., 0., 0.)])
        with self.assertRaises(ValueError):
            metrics.analyze(case, [rows[0], (1e-7, 0.0043, 0., 1., 0.)])
        rows[-1] = (*rows[-1][:2], 1., 0., 0.)
        self.assertFalse(metrics.analyze(case, rows)["criteria"]["discharged"])
        unpowered = [(*row[:-1], 0.) for row in rows]
        self.assertFalse(metrics.analyze(case, unpowered)["criteria"]["windows"])

    def test_grid_interpolates_without_phase_shift(self):
        case = replace(CASES["ldo"], stop_us=1)
        grid = metrics.OutputGrid(case)
        points = [(0., 0., 0.), (5e-8, 0., .05), (3.2e-7, 0., .32), (1e-6, 0., 1.)]
        self.assertEqual(list(grid.capture(points)), points)
        self.assertLess(grid.difference([i / 10 for i in range(11)])["max_abs_v"], 1e-13)
        with self.assertRaises(ValueError):
            grid.difference([0.])
        with self.assertRaises(ValueError):
            list(metrics.OutputGrid(case).capture(points[:-1]))

    def test_grid_spike_and_drift_are_independent_checks(self):
        case = CASES["ldo"]
        good = metrics.analyze(case, signal(case))
        for key, maximum, rms in [("grid_peak_fraction", .04, .001), ("grid_rms_fraction", .01, .004)]:
            grid = dict(samples=case.count, max_abs_v=maximum, rms_v=rms)
            outcome = metrics.compare(case, good, good, grid)
            self.assertFalse(outcome["criteria"][key])
            self.assertEqual(outcome["status"], "FAIL")

    def test_reference_rejects_partial_data_and_extra_plots(self):
        case = replace(CASES["ldo"], stop_us=1)
        header = ("Plotname: Transient Analysis\nFlags: real\nNo. Variables: 5\nNo. Points: 11\n"
                  "Variables:\n0 time\n1 v(in)\n2 v(out)\n3 v(en)\n4 i(v1)\nBinary:\n").encode()
        raw = header + struct.pack("=5d", 0, 0, 0, 0, 0) * case.count
        self.assertEqual(len(list(metrics.reference_rows(BytesIO(raw), case))), case.count)
        for wrong in [raw[:-1], raw + raw, raw.replace(b"v(en)", b"v(sw)")]:
            with self.assertRaises(ValueError):
                list(metrics.reference_rows(BytesIO(wrong), case))


class Evidence(unittest.TestCase):
    def test_corrupt_or_extra_artifacts_and_changed_request(self):
        with tempfile.TemporaryDirectory() as folder:
            p = Path(folder).resolve()
            (p / "ldo").mkdir()
            hashes = {k: "0"*64 for k in ("native.json", "fine.json", "reference.raw")}
            receipt = dict(artifacts=hashes, identity={"rev": 1}, ngspice_sha256="f"*64)
            path = p / "ldo/identity.json"
            path.write_text(json.dumps(receipt))
            self.assertEqual(batch.read_evidence(p, "ldo", {"rev": 1})[1], hashes)
            with self.assertRaises(ValueError):
                batch.read_evidence(p, "ldo", {"rev": 2})
            for field in ["extra", "reference.raw"]:
                wrong = deepcopy(receipt)
                wrong["artifacts"][field] = "wrong"
                path.write_text(json.dumps(wrong))
                with self.assertRaises(ValueError):
                    batch.read_evidence(p, "ldo", {"rev": 1})
            waveform = p / "ldo/fine.json"
            waveform.write_text("{}")
            with self.assertRaises(ValueError):
                batch.verify_artifact(waveform, hashes)

    def test_coverage_never_counts_preflight_or_duplicate(self):
        coverage = dict(pin={}, applications_sha256="a", items=[dict(id="app", revision=1, main_part_id="C1")])
        good = dict(status="PASS", identity=dict(application="app", revision=1, main_part_id="C1",
                                                pin={}, applications_sha256="a"))
        result = batch.summarize(coverage, dict(ldo=good, buck=dict(status="PREFLIGHT_ONLY")))
        self.assertEqual(result["full_circuit_verified"], 1)
        with self.assertRaises(ValueError):
            batch.summarize(coverage, dict(ldo=good, switch=good))
        good["identity"]["revision"] = 2
        with self.assertRaises(ValueError):
            batch.summarize(coverage, dict(ldo=good))


if __name__ == "__main__":
    unittest.main()
