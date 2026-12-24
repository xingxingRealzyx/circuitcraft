"""Small negative checks for the route audit, without relying on a local parts library."""

import copy
import json
import tempfile
import unittest
from pathlib import Path

if __package__:
    from . import check_routes as audit
else:
    import check_routes as audit


class RouteChecks(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.folder = Path(self.temp.name)
        self.conn = {
            "complete": True,
            "fully_connected": True,
            "limitations": [],
            "unconnected_count": 0,
            "nets": [{"name": "A", "component_count": 1, "unconnected_count": 0}],
            "airwires": [],
            "revision": 7,
            "document_id": "A",
        }
        self.drc = {
            "revision": 7,
            "document_id": "A",
            "engine": "pcbcraft",
            "valid": True,
            "unconnected_count": 0,
            "diagnostics": [],
        }

    def report(self, active=True):
        (self.folder / "connectivity.json").write_text(json.dumps(self.conn))
        (self.folder / "drc.json").write_text(json.dumps(self.drc))
        return audit.reports(
            self.folder,
            {"revision": 7},
            {},
            {"A": {"U1-1", "U2-1"}},
            {"A"} if active else set(),
            {"pcb_sha256": "abc"},
        )

    def test_stale_or_missing(self):
        self.assertEqual(self.report(), ({"A"}, []))
        with self.assertRaisesRegex(ValueError, "no copper"):
            self.report(False)
        self.conn["nets"] = []
        with self.assertRaisesRegex(ValueError, "missing"):
            self.report()
        self.conn["revision"] = 8
        with self.assertRaisesRegex(ValueError, "stale"):
            self.report()

    def test_diagnostics(self):
        self.drc["diagnostics"] = [{"code": "VIA_LOOP", "severity": "warning", "net": "A"}]
        self.assertEqual(self.report()[1][0][:3], ("A", "VIA_LOOP", "warning"))
        self.drc["diagnostics"][0]["severity"] = "error"
        with self.assertRaisesRegex(ValueError, "DRC status"):
            self.report()
        self.drc["valid"] = False
        self.assertEqual(self.report()[1][0][2], "error")
        self.conn["nets"][0]["component_count"] = 2
        with self.assertRaisesRegex(ValueError, "open count"):
            self.report()

    def test_ledger_and_extra_layers(self):
        data = {
            "board_thickness_nm": 1600000,
            "source_sheet": "s",
            "design_id": "p",
            "rules": {"clearance": 150000},
            "models": {},
            "objects": [
                {
                    "type": "outline",
                    "id": "O",
                    "points": [[x, y] for x in (0, 100000000) for y in (0, 100000000)],
                }
            ],
            "layers": [
                {"name": n, "z_nm": i * 100000}
                for i, n in enumerate(("F.Cu", "In1.Cu", "In2.Cu", "B.Cu"))
            ],
        }
        for i, layer in enumerate(data["layers"]):
            data["objects"] += [
                {"type": "pad", "id": str(i), "mount": "np_thru_hole"},
                {
                    "type": "keepout",
                    "layer": layer["name"],
                    "id": "k" + str(i),
                    "points": [[0, 0], [1, 1]],
                },
            ]
        changed = copy.deepcopy(data)
        changed["layers"].insert(2, {"name": "In3.Cu", "z_nm": 150000})
        with self.assertRaisesRegex(ValueError, "reduced mounting"):
            audit.verify_fixed(data, changed)
        changed["objects"].append(dict(changed["objects"][-1], layer="In3.Cu", id="k4"))
        self.assertEqual(len(audit.verify_fixed(data, changed)), 5)
        with self.assertRaisesRegex(ValueError, "four-layer"):
            audit.verify_fixed(data, changed, four=True)
        changed["rules"]["clearance"] = 100000
        with self.assertRaisesRegex(ValueError, "rules"):
            audit.verify_fixed(data, changed)

    def test_numeric_board_order(self):
        cards = [{"id": f"B{i:02}"} for i in range(1, 139)]
        ids = audit.board_ids(cards)
        self.assertEqual(ids[98:100], ["B99", "B100"])
        with self.assertRaisesRegex(ValueError, "nonconsecutive"):
            audit.board_ids(sorted(cards, key=lambda c: c["id"]))
        with self.assertRaisesRegex(ValueError, "nonconsecutive"):
            audit.board_ids(cards[:99] + cards[100:])

    def test_legacy_minimum_is_not_four_layer_signal_width(self):
        data = {
            "rules": audit.native.RULES,
            "objects": [
                dict(type="track", net="X", layer="F.Cu", width=150000, x=0, y=0, x2=1000000, y2=0)
            ],
        }
        self.assertEqual(audit.copper(data, {"F.Cu"}, {"X"})[1]["length_mm"], 1)
        with self.assertRaisesRegex(ValueError, "reduced track width"):
            audit.copper(data, {"F.Cu"}, {"X"}, four=True)

    def test_independent_ground_coverage(self):
        def plane(name, net, coverage, contacts):
            return dict(
                layer=name,
                net=net,
                coverage=coverage,
                same_net_vias=contacts,
                contacted_vias=contacts,
                component_count=1,
                all_vias_contacted=True,
            )

        planes = [
            plane("In1.Cu", "GND", 0.91, 7),
            plane("In2.Cu", "VCC", 0.92, 4),
            plane("F.Cu", "GND", 0.43, 7),
            plane("B.Cu", "GND", 0.68, 7),
        ]
        self.conn["nets"] = [
            dict(name=n, component_count=1, unconnected_count=0) for n in ("VCC", "GND")
        ]
        for name, report in (
            ("summary", dict(planes=planes, power_vias_ok=True)),
            ("connectivity", self.conn),
            ("drc", self.drc),
        ):
            (self.folder / (name + ".json")).write_text(json.dumps(report))
        record = {}
        audit.reports(
            self.folder, {"revision": 7}, {}, {"GND": {"J1-1"}, "VCC": {"J1-2"}}, set(), record
        )
        self.assertEqual(record["plane_coverage"], {"GND": 0.91, "VCC": 0.92})
        self.assertEqual(record["outer_plane_coverage"], {"F.Cu": 0.43, "B.Cu": 0.68})
        self.assertEqual(record["power_vias_contacted"], 11)
        self.assertEqual(record["outer_contacts_made"], 14)

    def test_led_open_branch(self):
        nets = {
            "OUT": {"U1-4", "RL1-1"},
            "ANODE": {"RL1-2", "LED1-1"},
            "GND": {"LED1-2", "U1-7"},
            "VCC": {"U1-14"},
        }
        lamps = {
            "OUT": {
                "output": "OUT",
                "resistor": "RL1",
                "diode": "LED1",
                "driver_pin": "U1.4",
                "anode": "ANODE",
            }
        }
        self.assertTrue(audit.channels(nets, set(nets), lamps, "B01")[0]["joined"])
        self.assertFalse(audit.channels(nets, {"OUT", "VCC", "GND"}, lamps, "B01")[0]["joined"])
        nets["ANODE"].remove("RL1-2")
        with self.assertRaisesRegex(ValueError, "LED chain"):
            audit.channels(nets, set(nets), lamps, "B01")


if __name__ == "__main__":
    unittest.main()
