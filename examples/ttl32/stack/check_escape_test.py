"""Positive and negative fixtures for the TTL32 copper endpoint audit."""

import json
import unittest
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory

if __package__:
    from .check_escape import (
        check,
        discover,
        members,
        plane_components,
        strip_components,
    )
else:
    from check_escape import (
        check,
        discover,
        members,
        plane_components,
        strip_components,
    )

TOP = "Top Layer"
BOT = "Bottom Layer"
STACK = [
    {"name": n, "role": r}
    for n, r in zip(
        ("F.Cu", "In1.Cu", "In2.Cu", "In3.Cu", "In4.Cu", "B.Cu"),
        ("signal", "signal", "ground", "power", "signal", "signal"),
    )
]


def pad(x, y, z=TOP, net="D", **kw):
    return dict(
        id=f"p{x}-{y}",
        type="pad",
        layer=z,
        x=x,
        y=y,
        net=net,
        name=f"U1-{x}",
        shape="oval",
        w=800000,
        h=500000,
        **kw,
    )


def via(x, y, net="D"):
    return {
        "id": f"v{x}-{y}",
        "type": "via",
        "net": net,
        "x": x,
        "y": y,
        "layer": "F.Cu",
        "via_type": "through",
        "layers": ["F.Cu", "B.Cu"],
        "diameter": 450000,
        "drill": 200000,
    }


def trace(x, y, u, v, z=TOP, net="D"):
    return {
        "id": f"t{x}-{y}",
        "type": "track",
        "layer": z,
        "net": net,
        "x": x,
        "y": y,
        "x2": u,
        "y2": v,
        "width": 175000,
    }


class EscapeTests(unittest.TestCase):
    def setUp(self):
        self.parts = [
            pad(0, 0),
            trace(0, 0, 1500000, 0),
            via(1500000, 0),
            trace(1500000, 0, 3000000, 0, BOT),
            pad(3000000, 0, BOT),
            pad(0, 3000000, net="GND"),
            trace(0, 3000000, 1500000, 3000000, net="GND"),
            via(1500000, 3000000, "GND"),
        ]

    def test_plane_or_defer(self):
        result = check(self.parts, STACK, {})
        self.assertEqual(result["issues"], {})
        self.assertEqual(result["counts"]["pending_plane"], 1)
        hits = {("GND", "In2.Cu"): {self.parts[-1]["id"]: 4}, ("VCC", "In3.Cu"): {}}
        self.assertEqual(check(self.parts, STACK, hits, True)["issues"], {})
        hits["GND", "In2.Cu"][self.parts[-1]["id"]] = 3
        self.assertIn("missing_plane_contact", check(self.parts, STACK, hits, True)["issues"])

    def test_outer_ground_cannot_backfill_inner(self):
        hits = {("GND", "F.Cu"): {self.parts[-1]["id"]: 4}, ("VCC", "In3.Cu"): {}}
        issues = check(self.parts, STACK, hits, True)["issues"]
        self.assertEqual(issues["missing_plane_contact"], 1)
        self.assertEqual(issues["missing_plane"], 1)

    def test_strip_seams_require_length(self):
        def square(x, y):
            a, b, c, d = (x, y), (x + 2, y), (x + 2, y + 2), (x, y + 2)
            return strip_components(
                {"points": [a, b, c, d], "filled_polygons": [[a, b, c], [a, c, d]]}
            )

        self.assertEqual(plane_components([square(0, 0), square(2, 1)]), 1)
        self.assertEqual(plane_components([square(0, 0), square(2, 2)]), 2)

    def test_numeric_card_discovery(self):
        with TemporaryDirectory() as root:
            path = Path(root)
            for bid in ("B101", "B02", "B99", "B11"):
                (path / bid).mkdir()
                (path / bid / (bid + ".PcbDoc")).touch()
            self.assertEqual(discover(path, [])[1], ["B02", "B11", "B99", "B101"])
            self.assertEqual(discover(path / "B99", []), (path, ["B99"]))
            with self.assertRaises(ValueError):
                discover(path, ["B17"])

    def test_via_intrusion_and_span(self):
        self.parts += [pad(1500000, 0, BOT)]
        self.parts[2]["layers"] = ["F.Cu", "In1.Cu"]
        issues = check(self.parts, STACK, {})["issues"]
        self.assertIn("via_on_pad", issues)
        self.assertIn("via_span", issues)

    def test_disconnected_or_lonely(self):
        self.parts[3]["x"] += 700000
        issues = check(self.parts, STACK, {})["issues"]
        for kind in ("free_trace_end", "unused_via_span", "split_signal"):
            self.assertIn(kind, issues)

    def test_real_junction_and_plated_inner_landing(self):
        self.parts += [
            trace(750000, 0, 750000, 1500000),
            pad(750000, 1500000, rotation=90),
            trace(1500000, 0, 3000000, 1500000, "In1.Cu"),
            pad(3000000, 1500000, drill=300000, plated=True, mount="thru_hole"),
        ]
        self.assertEqual(check(self.parts, STACK, {})["issues"], {})
        self.parts[-1]["plated"] = False
        self.assertIn("free_trace_end", check(self.parts, STACK, {})["issues"])

    def test_reader_skips_model_and_preserves_contacts(self):
        data = {"models": {"one": "x" * 800000}, "layers": STACK, "objects": self.parts}
        for indent in (None, 2):
            source = StringIO(json.dumps({"data": data, "version": 1}, indent=indent))
            self.assertEqual(list(members(source))[1:], self.parts)


if __name__ == "__main__":
    unittest.main()
