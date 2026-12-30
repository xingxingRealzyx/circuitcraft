"""Synthetic fixtures for the power batch. No library or vendor files required."""
from copy import deepcopy
import csv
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
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))

import check_power_vendors as batch
from power_cases import CASES, MissingModel, fixtures, numbered, vendor_bytes, verify_template
import power_metrics as metrics


def fixture(key):
    case = CASES[key]
    chip = dict(part_id="C1", mpn=case.mpn, revision="r1", pin_names=numbered(case.pin_names),
                pin_pads={i: [i] for i in numbered(case.pin_names)}, symbol_sha256="symbol", land_sha256="land")
    data = dict(kind="spice", entry_point=case.chip + "_TRANS", file_sha256=case.model_sha256,
                ports=[dict(name=n, symbol_pin=i) for n, i in zip(case.ports.split(), case.order)])
    descriptor = dict(chip, format="craft.model/1", part_revision="r1", basis="vendor", data=data)
    catalog = {"C1": dict(part=chip)}
    parts = [dict(ref="U1", part_id="C1", mpn=case.mpn, pins=numbered(case.nets))]
    nets = {"in": "VIN", "out": "VOUT", "sw": "SW", "fb": "FB", "pg": "PG", "0": "GND", "bias": "VBIAS"}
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
    if key not in ("switch", "slew", "bias"):
        ratings["vout"] = case.vout
    inputs = {n: dict(default=x, min=x, max=x, unit="A" if n == "iout" else "V") for n, x in ratings.items()}
    extra = {"buck": ["PG"], "switch": ["ON"], "slew": ["ON"], "bias": ["ON", "VBIAS"], "always": []}
    ports = ["GND", "VIN", "VOUT"] + extra.get(key, ["EN"])
    return case, dict(format="pcbcraft.application/1", revision=1, state="reviewed", inputs=inputs,
                      parts=parts, ports=ports), descriptor, catalog


