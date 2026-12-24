"""Small, library-independent checks for TTL32 native board expansion."""

import copy
import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

if __package__:
    from . import pcbcraft
    from .pcbcraft import compare_nets, pinmap, turn
else:
    import pcbcraft
    from pcbcraft import compare_nets, pinmap, turn


class ConnectorTests(unittest.TestCase):
    @staticmethod
    def model(columns):
        pads = [
            {
                "mount": "smd",
                "number": str(2 * i + j + 1),
                "xy_mm": [(i - (columns - 1) / 2) * 1.27, y],
            }
            for i in range(columns)
            for j, y in enumerate((-1.949958, 1.949958))
        ]
        return {"part_id": "IDC", "mpn": "Header", "pads": pads[::-1]}

    def test_installed_xy_uses_pad_numbers_and_local_reflection(self):
        model = self.model(25)
        for side, rot, pin1, pin50 in [
            ("top", 90, (7.199958, 13.76), (3.300042, 44.24)),
            ("bottom", 90, (7.199958, 44.24), (3.300042, 13.76)),
            ("top", 270, (3.300042, 44.24), (7.199958, 13.76)),
            ("bottom", 270, (3.300042, 13.76), (7.199958, 44.24)),
        ]:
            xy = pcbcraft.connector_xy("IDC", 5.25, 29, side, rot, model=model)
            self.assertEqual((len(xy), xy[1], xy[50]), (50, pin1, pin50))
        for side, rot in [("wrong", 90), ("top", 45)]:
            with self.assertRaises(ValueError):
                pcbcraft.connector_xy("IDC", 5, 29, side, rot, model=model)
        model["pads"][0]["number"] = "2"
        with self.assertRaises(ValueError):
            pcbcraft.connector_xy("IDC", 5, 29, "top", 90, model=model)

    def test_idc_2xn_keeps_envelope_and_verifies_cable(self):
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.object(pcbcraft, "inspect_connector", return_value=self.model(2)),
        ):
            path = Path(tmp)
            boards = {f"B{i:02d}": {"parts": []} for i in range(1, 197)}
            (path / "placements.csv").write_text(
                "board,ref,model,part_id,side,x,y,rotation,edge,w,h\n"
                "B196,JX19601,Header,IDC,top,5.25,29,90,left,6.3,8\n"
            )
            rows = [
                "board,ref,pin,net,kind,mate_pin,x,y",
                "B196,JX19601,1,DATA,signal,1,7.199958,28.365",
                "B196,JX19601,2,GND,power,2,3.300042,28.365",
                "B196,JX19601,3,,spare,3,7.199958,29.635",
                "B196,JX19601,4,,spare,4,3.300042,29.635",
            ]
            pinout = path / "pinout.csv"
            pinout.write_text("\n".join(rows))
            parts = {}
            pcbcraft.add_connectors(path, boards, parts)
            place = boards["B196"]["parts"][0]
            self.assertEqual((place["w"], place["h"]), (6.3, 8.0))
            self.assertEqual(pinmap(parts["JX19601"]), {"1": "DATA", "2": "GND", "3": "", "4": ""})
            for bad in (
                rows[:-1],
                rows + [rows[-1]],
                rows[:-1] + [rows[-1].replace("spare,4", "spare,3")],
                rows[:-1] + [rows[-1].replace("3.300042", "3.302")],
            ):
                pinout.write_text("\n".join(bad))
                with self.assertRaises(ValueError):
                    pcbcraft.add_connectors(path, copy.deepcopy(boards), {})


