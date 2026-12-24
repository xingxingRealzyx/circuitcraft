"""Exercise real oscillator, divider and clock fan-out pins without a Linux image."""

import unittest
from itertools import product

from check74 import BASE, Simulator, X, Z, pin_function
from hc_audit import audit, header
from hc_bench import run
from hc_clock import install
from hc_cpu import build
from hc_net import Circuit, V
from test_hc_backplane import BOOT, TREE
from test_hc_cpu import binary


def fixture(divider=16):
    """65 physical receivers force three levels, including partially used groups."""
    circuit = Circuit()
    outputs = ["TX"] + circuit.bus("LOAD", 64)
    for output in outputs:
        circuit.dff(output, V, "CLK")
    install(circuit, divider)
    board = circuit.finish(["RESET_N"], outputs)
    board["connectors"] = [header(onboard=True)]
    return board


def clock_pins(board, model):
    return next(
        c["pins"] for c in board["chips"] if c["section"] == "clock" and c["model"] == model
    )


class Clock(unittest.TestCase):
    def test_oscillator_and_independent_output_enables(self):
        _, _, osc = pin_function("OSC", "X1")
        for phase in (0, 1):
            osc.level = phase
            self.assertEqual([osc([x])[0] for x in (0, 1, Z, X)], [Z, phase, phase, X])
        _, _, buffer = pin_function("74HCT244", "U1")
        data = (0, 1, X, Z, 1, Z, X, 0)
        enabled = ((0, 1, X, X), (1, X, X, 0))
        for pair in product((0, 1, X, Z), repeat=2):
            actual = buffer(data + pair)
            for group, oe in enumerate(pair):
                expected = enabled[group] if not oe else (Z if oe == 1 else X,) * 4
                self.assertEqual(actual[group * 4 : group * 4 + 4], expected)

    def test_divider_and_warm_reset(self):
        for divider in (2, 4, 16, 32):
            with self.subTest(divider=divider):
                board = fixture(divider)
                config = audit(board)["clock"]
                self.assertEqual(config["levels"], [2, 5, 17])
                self.assertEqual(config["cpu_hz"] * divider, 4_000_000)
                self.assertEqual(config["reset_ms"], 5)
                sim = Simulator(board)
                self.assertEqual(sim.controls, {"RESET_N"})
                for net in ("CLK", "XO_OUT", "DIV_N1"):
                    with self.assertRaisesRegex(ValueError, "testbench port"):
                        sim.step(**{net: 1})
                for _ in range(2):
                    self.assertEqual((sim.v["XO_OUT"], sim.v["CLK"]), (0, 0))
                    self.assertTrue(all(sim.v[n] == 0 for n in board["ports"]["outputs"]))
                    sim.step(RESET_N=1)
                    for i, level in enumerate((1, 0, 1)):
                        sim.clock(level)
                        self.assertEqual(sim.v["CLK"], level)
                        self.assertEqual(sim.source_ticks, 1 + i * divider)
                    self.assertTrue(all(sim.v[n] == 1 for n in board["ports"]["outputs"]))
                    sim.step(RESET_N=0)

    def test_faults(self):
        for fault in ("digest", "tap", "feedback", "stimulus", "header", "oe", "reset"):
            with self.subTest(fault=fault):
                board = fixture()
                if fault == "digest":
                    board["clock_sha256"] = "0" * 64
                elif fault == "tap":
                    clock_pins(board, "74HCT244")["A0"] = "XO_OUT"
                elif fault == "feedback":
                    clock_pins(board, "74HC74")["1D"] = "GND"
                elif fault == "stimulus":
                    board["ports"]["inputs"].append("CLK")
                elif fault == "header":
                    board["connectors"][0]["pins"]["3"] = "CLK"
                elif fault == "oe":
                    clock_pins(board, "OSC")["OE"] = "GND"
                elif fault == "reset":
                    board["clock"]["reset_ms"] = 1
                with self.assertRaises(ValueError):
                    audit(board)
                if fault == "feedback":
                    # Even without the static audit, broken /Q -> D must
                    # stop the CPU instead of using a synthesized CLK edge.
                    sim = Simulator(board)
                    sim.step(RESET_N=1)
                    with self.assertRaisesRegex(ValueError, "unexpected CPU edge"):
                        sim.clock(1)
                elif fault not in ("tap", "header"):
                    with self.assertRaises(ValueError):
                        Simulator(board)

    def test_smoke_with_only_reset_external(self):
        board = build((BASE / "smoke/smoke.bin").read_bytes(), divider=4)
        audit(board)
        self.assertEqual(board["connectors"][0]["pins"]["3"], "GND")
        result = run(board)
        self.assertEqual(result["inputs"], ["RESET_N"])
        self.assertEqual((result["halt"], result["retired"]), ("poweroff", 63))
        self.assertEqual(result["uart"], "TTL32_OK\n")
        self.assertEqual(result["clock_edges"]["CLK"], result["clocks"])
        self.assertEqual(result["clock_edges"]["XO_OUT"], (result["clocks"] - 1) * 4 + 1)

    def test_sram_boot_with_rx(self):
        board = build(binary(BOOT), rx=True, dtb=TREE, scrub=False, divider=16)
        self.assertEqual(audit(board)["clock"]["cpu_hz"], 250_000)
        result = run(board)
        self.assertEqual(result["inputs"], ["RESET_N", "RX"])
        self.assertEqual((result["halt"], result["retired"]), ("poweroff", len(BOOT)))
        self.assertEqual(
            result["registers"][12:17], [0xEDFE0DD0, 0x09000000, len(TREE), 0, 0x00EDFE0D]
        )
        self.assertEqual(result["clock_edges"]["CLK"], result["clocks"])
        self.assertEqual(result["clock_edges"]["XO_OUT"], (result["clocks"] - 1) * 16 + 1)


if __name__ == "__main__":
    unittest.main()
