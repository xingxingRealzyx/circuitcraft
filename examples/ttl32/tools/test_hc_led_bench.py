"""Bit-for-bit checks on the optional TTL32 LED output pins."""

import copy
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from check74 import X, Z, pins
from hc_bench import _LedCapture, run
from hc_cpu import build
from test_hc_backplane import BOOT, DTB_ADDRESS, TREE
from test_hc_cpu import OFF, binary, imm


class LedBench(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # ADD x7, x5, x6 exercises both read ports on the same clock.
        cls.image = binary([imm(5, 42), imm(6, 7), 0x006283B3, imm(0, -1)] + OFF)
        cls.board = build(cls.image, fast=True, pipeline=True, leds=True)

    def test_leds_follow_pins_without_changing_execution(self):
        reference = run(build(self.image, fast=True, pipeline=True))
        self.assertNotIn("led_samples", reference)
        result = run(self.board)
        for key in ("trace", "registers", "pc", "clocks", "retired", "uart", "halt"):
            self.assertEqual(result[key], reference[key], key)
        frames = result["led_samples"]
        clocks = [frame["clock"] for frame in frames]
        self.assertEqual(clocks, sorted(set(clocks)))
        self.assertEqual(frames[-1]["state"], "S_STOP")
        self.assertEqual(clocks[-1], result["clocks"])
        self.assertEqual([int(frames[-1][f"x{i}"], 16) for i in range(32)], result["registers"])
        self.assertEqual(frames[-1]["x7"], "00000031")
        self.assertEqual((frames[-1]["RB"], frames[-1]["RB2"]), ("00000000", "00000000"))
        self.assertEqual(int(frames[-1]["PC"], 16), result["pc"])
        control = self.board["leds"]["control_lsb_first"]
        for output in ("POWER_OFF", "HALTED"):
            self.assertTrue(int(frames[-1]["CTRL"], 16) & (1 << control.index(output)))
        self.assertTrue(all(f["x0"] == "00000000" for f in frames))
        self.assertTrue(
            any(
                f["state"] == "S_OPA" and (f["RB"], f["RB2"]) == ("0000002a", "00000007")
                for f in frames
            )
        )
        self.assertTrue(any(f["state"] == "S_WB" and f["D"] == "00000031" for f in frames))
        writes = [f for f in frames if f["state"] == "S_W0"]
        self.assertEqual([(f["ADDR"], f["DB"]) for f in writes], [("11100000", "00005555")])
        for frame in frames:
            for row in self.board["leds"]["rows"]:
                self.assertRegex(frame[row["name"]], r"^[0-9a-f]{8}$")

    def test_broken_indicator_is_not_filled_from_expected_register(self):
        board = copy.deepcopy(self.board)
        row = next(row for row in board["leds"]["rows"] if row["name"] == "x7")
        chip = next(p for p in board["chips"] if p["pins"].get("1Q") == row["nets"][0])
        chip["pins"]["1D"] = "GND"
        with self.assertRaisesRegex(ValueError, "LED x7 mismatch"):
            run(board)

    def test_loader_argument_and_split_load_commit_outside_wb(self):
        board = build(
            binary(BOOT),
            rx=True,
            fast=True,
            pipeline=True,
            leds=True,
            dtb=TREE,
            scrub=False,
            divider=8,
        )
        frames = run(board)["led_samples"]
        self.assertEqual(int(frames[-1]["x11"], 16), DTB_ADDRESS)
        self.assertEqual(frames[-1]["x16"], "00edfe0d")
        reads = [f for f in frames if f["state"] in ("S_R0", "S_R1")]
        self.assertEqual([f["ADDR"] for f in reads[-2:]], ["83ffc000", "83ffc004"])

    def test_bounded_recording_reserves_halt(self):
        with patch.object(_LedCapture, "LIMIT", 3):
            samples = run(self.board)["led_samples"]
        self.assertEqual(len(samples), 3)
        self.assertEqual(samples[-1]["state"], "S_STOP")

    def test_unknown_frames_skipped_and_active_bus_checked(self):
        names = ["IR", "ADDR", "DB", *(f"x{i}" for i in range(32))]
        rows = [dict(name=name, nets=pins(name + "_")) for name in names]
        s = SimpleNamespace(v={n: 0 for row in rows for n in row["nets"]})
        capture = _LedCapture(dict(rows=rows))
        beat = dict(address=0, data=0)
        for unknown in (X, Z):
            s.v["IR_4"] = unknown
            capture.observe(s, 1, "S_FETCH_DATA", [0] * 32, beat=beat)
        self.assertFalse(capture.samples)
        for name in ("ADDR", "DB"):
            s.v[name + "_3"] = 1
            with self.assertRaisesRegex(ValueError, f"LED {name} mismatch"):
                capture.observe(s, 2, "S_FETCH_DATA", [0] * 32, beat=beat)
            s.v[name + "_3"] = 0
        capture.LIMIT = 1
        s.v["DB_7"] = 1
        with self.assertRaisesRegex(ValueError, "LED DB mismatch"):
            capture.observe(s, 3, "S_W0", [0] * 32, beat=beat)


if __name__ == "__main__":
    unittest.main()
