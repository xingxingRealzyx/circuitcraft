"""Check the optional outer ground pours without invoking the CLI."""

import json
import tempfile
import unittest
from pathlib import Path

from .plane_run import NM, inspect, planes


class GroundPourTests(unittest.TestCase):
    def setUp(self):
        self.layers = [
            {"name": name, "role": role}
            for name, role in zip(
                ["F.Cu", "In1.Cu", "In2.Cu", "B.Cu"], ["signal", "ground", "power", "signal"]
            )
        ]
        self.data = {
            "layers": self.layers,
            "objects": [
                {"type": "track", "layer": "F.Cu", "net": "SIG"},
                {
                    "type": "via", "net": "GND", "id": "v", "diameter": 450000,
                    "drill": 200000, "x": NM // 2, "y": NM // 2,
                },
            ],
        }

    def test_default_still_uses_only_inner_planes(self):
        names, inner = planes(self.data)
        self.assertEqual(inner, [("In1.Cu", "GND"), ("In2.Cu", "VCC")])
        self.assertEqual(
            planes(self.data, outer=True), (names, inner + [("F.Cu", "GND"), ("B.Cu", "GND")])
        )
        self.data["objects"][0]["layer"] = "In1.Cu"
        with self.assertRaises(ValueError):
            planes(self.data, outer=True)

    def report(self, height=NM, minimum=None):
        names, pairs = planes(self.data, outer=True)
        # 10 mm square. On the front, a 1 mm strip contributes exactly 10%.
        side = 10 * NM
        zones = []
        regions = []
        for layer, net in pairs:
            regions.append((layer, net, [0, side]))
            lo = 2 * NM if net == "VCC" else 0
            hi = height if layer == "F.Cu" else side
            pts = [[0, lo], [side, lo], [side, hi], [0, hi]]
            zones.append({
                "type": "zone", "net": net, "layer": layer, "x": side // 2,
                "points": pts, "filled": True, "remove_islands": True, "removed_islands": 0,
                "thermal": {"pads": "solid", "vias": "solid"},
                "clearance": 150000, "min_thickness": 250000,
                "filled_polygons": [pts[:3], [pts[0], pts[2], pts[3]]],
                "area_mm2": (hi - lo) * side / 1e12,
            })
        conn = {
            "document_id": "b", "revision": 2, "complete": True, "fully_connected": True,
            "airwires": [], "unconnected_count": 0,
            "nets": [
                {"name": net, "component_count": 1, "unconnected_count": 0}
                for net in ("VCC", "GND")
            ],
        }
        drc = dict(conn, engine="pcbcraft", valid=True, diagnostics=[])
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "B100.PcbDoc"
            out = Path(tmp) / "filled.PcbDoc"
            src.write_text(json.dumps({"data": self.data}))
            data = dict(self.data, objects=self.data["objects"] + zones)
            out.write_text(json.dumps({"revision": 2, "data": data}))
            if minimum is not None:
                goals = {"F.Cu": {"net": "GND", "min_coverage": minimum}}
                (src.parent / "requirements.json").write_text(
                    json.dumps({"policy": {"copper_pour": {"layers": goals}}})
                )
            return inspect(src, out, names, regions, 150000, 250000, 100, conn, drc)

    def test_per_face_floor_and_stronger_plan(self):
        result = self.report()
        self.assertTrue(result["inner_coverage_ok"] and result["outer_coverage_ok"])
        self.assertTrue(result["ground_stitching_ok"])
        self.assertEqual([p["stitching_vias"] for p in result["planes"][-2:]], [1, 1])
        self.assertFalse(self.report(height=999000, minimum=0.08)["outer_coverage_ok"])
        self.assertFalse(self.report(minimum=0.11)["outer_coverage_ok"])

    def test_blind_via_cannot_stitch_the_far_face(self):
        self.data["objects"][1].update(layer="F.Cu", end_layer="In1.Cu")
        result = self.report()
        self.assertTrue(result["inner_coverage_ok"] and result["power_vias_ok"])
        self.assertFalse(result["ground_stitching_ok"])
        self.assertEqual([p["stitching_vias"] for p in result["planes"][-2:]], [1, 0])


if __name__ == "__main__":
    unittest.main()