class FrozenPlanTests(unittest.TestCase):
    def test_passive_breakout_and_layer_lock(self):
        def project_plan(argv, **kwargs):
            req = pcbcraft.read(Path(argv[argv.index("--params") + 1][1:]))
            plan = dict(req, exempt_layers={})
            canonical = json.dumps(plan, sort_keys=True, separators=(",", ":")).encode()
            pcbcraft.write(
                Path(argv[argv.index("--result") + 1]),
                {"plan": plan, "plan_sha256": hashlib.sha256(canonical).hexdigest()},
            )

        def intake(argv):
            return json.dumps({"brief": json.loads(argv[-1])})

        refs = ["J1", "JX10001"]
        parts = {ref: {"part_id": "IDC", "pins": {"1": "VCC", "2": "A"}} for ref in refs}
        board = {"id": "B100", "name": "header", "parts": [{"ref": ref} for ref in refs]}
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.object(pcbcraft.subprocess, "check_output", side_effect=intake),
            patch.object(pcbcraft.subprocess, "run", side_effect=project_plan),
        ):
            out = Path(tmp)
            pcbcraft.freeze(out, {"boards": [board]}, parts, require_four_layers=True)
            d = out / "B100"
            plan, _ = pcbcraft.frozen_plan(d, require_four_layers=True)
            cases = {s["params"]["mode"]: s["params"] for s in plan["policy"]["simulations"]}
            self.assertEqual(cases["pi"]["source"], "J1-1")
            self.assertEqual(cases["pi"]["loads"][0]["pad"], "JX10001-1")
            req = pcbcraft.read(d / "requirements.json")
            req["routing_rules"]["clearance"] -= 1
            pcbcraft.write(d / "requirements.json", req)
            with self.assertRaises(ValueError):
                pcbcraft.frozen_plan(d, require_four_layers=True)
            with self.assertRaises(ValueError):
                pcbcraft.freeze(out, {"boards": [board]}, parts)


class NativeMappingTests(unittest.TestCase):
    def test_mirror_before_counterclockwise_rotation(self):
        x, y = -11_800_000, -1_355_000
        self.assertEqual(turn(x, y, 90), (1_355_000, -11_800_000))
        self.assertEqual(turn(-x, y, 90), (1_355_000, 11_800_000))

    def test_only_physical_order_controls_pin_numbers(self):
        self.assertEqual(
            pinmap({"part_id": "C2286", "pins": {"K": "GND", "A": "LED_ANODE_1"}}),
            {"1": "LED_ANODE_1", "2": "GND"},
        )
        self.assertEqual(
            pinmap({"physical": ["/OE", "A"], "pins": {"A": "data", "/OE": "enable"}}),
            {"1": "enable", "2": "data"},
        )
        pins = {str(i): str(i) for i in range(1, 125)}
        self.assertEqual(pinmap({"part_id": "C22426477", "pins": pins}), pins)

    def setUp(self):
        def terminal(num, net):
            return {
                "name": net,
                "pins": [
                    {
                        "reference": "JX01",
                        "pin": str(num),
                        "name": str(num),
                        "object_id": "J",
                        "electrical_type": "passive" if num == 1 else "no_connect",
                        "xy_nm": [10, num],
                    }
                ],
            }

        nets = [terminal(1, "DATA"), terminal(121, "Net-JX01-121")]
        self.data = {
            "nets": nets,
            "objects": [
                {"type": "pad", "name": "JX01-1", "net": "DATA", "parent": "P"},
                {
                    "type": "pad",
                    "name": "JX01-121",
                    "net": "",
                    "intentional_nc": True,
                    "parent": "P",
                },
                {"type": "pad", "name": "H1", "mount": "np_thru_hole"},
            ],
        }
        self.sheet = {"valid": True, "nets": copy.deepcopy(nets)}
        self.needed = {"JX01-1": "DATA"}

    def test_keep_mechanical_tabs_off_nets(self):
        self.assertEqual(compare_nets(self.data, self.sheet, self.needed), 1)
        self.data["objects"][1]["net"] = "VCC"
        with self.assertRaises(ValueError):
            compare_nets(self.data, self.sheet, self.needed)

    def test_reject_mismatched_sheet_and_pad(self):
        self.sheet["nets"][0]["name"] = "wrong"
        with self.assertRaises(ValueError):
            compare_nets(self.data, self.sheet, self.needed)
        self.sheet["nets"][0]["name"] = "DATA"
        self.data["objects"][0]["net"] = "wrong"
        with self.assertRaises(ValueError):
            compare_nets(self.data, self.sheet, self.needed)

    def test_reject_missing_and_duplicated_pin(self):
        with self.assertRaises(ValueError):
            compare_nets(self.data, self.sheet, dict(self.needed, missing="GND"))
        self.data["objects"].append(copy.copy(self.data["objects"][0]))
        with self.assertRaises(ValueError):
            compare_nets(self.data, self.sheet, self.needed)


if __name__ == "__main__":
    unittest.main()
