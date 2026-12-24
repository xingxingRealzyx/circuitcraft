"""Exercise the 25-board placement and contact map without downloaded guest files."""

import copy
import csv
import hashlib
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest

from check74 import BASE
from hc_cpu import build
from test_hc_backplane import TREE


def load(name):
    spec = importlib.util.spec_from_file_location(name, BASE / "stack" / (name + ".py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


cards = load("partition")
ports = load("interconnect")


class Stack(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.board = build(
            (BASE / "smoke/smoke.bin").read_bytes(),
            rx=True,
            dtb=TREE,
            divider=8,
            fast=True,
            pipeline=True,
            expansion=True,
            leds=True,
        )
        cls.dir = tempfile.TemporaryDirectory()
        root = Path(cls.dir.name)
        digest = hashlib.sha256(json.dumps(cls.board).encode()).hexdigest()
        cls.summary = cards.publish(cls.board, digest, root)
        cls.plan = json.loads((root / "layout.json").read_bytes())
        cls.connectors, cls.pins, cls.capacity = ports.build(root)
        _, cls.points, _ = ports.source(root)
        cls.review = json.loads((root / "interconnect/review.json").read_bytes())

    @classmethod
    def tearDownClass(cls):
        cls.dir.cleanup()

    def test_assembly(self):
        self.assertEqual((len(self.plan["boards"]), self.summary["part_count"]), (25, 9788))
        self.assertEqual(self.summary["led_rows"], 42)
        self.assertFalse(self.summary["ready_to_fabricate"])
        self.assertFalse(self.summary["routed"])
        self.assertGreaterEqual(self.summary["min_component_clearance_mm"], 0.5)
        self.assertEqual(self.summary["substrate_stack_height_mm"], 385.6)

    def test_net_partition(self):
        self.assertEqual(len(self.points), 4267)
        self.assertFalse(any(net.startswith(("RFA_", "RFB_", "XO_OUT")) for net in self.points))
        self.assertFalse(any("_DQ_" in net and net.startswith("SRAM_") for net in self.points))
        self.assertTrue(any(ports.critical(net) for net in self.points))
        self.assertEqual(
            self.review["peak_total_traversals"],
            max(b["signals"] for b in self.summary["connections_by_boundary_if_daisy_chained"]),
        )

    def test_negative_mechanical(self):
        bad = copy.deepcopy(self.plan)
        p, q = bad["boards"][0]["parts"][:2]
        p.update(x=q["x"], y=q["y"])
        with self.assertRaisesRegex(ValueError, "too close"):
            cards.inspect(self.board, bad)
        p.update(x=4, y=4)
        with self.assertRaisesRegex(ValueError, "standoff"):
            cards.inspect(self.board, bad)
        p.update(x=5, y=25)
        with self.assertRaisesRegex(ValueError, "interconnect"):
            cards.inspect(self.board, bad)

    def test_flex_coordinates(self):
        self.assertEqual(ports.location(1, 4, 22.5, "top"), (5.355, 10.7))
        self.assertEqual(ports.location(2, 4, 22.5, "bottom"), (2.645, 34.3))
        self.assertEqual(ports.mate(1), 61)
        self.assertEqual(ports.mate(2), 60)
        self.assertEqual(ports.mate(119), 120)
        self.assertEqual(ports.mate(120), 1)
        self.assertEqual(ports.mate(121), "")
        self.assertEqual({ports.mate(p) for p in range(1, 121)}, set(range(1, 121)))

    def test_ground_reservations(self):
        self.assertEqual(len(self.connectors), 171)
        self.assertEqual(self.review["signal_terminals"], 10698)
        self.assertEqual(self.review["actual_peak"], 834)
        self.assertFalse(self.review["sideplane_routed"])
        for row in self.capacity:
            self.assertEqual(
                row["signals"] + row["ground"] + row["vcc"] + row["nc"], row["contacts"]
            )
            self.assertLessEqual(max(row["left"], row["right"]), 432)
            self.assertEqual(row["ground"], 3 * row["vcc"])

    def test_bad_mate_net_and_mechanical_pin(self):
        for index, change, error in [
            (0, dict(mate_pin=1), "reversed"),
            (0, dict(net="VCC"), "rail"),
            (120, dict(net="GND"), "mechanical"),
        ]:
            with self.subTest(change=change), self.assertRaisesRegex(ValueError, error):
                pins = self.pins.copy()
                pins[index] = dict(pins[index], **change)
                ports.check_plan(self.connectors, pins, self.points)

    def test_contact_per_card(self):
        root = Path(self.dir.name) / "interconnect"
        with (root / "sideplanes.csv").open(newline="") as file:
            rows = list(csv.DictReader(file))
        self.assertEqual(set(row["net"] for row in rows), self.points.keys())
        for row in rows:
            self.assertEqual(
                set(p.split(":")[0] for p in row["contacts"].split()),
                self.points[row["net"]].keys(),
            )
        pins = self.pins.copy()
        i = next(i for i, p in enumerate(pins) if p["kind"] == "signal")
        pins[i] = dict(pins[i], net="", kind="spare")
        with self.assertRaisesRegex(ValueError, "incomplete|missing network"):
            ports.check_plan(self.connectors, pins, self.points)


if __name__ == "__main__":
    unittest.main()
