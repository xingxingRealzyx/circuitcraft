"""Cross-check sampled LED pins on a short AC/ACT board, without a guest download."""

import csv
import hashlib
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from check74 import BASE
from hc_bench import run
from hc_compile import Phase
from hc_cpu import build
from hc_linux import execute
from test_hc_backplane import TREE


class NativeLedPins(unittest.TestCase):
    def test_q_group_requires_every_output_in_order(self):
        # A crossed wire must not silently become the intact register value.
        nets = [f"L{i}" for i in range(32)]
        graph = SimpleNamespace(
            states=["S_STOP"],
            sources={n: [("ff", n, "GND", False)] for n in nets},
            bits={n: (3, i) for i, n in enumerate(nets)},
        )
        phase = Phase(graph, "S_STOP")
        word = phase.led_word({"nets": nets})
        self.assertEqual(phase.nodes[word], ("q", 3))
        nets[0], nets[31] = nets[31], nets[0]
        crossed = phase.led_word({"nets": nets})
        kind, low, *_, high = phase.nodes[crossed]
        self.assertEqual(kind, "pack")
        self.assertEqual(phase.nodes[low], ("bit", word, 31))
        self.assertEqual(phase.nodes[high], ("bit", word, 0))

    @unittest.skipUnless(shutil.which(os.environ.get("CXX", "c++")), "C++17 compiler unavailable")
    def test_clocked_panel_agrees_with_four_state_outputs(self):
        board = build(
            (BASE / "smoke/smoke.bin").read_bytes(),
            rx=True,
            dtb=TREE,
            scrub=False,
            divider=8,
            fast=True,
            pipeline=True,
            leds=True,
        )
        reference = run(board)
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            native = execute(board, out, 5000)
            capture = out / "leds.csv"
            self.assertEqual(
                native["leds_sha256"], hashlib.sha256(capture.read_bytes()).hexdigest()
            )
            with capture.open(newline="") as stream:
                reader = csv.DictReader(stream)
                self.assertEqual(
                    reader.fieldnames,
                    ["clock", "state", *(row["name"] for row in board["leds"]["rows"])],
                )
                frames = list(reader)
        for key in ("clocks", "registers", "halt", "pc", "retired"):
            self.assertEqual(native[key], reference[key], key)
        expected = {f["clock"]: f for f in reference["led_samples"]}
        clocks = []
        for frame in frames:
            frame["clock"] = int(frame["clock"])
            clocks.append(frame["clock"])
            self.assertEqual(frame, expected[frame["clock"]])
        self.assertEqual(clocks, sorted(set(clocks)))
        self.assertLess(len(frames), len(reference["trace"]))
        self.assertEqual(frames[-1]["state"], "S_STOP")
        self.assertEqual(clocks[-1], native["clocks"])
        self.assertEqual([int(frames[-1][f"x{i}"], 16) for i in range(32)], native["registers"])
        self.assertTrue(any(f["state"] == "S_OPA" and f["RB2"] == "00000020" for f in frames))
        self.assertTrue(any(f["state"] == "S_WB" and f["D"] == "00000940" for f in frames))
        self.assertTrue(any(f["state"] == "S_W1" and f["DB"] == "00000009" for f in frames))
