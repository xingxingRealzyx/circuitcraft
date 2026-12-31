"""Offline tests for R30 engineering fixtures, without library or vendor bytes."""
from copy import deepcopy
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import check_power_catalog as audit
import power_catalog as model


def fixture():
    rows = {}
    parts = []

    def add(ref, pins, value=None):
        kind = ref[0]
        pid = "C"+str(len(parts)+1)
        nets = {str(i+1): net for i, net in enumerate(pins)}
        names = {k: k for k in nets}
        if kind == "D":
            names = {"1": "K", "2": "A"}
        p = dict(part_id=pid, mpn="part"+pid, revision="r1", symbol_kind=model.KINDS[kind],
                 category="集成电路/电源管理/降压转换器", pin_names=names, pin_pads={k: [k] for k in nets},
                 symbol_sha256="a"*64, land_sha256="b"*64)
        rows[pid] = dict(pin=model.PIN, entries=[], part=p,
                         nominal=dict(part_id=pid, symbol_pins=["1", "2"], value_si=value,
                                      element="jumper" if value == 0 else kind, basis="nominal"))
        parts.append(dict(ref=ref, part_id=pid, mpn=p["mpn"], pins=nets))

    add("U1", ["VIN", "SW", "FB", "GND", None, "EN"])
    add("C1", ["VIN", "GND"], 10e-6)
    add("C2", ["VOUT", "GND"], 22e-6)
    add("L1", ["SW", "VOUT"], 2.2e-6)
    add("R1", ["VOUT", "DIV"], 0.)
    add("R2", ["DIV", "FB"], 100000.)
    add("R3", ["FB", "GND"], 100000.)
    add("D1", ["SW", "GND"])
    t = dict(id="buck", revision=1, format="pcbcraft.application/1", state="reviewed",
             inputs={k: {"default": v} for k, v in dict(vin=5., vout=1.2, iout=.1).items()},
             equations=[dict(key="vset", expr="0.6*(1+100000/100000)")],
             ports=["VIN", "VOUT", "EN", "GND"], parts=parts)
    return dict(id="buck", part_id="C1", revision=1, template=t), rows


class Wiring(unittest.TestCase):
    def test_closed_loop_with_explicit_zero_ohm_link(self):
        app, rows = fixture()
        case = model.bind(app, rows.get)
        req, external = model.decks(case)
        self.assertIn("Gd1 0 sw VALUE={(1-V(duty))*V(amps)}", req["netlist"])
        self.assertIn("VshortR1 vout div 0", req["netlist"])
        self.assertIn("V(soft)-V(fb)", req["netlist"])
        self.assertIn("L1 meter vout 2.2e-06", req["netlist"])
        self.assertIn("R2 div fb 100000", req["netlist"])
        self.assertIn("Gsource vin 0", req["netlist"])
        self.assertNotIn("Vout vout 0", req["netlist"])
        self.assertTrue(external.startswith(req["netlist"].split(".tran")[0].encode()))
        self.assertIsNone(case["parts"]["U1"]["pins"]["5"])

    def test_missing_review_wrong_sdk_reversed_or_dropped_parts(self):
        for scenario in ("review", "pin", "pad", "diode", "coil", "nominal", "port", "ref", "expression"):
            app, rows = fixture()
            t = app["template"]
            if scenario == "review":
                t["state"] = "draft"
            if scenario == "pin":
                rows["C1"]["pin"] = {}
            if scenario == "pad":
                rows["C1"]["part"]["pin_pads"]["1"] = ["2"]
            if scenario == "diode":
                t["parts"][-1]["pins"] = {"1": "GND", "2": "SW"}
            if scenario == "coil":
                t["parts"][3]["pins"]["2"] = "GND"
            if scenario == "nominal":
                rows["C2"]["nominal"]["value_si"] = float("nan")
            if scenario == "port":
                t["ports"].append("MISSING")
            if scenario == "ref":
                t["parts"].append(t["parts"][2])
            if scenario == "expression":
                t["equations"][0]["expr"] = "open('a')*(1+1)"
            with self.subTest(scenario=scenario), self.assertRaises(ValueError):
                model.bind(app, rows.get)

    def test_unique_selection_and_current_direction(self):
        r = dict(ref="R1", select=dict(target="rtop", tolerance=1e-6,
                                      choices=[dict(nominal=270000), dict(nominal=900000)]))
        self.assertEqual(model.select(r, "C82161", {"vout": 3.3})["nominal"], 900000)
        for v in (1.8, 3.3):
            if v == 3.3:
                r["select"]["choices"].append(dict(nominal=900000))
            with self.assertRaises(ValueError):
                model.select(r, "C82161", {"vout": v})
        case = dict(parts={"D1": {"pins": {"1": "VOUT", "2": "SW"}}})
        self.assertEqual(model.network(case), ["Gd1 sw vout VALUE={V(q)*V(amps)}"])

    def test_fast_current_edges(self):
        case = dict(kind="usb", stop_us=model.STOP_US, parameters=dict(
            vin=5, vout=5, iout=.2, limit_a=.6, line_test_v=4.6), parts={}, nets=["EN_N"], ports=["EN_N"])
        request, deck = model.decks(case)
        self.assertIn("Venable en_n 0 PWL(0 3.3 110u 3.3 120u 0)", request["netlist"])
        self.assertIn("Gstress vout", request["netlist"])
        self.assertIn("1-LIMIT((V(en_n)", request["netlist"])
        self.assertIn(b" 0 62.5n", deck)
        self.assertAlmostEqual(request["max_internal_step_s"], 125e-9)
        self.assertAlmostEqual(model.decks(case, True)[0]["max_internal_step_s"], 62.5e-9)


