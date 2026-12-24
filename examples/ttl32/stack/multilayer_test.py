"""Geometry regression tests for the 100 mm TTL32 multilayer build."""

import subprocess
import tempfile
import unittest
from pathlib import Path

from .multilayer import expand, parse, stack
from .plane_run import planes, span, verify_seam


class Routing(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.binary = Path(tmp.name) / "router"
        subprocess.run(
            [
                "c++",
                "-O2",
                "-std=c++17",
                str(Path(__file__).with_name("multilayer.cpp")),
                "-o",
                cls.binary,
            ],
            check=True,
        )

    def test_plan_and_clearances(self):
        for count in (14, 18, 20, 22, 24):
            layers = stack(count, 1_600_000)
            original = [{"name": n} for n in ["F.Cu", "In1.Cu", "In2.Cu", "B.Cu"]]
            obj = [
                {"type": "keepout", "id": str(i), "layer": l["name"], "x": 5, "y": 6}
                for i, l in enumerate(original)
            ]
            data = {"objects": obj, "layers": original}
            expand(data, layers)
            self.assertEqual(len({o["id"] for o in obj}), count)
            self.assertEqual({o["layer"] for o in obj}, {l["name"] for l in layers})
            names, pair = planes(data, None, None)
            self.assertEqual(pair, [(names[count // 2 - 1], "GND"), (names[count // 2], "VCC")])
            self.assertEqual(
                span({"id": "example", "layers": ["F.Cu", "B.Cu"]}, names), (0, count - 1)
            )
            self.assertTrue(
                all(
                    b["z_nm"] - a["z_nm"] > max(a["copper_nm"], b["copper_nm"])
                    for a, b in zip(layers, layers[1:])
                )
            )
        with self.assertRaises(ValueError):
            stack(7, 1_600_000)

    def test_seam(self):
        self.assertEqual(
            verify_seam(0, [(0, 300000), (300000, 610000)], [(210000, 750000)])["longest_mm"], 0.4
        )
        self.assertEqual(verify_seam(0, [(0, 300000)], [(300000, 500000)])["longest_mm"], 0)

    def test_bad_copper(self):
        board = {"layers": stack(10, 1_600_000), "objects": [{"net": "A"}, {"net": "VCC"}]}
        for record in [
            "T A 4 1 1 2 2 175000",
            "T A 0 1 1 2 3 175000",
            "T VCC 9 1 1 1 2 175000",
            "T A 2 1 1 1 1 175000",
            "V B 1 2 0 9",
            "V A 1 2 0 10",
        ]:
            with self.assertRaises(ValueError, msg=record):
                parse(record, "board", board)

    def test_two_faces(self):
        # Mirrored dense rows, 0.50 mm pitch, and an unconnected pad.
        text = ""
        objects = []
        for i in range(8):
            n = "VCC" if i == 7 else f"D{i}"
            objects.append({"net": n})
            for face in (0, 1):
                text += f"pad {i + 1} {n} U{face}-{i + 1} 50000000 {45000000 + i * 500000} {face} 1440002 280010\n"
        text += "pad -1 - J1-1 47500000 44900000 0 600000 600000\n"
        board = {"layers": stack(14, 1_600_000), "objects": objects}
        got = subprocess.run(
            [self.binary, "14"], input=text, capture_output=True, text=True, check=True
        )
        copper, skipped = parse(got.stdout, "test", board)
        self.assertFalse(skipped)
        vias = [o for o in copper if o["type"] == "via"]
        self.assertGreaterEqual(len(vias), 16)
        self.assertTrue(all(o["via_type"] == "through" for o in vias))
        self.assertEqual(len({(o["x"], o["y"]) for o in vias}), len(vias))
        self.assertEqual(
            {o["net"] for o in copper if o["type"] == "track" and o["layer"].startswith("In")},
            {f"D{i}" for i in range(7)},
        )
        # No accidental electrical connection to the unused or opposite-side pads.
        for via in vias:
            for y in range(45000000, 49000000, 500000):
                dx, dy = (
                    max(0, abs(via["x"] - 50000000) - 720001),
                    max(0, abs(via["y"] - y) - 140005),
                )
                self.assertGreaterEqual(dx**2 + dy**2, 225000**2)
