"""Check the board adapter without private board files or component data."""
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import check_development_board as audit


def fixture():
    links = {p: net for net, pins in {**audit.ENDPOINTS, **audit.RAILS}.items() for p in pins.split()}
    refs = {key.split(".")[0] for key in links}
    parts = {r: dict(part_id=r, pin_names={}) for r in refs}
    for key, name in audit.INPUTS.items():
        ref, pin = key.split(".")
        parts[ref]["pin_names"][pin] = name
    nominal = {r: dict(element=r[0], part_id=r, unit="Ω" if r.startswith("R") else "F",
                       symbol_pins=["1", "2"], basis="nominal", value_si=1.0)
               for r in refs if r[0] in "RC"}
    return links, parts, refs, nominal


class BoardTests(unittest.TestCase):
    def test_passive_inputs_are_bound(self):
        self.assertEqual(len(audit.selection(*fixture())), 11)
        for change in [lambda a: a[0].update({"U9.1": "RESET"}),
                       lambda a: a[0].update({"R12.1": "GND"}),
                       lambda a: a[2].remove("C55"),
                       lambda a: a[1]["U2"]["pin_names"].update({"4": "GPIO"}),
                       lambda a: a[3]["C52"].update(part_id="C3"),
                       lambda a: a[3]["C52"].update(value_si=float("nan")),
                       lambda a: a[3]["R13"].update(symbol_pins=["2", "1"])]:
            data = fixture()
            change(data)
            with self.assertRaises(ValueError):
                audit.selection(*data)

    @patch.object(audit, "TESTPOINTS", {"TP": "EN"})
    def test_single_pin_to_testpoint_and_unconnected_land(self):
        symbols = {"U": dict(id="sym")}
        fp = {"fp": dict(name="U")}
        parts = {"U": dict(pin_names={"A": "IN", "B": "OUT"},
                           pin_pads={"A": ["1", "2"], "B": ["3"]})}
        pads = [dict(type="pad", parent="fp", land_id=n, net="EN" if n != "3" else "")
                for n in ("1", "2", "3")]
        pads.append(dict(type="pad", name="TP", net="EN"))
        nets = [dict(name=net, pins=[dict(reference="U", pin=pin, name=name, object_id="sym")])
                for net, pin, name in [("EN", "A", "IN"), ("NC", "B", "OUT")]]
        args = dict(objects=pads, nets=nets), symbols, fp, parts
        links, info = audit.topology(*args)
        self.assertEqual(links, {"U.A": "EN", "U.B": "NC"})
        self.assertEqual(info["assigned_pads"], 3)
        for i, net in enumerate(["NC", "", "EN", "NC"]):
            old = pads[i]["net"]
            pads[i]["net"] = net
            with self.assertRaises(ValueError):
                audit.topology(*args)
            pads[i]["net"] = old
        nets[0]["pins"][0]["object_id"] = "other"
        with self.assertRaises(ValueError):
            audit.topology(*args)

    def test_analytic_ramp_delay(self):
        self.assertAlmostEqual(audit.crossing(1e4, 1e-6, 1e-4), .01391298528, places=9)
        with self.assertRaises(ValueError):
            audit.crossing(1., 1e-6, 1e-4)
