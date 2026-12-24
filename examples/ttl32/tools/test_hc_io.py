"""CPU-driven expansion checks, including a replay against the native pin compiler."""

import csv
import os
import shutil
import tempfile
import unittest
from pathlib import Path

from check74 import Z, word
from hc_audit import audit
from hc_bench import run
from hc_cpu import build
from hc_cross import br
from hc_io import BASE, GPIO, VIDEO
from hc_linux import TRACE_KEYS, execute
from test_hc_backplane import TREE, lui, lw
from test_hc_cpu import OFF, binary, imm, store
from test_hc_inputs import frame


def expansion(code):
    return build(
        binary(code + OFF),
        rx=True,
        fast=True,
        pipeline=True,
        dtb=TREE,
        divider=8,
        scrub=False,
        expansion=True,
    )


def exercise():
    return [
        lui(1, BASE),
        lw(3, 1),
        lw(4, 1, 8),
        imm(2, -1),
        store(2, disp=4),
        lw(5, 1, 4),
        lw(6, 1),
        # Outputs 31, 2 and 0, all other pads stay high-impedance.
        lui(7, 0x80000000),
        imm(7, 5, 7),
        store(7, disp=8),
        lw(8, 1),
        lw(9, 1, 8),
        store(0, disp=8),
        lw(10, 1),
        # Mode 0, no card attached. All samples are pulled high.
        lw(11, 1, 0x108),
        imm(2, 0xA5),
        store(2, disp=0x100),
        lw(12, 1, 0x104),
        br(12, 0, 1, -4),
        lw(13, 1, 0x100),
        lw(14, 1, 0x204),
        # Only one write to the video RAM is legal.
        imm(2, 80),
        store(2, disp=0x400),
        store(2, disp=0x404),
        lui(2, 0xE000),
        imm(2, 3, 2),
        store(2, disp=0x400),
        store(2, disp=0x404),
        lw(15, 1, 0x400),
        imm(2, 1),
        store(2, disp=0x408),
        store(2, disp=0x404),
        lw(16, 1, 0x408),
        lw(17, 1, 0x304),
        br(17, 0, 0, -4),
        lw(18, 1, 0x300),
        lw(19, 1, 0x304),
    ]


class Pins:
    def __init__(self):
        self.start = None
        self.bits = frame(0x5A)
        self.video = [(0, 65536)]
        self.enabled = 0

    def observe(self, tick, s):
        if tick % 2 == 0:
            if self.start is None and s.v["S_FETCH_DATA"]:
                self.start = tick // 2 + 100
            return
        t = tick // 2
        if self.start is not None and t >= self.start:
            n, phase = divmod(t - self.start, 40)
            if n < len(self.bits):
                s.step(PS2_CLK=int(phase < 20), PS2_DATA=self.bits[n])
            elif n == len(self.bits):
                s.step(PS2_CLK=1, PS2_DATA=1)
        if s.v["VGA_WR"]:
            self.video.append((t, word([s.v[p] for p in VIDEO[:16]])))
        if s.v["VGA_EN"] != self.enabled:
            self.enabled = s.v["VGA_EN"]
            self.video.append((t, 65536 + self.enabled))


class Expansion(unittest.TestCase):
    def test_cpu_pads(self):
        board = expansion(exercise())
        audit(board)
        wave = Pins()
        pin = run(board, limit=1300, wave=wave)
        self.assertEqual(pin["halt"], "poweroff")
        self.assertEqual(
            pin["registers"][3:20],
            [
                0,
                0,
                0xFFFFFFFF,
                0,
                0x80000005,
                0x80000005,
                0x80000005,
                0,
                1,
                0,
                255,
                3,
                0xE003,
                1,
                1,
                0x5A,
                0,
            ],
        )
        self.assertEqual([p for t, p in wave.video], [65536, 0xE003, 65537])

    @unittest.skipUnless(shutil.which(os.environ.get("CXX", "c++")), "C++17 compiler unavailable")
    def test_expansion_native_matches_pins(self):
        board = expansion(exercise())
        wave = Pins()
        pin = run(board, limit=1300, wave=wave)
        with tempfile.TemporaryDirectory() as name:
            out = Path(name)
            fast = execute(board, out, 1300, ps2=b"\x5a")
            for key in ("halt", "retired", "registers", "clocks"):
                self.assertEqual(fast[key], pin[key], key)
            with (out / "trace.csv").open() as f:
                self.assertEqual(
                    [list(map(int, row)) for row in csv.reader(f)],
                    [[r[k] for k in TRACE_KEYS] for r in pin["trace"]],
                )
            with (out / "video.csv").open() as f:
                self.assertEqual(
                    [(int(r["clock"]), int(r["packet"])) for r in csv.DictReader(f)], wave.video
                )

    def test_external_input_and_contention(self):
        class Driver:
            def observe(self, tick, s):
                if tick == 0:
                    s.step(GPIO1=1, GPIO31=1)
                elif tick == 1:
                    s.step(GPIO1=Z)

        b = expansion([lui(1, BASE), lw(2, 1)])
        self.assertEqual(run(b, wave=Driver())["registers"][2], 1 << 31)
        self.assertEqual(len(b["ports"]["inout"]), len(GPIO))
        b = expansion([lui(1, BASE), imm(2, -1), store(2, disp=8)])
        with self.assertRaisesRegex(ValueError, "simultaneous drivers.*GPIO31"):
            run(b, wave=Driver())

    def test_invalid_operations_fault(self):
        for op, cause in [
            (store(0), 7),
            (lw(3, 1, 12), 5),
            (store(2, disp=0x104), 7),
            (lw(3, 1, 0x404), 5),
            (lw(3, 1, 0x10), 5),
            (imm(3, 0, 1, 3, 4), 5),
        ]:
            with self.subTest(op=hex(op)):
                r = run(expansion([lui(1, BASE), op]))
                self.assertEqual(r["traps"][0]["cause"], cause)

    def test_sd_input_protected(self):
        b = expansion([])
        with tempfile.TemporaryDirectory() as name:
            out = Path(name)
            path = out / "sd-result.img"
            path.write_bytes(b"1" * 512)
            with self.assertRaisesRegex(ValueError, "different output"):
                execute(b, out, 1000, sd_image=path)
            self.assertEqual(path.read_bytes(), b"1" * 512)


if __name__ == "__main__":
    unittest.main()
