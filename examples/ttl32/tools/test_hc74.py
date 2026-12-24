"""Package-level and wired regressions for the TTL32 sequencer flip-flops."""

import hashlib
import json
import unittest

from check74 import HC74, MODELS, Simulator, X, Z, hc74_channel


def divider():
    """Two cascaded divide-by-two stages. Only the clock and reset come from outside."""
    raw = HC74.read_bytes()
    model = json.loads(raw)
    pins = {
        "/1CLR": "RESET_N",
        "1D": "NQ1",
        "1CLK": "CLK",
        "/1PRE": "VCC",
        "1Q": "Q1",
        "/1Q": "NQ1",
        "GND": "GND",
        "/2Q": "NQ2",
        "2Q": "Q2",
        "/2PRE": "VCC",
        "2CLK": "NQ1",
        "2D": "NQ2",
        "/2CLR": "RESET_N",
        "VCC": "VCC",
    }
    chip = {
        "ref": "U1",
        "model": "74HC74",
        "physical": list(pins),
        "pins": pins,
        **{key: model[key] for key in ("mpn", "part_id", "footprint")},
    }
    return {
        "chips": [chip],
        "passives": [],
        "parts_sha256": hashlib.sha256(MODELS.read_bytes()).hexdigest(),
        "hc74_sha256": hashlib.sha256(raw).hexdigest(),
        "ports": {"inputs": ["CLK", "RESET_N"], "outputs": ["Q1", "Q2"], "inout": []},
    }


class TestHC74(unittest.TestCase):
    def test_async_inputs_override_clock_and_data(self):
        # TI SCLS094F, table 8-1. Cover both clocks and unresolved data.
        ff = hc74_channel()
        for pre, clr, pair in [(0, 1, (1, 0)), (1, 0, (0, 1)), (0, 0, (1, 1))]:
            for data in [0, 1, X, Z]:
                for clk in [0, 1, X, Z]:
                    self.assertEqual(ff(clr, data, clk, pre), pair)

    def test_unknown_start_capture_and_hold(self):
        ff = hc74_channel()
        self.assertEqual(ff(1, 0, 0, 1), (X, X))
        self.assertEqual(ff(1, 1, 1, 1), (1, 0))
        self.assertEqual(ff(1, 0, 1, 1), (1, 0))
        self.assertEqual(ff(1, 0, 0, 1), (1, 0))
        self.assertEqual(ff(1, 0, 1, 1), (0, 1))
        self.assertEqual(ff(0, 1, 1, 1), (0, 1))
        self.assertEqual(ff(1, 1, 1, 1), (0, 1))

    def test_forbidden_release_and_unknowns(self):
        ff = hc74_channel()
        for u in [X, Z]:
            self.assertEqual(ff(0, 1, 0, 0), (1, 1))
            self.assertEqual(ff(1, 1, 1, 1), (X, X))
            self.assertEqual(ff(0, 1, 0, 1), (0, 1))
            self.assertEqual(ff(1, u, 1, 1), (X, X))
            self.assertEqual(ff(1, 1, 0, 0), (1, 0))
            self.assertEqual(ff(1, 0, u, 1), (X, X))
            self.assertEqual(ff(1, 0, 1, 1), (X, X))
            self.assertEqual(ff(0, 1, 0, 1), (0, 1))
            self.assertEqual(ff(1, 1, 0, u), (X, X))

    def test_chip_drives_clock_and_data(self):
        sim = Simulator(divider())
        self.assertEqual((sim.v["Q2"], sim.v["Q1"]), (0, 0))
        sim.step(RESET_N=1)
        for i in range(1, 8):
            sim.pulse("CLK")
            self.assertEqual((sim.v["Q2"], sim.v["Q1"]), ((i >> 1) & 1, i & 1))
        sim.step(RESET_N=0)
        self.assertEqual((sim.v["Q2"], sim.v["Q1"]), (0, 0))
        with self.assertRaisesRegex(ValueError, "not a testbench port"):
            sim.step(NQ1=1)

    def test_unconnected_reset_does_not_initialize_storage(self):
        board = divider()
        board["chips"][0]["pins"]["/2CLR"] = "VCC"
        sim = Simulator(board)
        self.assertEqual((sim.v["Q2"], sim.v["Q1"]), (X, 0))

    def test_digests_and_pin_order(self):
        for field in ["parts_sha256", "hc74_sha256"]:
            board = divider()
            board[field] = "0" * 64
            with self.assertRaisesRegex(ValueError, "regenerate"):
                Simulator(board)
        board = divider()
        del board["hc74_sha256"]
        with self.assertRaisesRegex(ValueError, "74HC74 pin"):
            Simulator(board)
        board = divider()
        board["chips"][0]["physical"].reverse()
        with self.assertRaisesRegex(ValueError, "pin mismatch"):
            Simulator(board)

    def test_even_equal_level_drivers_are_a_fault(self):
        board = divider()
        board["chips"][0]["pins"]["2Q"] = "Q1"
        board["ports"]["outputs"] = ["Q1"]
        board["passives"] = [{"section": "weak_low", "pins": {"1": "Q1", "2": "GND"}}]
        with self.assertRaisesRegex(ValueError, "unsafe initial conditions"):
            Simulator(board)


if __name__ == "__main__":
    unittest.main()