def signal(case):
    for k in range(case.count):
        t = k * case.step_ns * 1e-9
        us = t * 1e6
        vin = case.vin * min(1., us / 100.)
        enable = 3.3 * max(0., min(1., (us - 150.) / 2, (case.disable_us + 2 - us) / 2))
        out = case.vout if 200 <= us and (not case.disable_us or us < case.disable_us + 2) else 0.
        fraction = .5 if case.release_us <= us < case.restore_us else 1.
        controls = [enable] if case.disable_us else []
        if case.vbias:
            controls.append(case.vbias * min(1., us / 100))
        yield (t, vin, out, *controls, -case.load_ma * fraction / 1000 if out else 0.)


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

    def test_unconnected_pins_dual_rail_and_repeatable_reference(self):
        expected = dict(ldo18="en 0 in out nc", ldo28="en 0 in out nc", always="in 0 nc3 out nc4",
                        slew="in en nc out out 0", bias="nc en in in out out bias 0")
        for key, pins in expected.items():
            with self.subTest(key=key):
                case, template, descriptor, catalog = fixture(key)
                self.assertEqual(verify_template(case, template, descriptor, catalog.get), pins)
                deck, request = fixtures(case, pins, b"* demo")
                fine, other = fixtures(case, pins, b"* demo", reference="reference_fine")
                self.assertEqual(request, other)
                self.assertIn(b".options method=gear reltol=0.001 klu", deck)
                self.assertIn(b" 0 10n\n.end", deck)
                self.assertEqual(deck.replace(b" 0 10n\n.end", b" 0 5n\n.end"), fine)
                self.assertEqual("Ven en " in request["netlist"], key != "always")
                self.assertEqual("Vbias bias 0 PWL(0 0 100u 5)" in request["netlist"], key == "bias")
        self.assertNotEqual(CASES["ldo18"].model_sha256, CASES["ldo28"].model_sha256)
        self.assertNotEqual(CASES["ldo18"].vout, CASES["ldo28"].vout)

    def test_bias_pad_and_control_connections(self):
        for key, pin, wrong in (("bias", "1", None), ("bias", "2", None), ("bias", "8", "GND"),
                                ("bias", "9", None), ("bias", "4", "VIN"), ("always", "3", "VIN"),
                                ("slew", "4", "GND"), ("slew", "5", None)):
            with self.subTest(key=key, pin=pin):
                case, template, desc, catalog = fixture(key)
                template["parts"][0]["pins"][pin] = wrong
                with self.assertRaises(ValueError):
                    verify_template(case, template, desc, catalog.get)
        case, template, desc, catalog = fixture("bias")
        template["parts"][-1]["pins"]["1"] = "VIN"
        with self.assertRaises(ValueError):
            verify_template(case, template, desc, catalog.get)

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
    def test_always_on_and_bias_supply(self):
        case = CASES["always"]
        result = metrics.analyze(case, signal(case), uniform=True)
        self.assertEqual(result["status"], "PASS")
        self.assertNotIn("discharged", result["criteria"])
        self.assertEqual(result["current_quantity"], "-I(V1)")
        case = CASES["bias"]
        rows = list(signal(case))
        self.assertEqual(metrics.analyze(case, rows, uniform=True)["status"], "PASS")
        rows[650] = (*rows[650][:4], rows[650][1], rows[650][-1])
        with self.assertRaisesRegex(ValueError, "bias ramp"):
            metrics.analyze(case, rows)

    def test_both_external_steps_required_and_compared(self):
        case = CASES["ldo18"]
        for step in [10, 5]:
            with self.assertRaisesRegex(ValueError, "missing data"):
                metrics.analyze(case, signal(case), reference_step_ns=step)
        rows = list(signal(case))
        result = metrics.analyze(case, rows)
        samples = [row[2] for row in rows]
        grids = {name: metrics.OutputGrid(case) for name in ("native", "fine", *case.references)}
        results = dict.fromkeys(grids, result)
        for grid in grids.values():
            grid.values = samples.copy()
        passed = batch.compare_runs(case, results, grids)
        self.assertEqual(passed["status"], "PASS")
        self.assertEqual(len(passed["comparisons"]), 6)
        # Each oracle is within 1% of native, but they disagree by over 1%.
        grids["reference"].values[3000] += .012
        grids["reference_fine"].values[3000] -= .012
        failed = batch.compare_runs(case, results, grids)
        self.assertEqual(failed["status"], "FAIL")
        self.assertEqual([k for k, v in failed["comparisons"].items() if v["status"] == "FAIL"],
                         ["reference_fine_vs_reference"])

    def test_klu_request_requires_positive_solver_confirmation(self):
        from types import SimpleNamespace
        version = SimpleNamespace(stdout=b"ngspice-47 ", stderr=b"")
        run = SimpleNamespace(stdout=b"Compatibility modes selected: ps a", stderr=b"", returncode=0)
        with tempfile.TemporaryDirectory() as work, patch.object(batch.ref.subprocess, "run",
                                                               side_effect=[version, run]):
            with self.assertRaisesRegex(ValueError, "KLU"):
                batch.ref.run_solver("ngspice", Path(work), b"title\n.options method=gear klu\n.end")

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
    def test_csv_does_not_confuse_branches_candidates_and_verified_applications(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "templates.csv"
            shape = dict(revision=1, main_part_id="C2", category="USB, switch", banks=[1, 2],
                         divider=None, selection_required=[], jumper_refs=[], main_model_status="missing_models")
            keys = ["bias", "ldo18", "always", "slew"]
            coverage = dict(items=[dict(shape, id=k, main_mpn=CASES[k].mpn) for k in keys])
            coverage["items"].append(dict(shape, id="other", main_mpn=" =UNTRUSTED", banks=[]))
            cases = dict(bias=dict(status="PASS", source="reused_waveforms"), ldo18=dict(status="MISSING_MODEL"),
                         always=dict(status="PREFLIGHT_ONLY"), slew=dict(status="ERROR"))
            with self.assertRaisesRegex(ValueError, "not verified"):
                batch.write_coverage(path, coverage, cases, {}, replay=False)
            batch.write_coverage(path, coverage, cases, {"bias": "bias"}, replay=False)
            with path.open(encoding="utf-8-sig", newline="") as f:
                rows = list(csv.DictReader(f))
            self.assertEqual([r["full_circuit"] for r in rows],
                             ["PASS", "MISSING_MODEL", "PREFLIGHT_ONLY", "ERROR", "NOT_SELECTED"])
            self.assertEqual(rows[0]["source"], "reused_waveforms")
            self.assertEqual(rows[0]["released_main_model"], "missing_models")
            self.assertEqual(rows[1]["isolated_passives"], "PASS")
            self.assertEqual(rows[-1]["isolated_passives"], "SKIPPED")
            self.assertEqual(rows[-1]["mpn"], "' =UNTRUSTED")
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)

    def test_second_batch_requires_the_refined_reference_receipt(self):
        with tempfile.TemporaryDirectory() as folder:
            p = Path(folder).resolve()
            (p / "bias").mkdir()
            hashes = {k: "0"*64 for k in ("native.json", "fine.json", "reference.raw")}
            receipt = dict(artifacts=hashes, identity={"rev": 1}, ngspice_sha256="f"*64)
            path = p / "bias/identity.json"
            path.write_text(json.dumps(receipt))
            with self.assertRaisesRegex(ValueError, "evidence receipt"):
                batch.read_evidence(p, "bias", {"rev": 1})
            hashes["reference_fine.raw"] = "a"*64
            path.write_text(json.dumps(receipt))
            self.assertEqual(batch.read_evidence(p, "bias", {"rev": 1})[1], hashes)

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
