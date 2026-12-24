"""Small wired fixtures, including the original register and bus packages."""

import json
import unittest

from hc_audit import audit, header
from hc_net import Circuit
from pins74 import G, V, generate, nets


def simple():
    c = Circuit()
    c.dff("Q", V, "CLK")
    return c.finish(["CLK", "RESET_N"], ["Q"])


def with_host(rx):
    c = Circuit()
    c.dff("TX", "RX" if rx else V, "CLK")
    board = c.finish(["CLK", "RESET_N"] + (["RX"] if rx else []), ["TX"])
    board["connectors"] = [header(rx)]
    return board


def datapath():
    base = generate()
    c = Circuit(base)
    c.dff("Q", V, "CLK")
    # Replace the original testbench control pins with physical gate outputs.
    for name in base["ports"]["inputs"]:
        c.drive(name, "Q")
    # Provide an external-bus response only in the receive direction.
    c.transceiver([G] * 32, nets("DB"), "DIR")
    return c.finish(["CLK", "RESET_N"], base["ports"]["outputs"])


class Audit(unittest.TestCase):
    def test_full_datapath(self):
        board = datapath()
        report = audit(board)
        self.assertEqual(json.loads(json.dumps(report)), report)
        self.assertEqual(report["shared_nets"], 96)
        self.assertEqual(report["pins"], report["ic_pins"] + 2 * len(board["passives"]))
        self.assertEqual(report["bom"]["74HC74"]["part_id"], "C6762")
        self.assertEqual(report["bom"]["100nF"]["quantity"], len(board["chips"]))
        self.assertEqual(report["bom"]["10k"]["quantity"], 96)
        self.assertEqual(
            sum(row["quantity"] for row in report["bom"].values()),
            len(board["chips"]) + len(board["passives"]),
        )

    def test_loads_are_physical_pins_not_packages(self):
        c = Circuit()
        c.dff("Q", V, "CLK")
        c.gates("74HC08", ["Q"] * 51, nets("Y", 51), ["Q"] * 51)
        report = audit(c.finish(["CLK", "RESET_N"], nets("Y", 51)))
        self.assertEqual(report["warnings"], [{"kind": "high_fanout", "net": "Q", "fanout": 102}])
        self.assertEqual(report["fanout"]["histogram"], {"1": 2, "102": 1})
        self.assertEqual(report["fanout"]["top"][0], {"net": "Q", "fanout": 102})

    def test_reverse_input_must_have_a_driver(self):
        board = datapath()
        # The DB0 bias resistor and the very same 245 pin cannot source a read.
        board["chips"][-4]["pins"]["B1"] = "NC_DISCONNECTED"
        with self.assertRaisesRegex(ValueError, "floating input .* DB0"):
            audit(board)

    def test_fixed_reverse_direction(self):
        c = Circuit()
        c.transceiver(nets("RET"), ["CLK"] * 32, "RESET_N", direction=G)
        board = c.finish(["CLK", "RESET_N"], nets("RET"))
        self.assertEqual(audit(board)["fanout"]["max"], 32)
        board["chips"][0]["pins"]["B4"] = "OPEN"
        with self.assertRaisesRegex(ValueError, "floating input U1.B4"):
            audit(board)

    def test_shared_buses_still_reject_shorts(self):
        board = datapath()
        bus = board["chips"][-4]["pins"]
        bus["B2"] = "DB0"
        with self.assertRaisesRegex(ValueError, "co-enabled drivers on DB0"):
            audit(board)
        bus["B2"] = "DB1"
        bus["/OE"] = G
        with self.assertRaisesRegex(ValueError, "co-enabled drivers on DB0"):
            audit(board)
        bus["/OE"] = "DIR"
        board["passives"] = [p for p in board["passives"] if p["ref"] != "R65"]
        with self.assertRaisesRegex(ValueError, "without bus bias on DB0"):
            audit(board)

    def test_pin_errors(self):
        for key, net, message in [
            ("VCC", G, "supply"),
            ("1D", "OPEN", "floating input"),
            ("1D", "", "invalid net"),
            ("1Q", V, "output drives VCC"),
            ("1Q", "CLK", "output drives CLK"),
            ("1Q", "OTHER", "undriven output"),
            ("2Q", "Q", "multiple drivers"),
            ("1D", "NC_U1_2Q", "no-connect"),
        ]:
            with self.subTest(key=key, net=net):
                board = simple()
                board["chips"][0]["pins"][key] = net
                with self.assertRaisesRegex(ValueError, message):
                    audit(board)

    def test_sources_and_passives(self):
        for field in ("parts_sha256", "hc74_sha256"):
            board = simple()
            del board[field]
            with self.assertRaisesRegex(ValueError, field):
                audit(board)
        for kind, key, value, message in [
            ("chips", "physical", [], "pin mismatch"),
            ("chips", "footprint", "DIP14", "part mismatch"),
            ("passives", "part_id", "C1", "part mismatch"),
            ("passives", "near", "U2", "invalid bypass"),
            ("passives", "ref", "U1", "duplicate reference"),
        ]:
            board = simple()
            board[kind][0][key] = value
            with self.assertRaisesRegex(ValueError, message):
                audit(board)
        board = simple()
        board["passives"].clear()
        with self.assertRaisesRegex(ValueError, "missing bypass"):
            audit(board)

    def test_no_other_inputs(self):
        for field in ("inputs", "inout"):
            board = simple()
            board["ports"][field].append("EXTRA")
            with self.assertRaisesRegex(ValueError, "only CLK"):
                audit(board)
        board = simple()
        board["ports"]["inputs"].append("RX")
        with self.assertRaisesRegex(ValueError, "unused external input RX"):
            audit(board)

    def test_optional_host_with_and_without_receive(self):
        for rx in (False, True):
            board = with_host(rx)
            report = audit(board)
            self.assertEqual(report["connectors"], 1)
            self.assertEqual(report["pins"], 14 + 2 + 6)
            self.assertEqual(report["bom"]["1x6"]["part_id"], "C2905416")
            self.assertEqual(report["bom"]["1x6"]["quantity"], 1)
            self.assertEqual(
                board["connectors"][0]["pins"],
                {
                    "1": "VCC",
                    "2": "GND",
                    "3": "CLK",
                    "4": "RESET_N",
                    "5": "TX",
                    "6": "RX" if rx else "GND",
                },
            )
            board["connectors"] = [header(not rx)]
            with self.assertRaisesRegex(ValueError, "header mismatch"):
                audit(board)
            del board["connectors"]
            self.assertEqual(audit(board)["connectors"], 0)

    def test_header_errors(self):
        for key, value, message in (
            ("ref", "J2", "header mismatch"),
            ("mpn", "generic", "part mismatch"),
            ("footprint", "HDR", "part mismatch"),
            ("part_id", "C1", "part mismatch"),
            ("model", "2x3", "unknown part"),
            ("pins", {}, "header mismatch"),
        ):
            with self.subTest(key=key):
                board = with_host(False)
                board["connectors"][0][key] = value
                with self.assertRaisesRegex(ValueError, message):
                    audit(board)
        board = with_host(True)
        board["ports"]["outputs"].clear()
        with self.assertRaisesRegex(ValueError, "requires TX output"):
            audit(board)


if __name__ == "__main__":
    unittest.main()