class Evidence(unittest.TestCase):
    def test_archive_is_optional_and_tampering_fails_closed(self):
        cases = [{"part_id": "C1"}]
        self.assertEqual(audit.archive(None, cases), {"C1": "NOT_PROVIDED"})
        with tempfile.TemporaryDirectory() as name:
            path = Path(name) / "templates.csv"
            path.write_bytes(b"C1,VENDOR_PASS")
            with self.assertRaisesRegex(ValueError, "hash mismatch"):
                audit.archive(path, cases)

    def test_function_requires_power_and_restored_load(self):
        app, rows = fixture()
        case = model.bind(app, rows.get)
        p = case["parameters"]
        data = dict(time=[i*1e-6 for i in range(4101)], vin=[5.]*4101, vout=[0.]+[1.2]*4100,
                    Vdrive=[0.]*4101, L1=[.1]*4101, fb=[.6]*4101, conductance=[p["iout"]/1.2]*4101)
        m = audit.measure(case, data)
        self.assertFalse(m["passed"])
        self.assertFalse(m["checks"]["nominal_source"])
        self.assertFalse(m["checks"]["half_stimulus"])
        self.assertFalse(m["checks"]["line_stimulus"])
        data["time"] = data["time"][:500]
        with self.assertRaisesRegex(ValueError, "window"):
            audit.measure(case, data)

    def test_mean_roundoff_and_bad_endpoint(self):
        self.assertTrue(audit.inside(dict(min=.6, max=.6, mean=.6000000000000001), .6, .01))
        self.assertFalse(audit.inside(dict(min=.5, max=.6, mean=.6), .6, .01))

    def test_missing_grid_false_check_and_outlier_cannot_pass(self):
        good = dict(check=dict(currents=["Vdrive"]), metrics=dict(passed=True, checks=dict(output=True)))
        runs = {k: deepcopy(good) for k in ("native", "fine", "reference")}
        diff = {k: {p: dict(rms=0., max_abs=0.) for p in ("vout", "Vdrive", "vdd", "cc1", "cc2")}
                for k in ("fine", "reference")}
        case = dict(scope="engineering", parameters=dict(vin=5., vout=1.2, iout=.1))
        self.assertEqual(audit.verdict(case, runs, diff), "ENGINEERING_PASS")
        self.assertEqual(audit.verdict(dict(scope="interface", kind="pd"), runs, diff), "INTERFACE_PASS")
        self.assertEqual(audit.verdict(case, runs, {}), "INCOMPLETE")
        diff["reference"]["Vdrive"]["max_abs"] = .02
        self.assertEqual(audit.verdict(case, runs, diff), "GRID_FAIL")
        diff["reference"]["Vdrive"]["max_abs"] = float("nan")
        self.assertEqual(audit.verdict(case, runs, diff), "GRID_FAIL")
        runs["native"]["metrics"]["checks"]["output"] = False
        self.assertEqual(audit.verdict(case, runs, diff), "FUNCTION_FAIL")


BINARY = Path(__file__).resolve().parents[1] / "target/release/circuitcraft"


@unittest.skipUnless(BINARY.is_file(), "build the release binary for the native fault injection")
class NativeFaultInjection(unittest.TestCase):
    def test_divider_and_disconnected_input_are_detected(self):
        app, rows = fixture()
        case = model.bind(app, rows.get)
        request, _ = model.decks(case)
        net = request["netlist"]
        scenarios = {
            "nominal": (net, None),
            "divider": (net.replace("R2 div fb 100000", "R2 div fb 150000"), "nominal_output"),
            "input": (net.replace("Gsource vin 0 VALUE={V(duty)*V(amps)}", "Rsource vin 0 1meg"),
                      "nominal_source"),
        }
        with tempfile.TemporaryDirectory() as tmp:
            for key, (deck, failed) in scenarios.items():
                with self.subTest(scenario=key):
                    data, _ = audit.solve(BINARY, dict(request, netlist=deck), Path(tmp)/(key+".json"),
                                          case["stop_us"], model.STEP_NS)
                    metrics = audit.measure(case, data)
                    self.assertEqual(metrics["passed"], failed is None)
                    if failed:
                        self.assertFalse(metrics["checks"][failed])


if __name__ == "__main__":
    unittest.main()
