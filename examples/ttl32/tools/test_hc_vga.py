"""End-to-end CPU port and daughterboard pin regressions, no preloaded VRAM."""

import csv
import json
import tempfile
import unittest
from pathlib import Path

import hc_vga as video
from check74 import Simulator, drive, word
from hc_fast import install
from hc_net import Circuit


class Video(unittest.TestCase):
    def test_port_reset_staging_and_bounds(self):
        c = Circuit()
        db, wr, rd = c.bus("DB"), c.bus("WR", 4), c.bus("RD", 4)
        reads, ins, outs = video.build(c, db, wr, rd)
        install(c)
        self.assertEqual(ins, [])
        self.assertEqual(outs, video.PORT)
        sim = Simulator(c.finish(["RESET_N", *db, *wr, *rd], outs))

        def sample(index):
            return word([sim.v[bit] for bit in reads[index]])

        def pulse(index, data):
            sim.step(**drive("DB", data))
            sim.step(**{wr[index]: 1})
            commit = sim.v["VGA_WR"]
            sim.step(**{wr[index]: 0})
            self.assertFalse(sim.v["VGA_WR"])
            return commit

        self.assertEqual((sample(0), sample(2)), (0, 0))
        sim.step(RESET_N=1)
        for x, y in ((0, 0), (79, 59), (80, 0), (0, 60), (127, 63)):
            packed = x | (y << 7) | (5 << 13)
            self.assertFalse(pulse(0, 0xFFFF0000 | packed))
            self.assertEqual(sample(0), packed)
            self.assertEqual(pulse(1, 0), int(x < 80 and y < 60))
            self.assertEqual(sample(0), packed)
        pulse(0, 0)
        pulse(2, 1)
        self.assertEqual(sample(2), 1)
        self.assertFalse(pulse(1, 0))
        pulse(2, 0)
        self.assertTrue(pulse(1, 0))
        sim.step(RESET_N=0)
        self.assertEqual((sample(0), sample(2)), (0, 0))

    def test_pixel_and_counter_budget(self):
        board = video.daughterboard()
        timing = video.scan_timing(board)
        self.assertGreater(timing["margin_ns"], 0)
        self.assertGreater(timing["host_margin_ns"], 0)
        self.assertFalse(timing["physical_signoff"])
        self.assertEqual(timing["loads"]["above_largest"], 0)
        self.assertEqual(sum(c["model"] == "SRAM512K" for c in board["chips"]), 1)
        self.assertEqual(len(timing["endpoints"]), 28)
        board["scan_hz"] *= 2
        self.assertLess(video.scan_timing(board)["margin_ns"], 0)

    def test_blank_sync_and_bus_turnaround(self):
        board = video.daughterboard()
        ram = next(c["pins"] for c in board["chips"] if c["model"] == "SRAM512K")
        tx = next(c["pins"] for c in board["chips"] if c["model"] == "74HC245")
        sim = Simulator(board)
        sim.step(RESET_N=1)

        def tick():
            sim.step(PIX_CLK=1)
            sim.step(PIX_CLK=0)
            return sim.v[ram["/OE"]], sim.v[tx["/OE"]]

        for i in range(200):
            self.assertEqual(tick(), (1, 0))
            self.assertEqual(sim.v["HSYNC_N"], int(not 82 <= i % 100 < 94))
            self.assertEqual(word([sim.v[n] for n in video.RGB]), 0)
        sim.step(VGA_EN=1)
        self.assertEqual([tick() for _ in range(5)], [(1, 0), (1, 0), (1, 1), (0, 1), (0, 1)])
        sim.step(VGA_EN=0)
        self.assertEqual([tick() for _ in range(5)], [(0, 1), (0, 1), (1, 1), (1, 0), (1, 0)])

    def test_invalid_input(self):
        board = video.daughterboard()
        with self.assertRaisesRegex(ValueError, "invalid position"):
            video.scan(board, [80])
        with self.assertRaisesRegex(ValueError, "during scanout"):
            video.scan(board, [65537, 0])
        with self.assertRaisesRegex(ValueError, "unresolved"):
            video.scan(board, [65537])
        with tempfile.TemporaryDirectory() as name:
            path = Path(name) / "video.csv"
            path.write_text("clock,packet\n13,80\n13,0\n")
            with self.assertRaisesRegex(ValueError, "non-increasing"):
                list(video.read_capture(path))

    def test_complete_scan_from_serialized_pin_graph(self):
        board = json.loads(json.dumps(video.daughterboard()))
        with tempfile.TemporaryDirectory() as name:
            path = Path(name) / "video.csv"
            with path.open("w", newline="") as stream:
                writer = csv.writer(stream)
                writer.writerow(["clock", "packet"])
                # Change the final cell after turning off an initially valid screen.
                values = [*video.pattern(), 65536, 79 | (59 << 7) | (3 << 13), 65537]
                writer.writerows((1000 + 50 * i, v) for i, v in enumerate(values))
            frame, result = video.scan(board, video.read_capture(path))
        self.assertEqual(result["writes"], 4801)
        self.assertEqual(result["sampled_ticks"], 52500)
        self.assertEqual(result["frame_hz"], 60.0)
        self.assertEqual(result["line_hz"], 31500.0)
        self.assertEqual(result["hsync_low_ticks"], 12 * 525)
        self.assertEqual(result["vsync_low_ticks"], 200)
        self.assertEqual(len(frame), 80 * 480)
        self.assertEqual(set(frame), set(range(8)))
        for y in range(480):
            expected = bytearray()
            for x in range(80):
                if y < 240:
                    expected.append(x // 10)
                elif y < 320:
                    expected.append((x + y // 8) % 8)
                else:
                    expected.append(7 * ((x // 5 + y // 40) % 2))
            if y >= 472:
                expected[-1] = 3
            self.assertEqual(frame[80 * y : 80 * (y + 1)], expected)


if __name__ == "__main__":
    unittest.main()
