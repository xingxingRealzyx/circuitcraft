"""IDC shell positions, conductor assignments and independent end-to-end checks."""

import copy
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

if __package__:
    from . import idc
else:
    import idc


def fixture():
    names = ["CLK_A", "RESET_N", "D0", "D1", "D2", "D3"]
    memberships = [[1, 2], [2, 3], [1, 3, 4], [1, 2, 3, 4], [1, 2, 4], [2, 3, 4]]
    cards = [
        dict(
            id=f"B{i:02}", parts=[dict(ref=f"U{i}", x=30 * i % 80 + 10, y=70, w=5, h=5, side="top")]
        )
        for i in range(1, 5)
    ]
    points = {
        net: {cards[i - 1]["id"]: cards[i - 1]["parts"] for i in members}
        for net, members in zip(names, memberships)
    }
    layout = dict(boards=cards, thickness_mm=1.6, pitch_mm=32, width_mm=100, height_mm=100)
    return layout, points


class CableTests(unittest.TestCase):
    def setUp(self):
        self.slots = idc.sites(idc.sample_model())
        self.layout, self.points = fixture()
        self.units, self.pins = [], []
        for card in self.layout["boards"]:
            bid = card["id"]
            units, pins = idc.plan(
                bid, {n: d[bid] for n, d in self.points.items() if bid in d}, self.slots
            )
            self.units.extend(units)
            self.pins.extend(pins)
        self.ends = self.audit(self.pins)
        self.cables, _ = idc.exits(self.units, self.layout)
        self.nets, self.joints, self.jumpers, labels, self.cuts = idc.loom(self.ends, 2)
        self.rows = idc.fanout(self.cables, self.pins, labels)

    def audit(self, pins):
        return idc.audit(
            self.layout["boards"], self.points, self.units, pins, self.slots, self.layout
        )

    def test_all_poses_and_red_stripe(self):
        units = [
            dict(pose, ref=f"JX01{i:02}", board="B01") for i, (pose, _) in enumerate(self.slots)
        ]
        cables, gap = idc.exits(units, self.layout)
        self.assertGreater(gap[0], 0)
        for c, (_, xy) in zip(cables, self.slots):
            sign = 1 if c["side"] == "top" else -1
            self.assertAlmostEqual(c["start_z_mm"], sign * 7.20)
            self.assertAlmostEqual(c["end_z_mm"], sign * 1.16)
            self.assertGreater(
                (xy[1][1] - 50 - c["center_y_mm"]) * (c["wire1_y_mm"] - c["center_y_mm"]), 0
            )
            self.assertAlmostEqual(abs(c["wire1_y_mm"] - c["center_y_mm"]), 0.635 * 24.5)
            self.assertEqual(len(c["points"]), 14)
        mirrored = idc.sample_model()
        mirrored["pads"][0]["xy_mm"][1] *= -1
        with self.assertRaisesRegex(ValueError, "odd/even"):
            idc.sites(mirrored)

    def test_dense_and_empty(self):
        part = self.layout["boards"][0]["parts"]
        for n, k in ((0, 0), (1, 1), (36, 1), (37, 2), (144, 4), (145, 5), (288, 8)):
            units, pins = idc.plan("B01", {f"N{i}": part for i in range(n)}, self.slots)
            self.assertEqual(len(units), k)
            self.assertEqual(sum(u["side"] == "top" for u in units), min(k, 4))
            self.assertEqual(sum(p["net"] == "GND" for p in pins), k * 10)
            self.assertEqual(sum(p["net"] == "VCC" for p in pins), k * 4)
            self.assertEqual(sum(p["kind"] == "signal" for p in pins), n)
        with self.assertRaisesRegex(ValueError, "capacity"):
            idc.plan("B01", {f"N{i}": part for i in range(289)}, self.slots)
        units, pins = idc.plan("B01", {f"CLK{i}": part for i in range(17)}, self.slots)
        self.assertEqual(len(units), 2)
        self.assertTrue(all(r["pin"] in idc.SHIELDED for r in pins if r["kind"] == "signal"))

    def test_splices_and_cuts(self):
        idc.continuity(self.rows, self.pins, self.joints, self.jumpers)
        self.assertEqual(len(self.jumpers), 1)
        self.assertEqual(len(self.joints), 7)
        self.assertEqual([cut["signal_cores"] for cut in self.cuts], [4, 5, 4])
        self.assertEqual(max(j["count"] for j in self.joints), 3)

    def test_negative(self):
        r = copy.deepcopy(self.rows)
        r[0]["stripe"] = False
        with self.assertRaisesRegex(ValueError, "stripe"):
            idc.continuity(r, self.pins, self.joints, self.jumpers)
        with self.assertRaisesRegex(ValueError, "open splice"):
            idc.continuity(self.rows, self.pins, self.joints[:-1], self.jumpers)
        bad = copy.deepcopy(self.jumpers)
        bad[0]["net"] = "BAD"
        with self.assertRaisesRegex(ValueError, "different signals"):
            idc.continuity(self.rows, self.pins, self.joints, bad)
        bad = copy.deepcopy(self.pins)
        bad[0]["mate_pin"] = 50
        with self.assertRaisesRegex(ValueError, "reversed"):
            self.audit(bad)

    def test_outputs(self):
        import json

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "layout.json").write_text(json.dumps(self.layout))
            (root / "interboard.csv").write_text("")
            with patch.object(
                idc, "source", return_value=(self.layout["boards"], self.points, "test")
            ):
                idc.build(root, preview=True)
            report = json.loads((root / "interconnect/review.json").read_text())
            self.assertTrue(report["logical_splice_continuity_passed"])
            self.assertFalse(report["assembly_ready"])
            self.assertEqual(report["jumpers"], 1)


if __name__ == "__main__":
    unittest.main()
