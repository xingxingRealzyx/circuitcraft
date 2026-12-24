"""Load checks on package pins, including the externally driven and XO boards."""

import copy
import json
import unittest
from unittest.mock import patch

from hc_cpu import build
from hc_load import loads
from hc_net import Circuit, G, V
from pins74 import digest


def fast_circuit():
    from hc_fast_catalog import FAST, models

    c = Circuit()
    c.parts.update(models())
    c.netlist["fast74_sha256"] = digest(FAST)
    return c


class LoadTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.board = build(b"\x13\0\0\0", rx=True, dtb=b"tree", scrub=False, divider=32)
        cls.report = loads(cls.board)

    def test_all_terminals_accounted(self):
        r = self.report
        info = r["summary"]
        self.assertEqual(
            sum(len(c["physical"]) for c in self.board["chips"]),
            sum(info[k] for k in ("signal_pins", "nc_pins", "rail_pins")),
        )
        self.assertEqual(info["nets"], len(r["net_pf"]))
        self.assertEqual(info["overloaded"], len({item["net"] for item in r["overloaded"]}))
        self.assertEqual(info["max_pf"], max(r["net_pf"].values()))
        self.assertEqual(r["net_pf"][info["max_net"]], info["max_pf"])
        self.assertFalse(any(n.startswith("NC_") or n in (V, G) for n in r["net_pf"]))
        self.assertFalse(any(row["kind"] == "undriven" for row in r["unknowns"]))
        for chip in self.board["chips"]:
            source = r["sources"][chip["model"]]
            self.assertEqual(source["mpn"], chip["mpn"])
            self.assertTrue(source["datasheet"].startswith("https://"))
        self.assertEqual(json.loads(json.dumps(r, allow_nan=False)), r)

    def test_four_pins_on_one_package(self):
        c = Circuit()
        c.drive("NET", "IN")
        # The same net drives four pins but only two gates inside a single IC.
        c.gates("74HC08", ["NET", "NET"], ["P", "Q"], ["NET", "NET"])
        board = c.finish(["IN"], ["P", "Q"])
        r = loads(board)
        self.assertEqual(r["net_pf"]["NET"], 50)
        self.assertFalse(r["overloaded"])
        c.drive("R", "NET")
        r = loads(c.finish(["IN"], ["P", "Q", "R"]))
        self.assertEqual(r["net_pf"]["NET"], 60)
        self.assertEqual(r["summary"]["overloaded"], 1)
        self.assertEqual(r["overloaded"][0]["net"], "NET")
        self.assertEqual(r["overloaded"][0]["limit_pf"], 50)
        self.assertFalse(r["overloaded"][0]["includes_unknown"])

    def test_legacy_load_report_needs_no_fast_catalog(self):
        c = Circuit()
        c.drive("NET", "IN")
        with patch.dict("sys.modules", {"hc_fast_catalog": None}):
            r = loads(c.finish(["IN"], ["NET"]))
        self.assertNotIn("74AC08", r["sources"])
        self.assertEqual(r["net_pf"]["IN"], 20)

    def test_fast_gate_load_uses_assumptions_instead_of_typicals(self):
        c = fast_circuit()
        c.gates("74AC08", ["IN"], ["AND"], [V])
        c.gates("74AC32", ["AND", "AND"], ["OR1", "OR2"], ["AND", "AND"])
        r = loads(c.finish(["IN"], ["OR1", "OR2"]))
        self.assertEqual(r["net_pf"]["AND"], 50)
        self.assertFalse(r["overloaded"])
        for name, ci in (("74AC08", 4.5), ("74AC32", 2.6), ("74ACT244", 2.5)):
            row = r["sources"][name]
            self.assertEqual(row["input_cap_typ_pf"], ci)
            self.assertNotIn("input_cap_max_pf", row)
            self.assertEqual(row["input_cap_assumed_pf"], 10)
            self.assertEqual(row["output_load_pf"], 50)
            self.assertEqual(row["input_transition_max_ns_per_v"], 8)
            self.assertEqual(row["test_input_rise_fall_max_ns"], 2.5)
            self.assertNotIn("alternate", row)
        unknown = next(row for row in r["unknowns"] if row["kind"] == "ac_act_input")
        self.assertEqual(unknown["nets"], ["AND", "IN"])
        c.gates("74AC32", ["AND"], ["OR3"], [G])
        r = loads(c.finish(["IN"], ["OR1", "OR2", "OR3"]))
        self.assertEqual(r["summary"]["overloaded_by_model"], {"74AC08": 1})
        self.assertEqual(r["overloaded"][0]["load_pf"], 60)
        self.assertTrue(r["overloaded"][0]["above_largest"])
        self.assertTrue(r["overloaded"][0]["includes_unknown"])

    def test_act_clock_and_logic_distribution(self):
        c = fast_circuit()
        for section, net in (("clock", "CLK_FAN"), ("logic_distribution", "LOGIC_FAN")):
            c.section = section
            pins = {f"A{i}": G for i in range(8)}
            pins.update({f"Y{i}": f"NC_{section}_{i}" for i in range(8)})
            # The second group is disabled. Its Y4 still loads the first group's Y0.
            pins.update({"A0": "IN", "/OE1": "EN_N", "/OE2": V, "Y0": net, "Y4": net})
            c.chip("74ACT244", pins)
        c.gates("74AC08", ["LOGIC_FAN"] * 2, ["X", "Y"], ["LOGIC_FAN"] * 2)
        r = loads(c.finish(["IN", "EN_N"], ["CLK_FAN", "X", "Y"]))
        self.assertEqual(set(r["clock_nets"]), {"CLK_FAN"})
        self.assertEqual(r["clock_nets"]["CLK_FAN"]["driver"], "U1.Y0")
        self.assertEqual(r["net_pf"]["CLK_FAN"], 20)
        self.assertEqual(r["net_pf"]["IN"], 30)
        self.assertEqual(r["net_pf"]["EN_N"], 30)
        self.assertEqual(r["sources"]["74ACT244"]["output_cap_typ_pf"], 8)
        unknown = next(row for row in r["unknowns"] if row["kind"] == "act_output")
        self.assertEqual(unknown["nets"], ["CLK_FAN", "LOGIC_FAN"])
        self.assertEqual(r["summary"]["overloaded_by_model"], {"74ACT244": 1})
        self.assertEqual(r["overloaded"][0]["drivers"], ["U2.Y0"])
        self.assertEqual(r["overloaded"][0]["load_pf"], 60)

    def test_full_board_budgets_both_buffer_trees(self):
        board = build(b"\x13\0\0\0", rx=True, dtb=b"tree", divider=32, fast=True)
        report = loads(board)
        self.assertEqual(report["clock_nets"].keys(), self.report["clock_nets"].keys())
        sections = set()
        for chip in board["chips"]:
            if chip["model"] != "74ACT244":
                continue
            sections.add(chip["section"])
            for pin, net in chip["pins"].items():
                if pin.startswith("Y") and not net.startswith("NC_"):
                    self.assertEqual(net in report["clock_nets"], chip["section"] == "clock")
                    self.assertLessEqual(report["net_pf"][net], 50, net)
        self.assertEqual(sections, {"clock", "logic_distribution"})
        for model in ("74AC08", "74AC32", "74ACT244"):
            self.assertNotIn(model, report["summary"]["overloaded_by_model"])

    def test_clock_budget(self):
        r = self.report
        self.assertEqual(r["reserve_overrides_pf"], {"XO_OUT": 5})
        self.assertEqual(r["clock_nets"]["XO_OUT"]["load_pf"], 15)
        self.assertIn("DIV_Q1", r["clock_nets"])
        self.assertIn("CLK", r["clock_nets"])
        for net, row in r["clock_nets"].items():
            self.assertLessEqual(row["receivers"], 4, net)
            self.assertLessEqual(row["load_pf"], row["limit_pf"], net)
        # A second probe-like input would exceed the oscillator rating.
        damaged = copy.deepcopy(self.board)
        chip = next(c for c in damaged["chips"] if c["model"] == "74HC04")
        chip["pins"]["1A"] = "XO_OUT"
        changed = loads(damaged)
        xo = next(row for row in changed["overloaded"] if row["net"] == "XO_OUT")
        self.assertEqual((xo["model"], xo["load_pf"], xo["limit_pf"]), ("OSC", 25, 15))

    def test_alternate_table_boundary(self):
        c = Circuit()
        net = c.sel("SEL", "A", "B")
        for i in range(14):
            c.drive(f"OUT{i}", net)
        r = loads(c.finish(["SEL", "A", "B"], []))
        self.assertEqual(r["net_pf"][net], 150)
        self.assertEqual(r["summary"]["overloaded"], 1)
        self.assertEqual(r["summary"]["above_largest"], 0)
        self.assertIn("sel_y", r["overloaded"][0]["alternate_150pf_paths"])
        c.drive("OUT14", net)
        r = loads(c.finish(["SEL", "A", "B"], []))
        self.assertEqual(r["summary"]["above_largest"], 1)
        self.assertFalse(r["overloaded"][0]["alternate_150pf_paths"])

    def test_parallel_memory(self):
        r = self.report
        flash = r["memory_buses"]["FLASH512K"]
        self.assertEqual((flash["shared_nets"], flash["max_devices"]), (32, 2))
        self.assertEqual(flash["max_load_pf"], 10 + 12 + 10)
        self.assertEqual(flash["access_overloaded"], 0)
        ram = r["memory_buses"]["SRAM512K"]
        self.assertEqual((ram["shared_nets"], ram["max_devices"]), (128, 8))
        self.assertEqual(ram["max_peer_pf"], 7 * 8)
        self.assertEqual(ram["max_load_pf"], 10 + 7 * 8 + 2 * 10)
        self.assertEqual((ram["access_limit_pf"], ram["z_limit_pf"]), (30, 5))
        self.assertEqual((ram["access_overloaded"], ram["z_overloaded"]), (128, 128))
        row = next(x for x in r["overloaded"] if x["net"] == "SRAM_0_DQ_0")
        self.assertEqual((row["model"], len(row["drivers"])), ("SRAM512K", 8))
        self.assertTrue(row["includes_unknown"])
        # During a write all eight SRAMs load the one HC245 output.
        write = row["other_drivers"][0]
        self.assertEqual(write["model"], "74HC245")
        self.assertEqual(write["load_pf"], 10 + 8 * 8 + 10)
        self.assertIn("data", write["alternate_150pf_paths"])
        self.assertNotIn("disable", write["alternate_150pf_paths"])

    def test_shared_register_bus_and_external_source(self):
        board = build(b"\x13\0\0\0")
        r = loads(board)
        unknowns = {item["kind"]: item for item in r["unknowns"]}
        self.assertIn("CLK", unknowns["external_source"]["nets"])
        self.assertIn("RB0", unknowns["tristate_output"]["nets"])
        self.assertIn("RB0", unknowns["transceiver_io"]["nets"])
        self.assertEqual(unknowns["tristate_output"]["assumed_pf"], 10)
        self.assertFalse(r["reserve_overrides_pf"])
        self.assertFalse(r["memory_buses"])
        row = next(x for x in r["overloaded"] if x["net"] == "RB0")
        self.assertFalse(row["alternate_150pf_paths"])

    def test_unknown_component_and_pin(self):
        c = Circuit()
        c.drive("SIGNAL", "IN")
        board = c.finish(["IN"], ["SIGNAL"])
        chip = board["chips"][0]
        chip["mpn"] = "unrated replacement"
        with self.assertRaisesRegex(ValueError, "mpn"):
            loads(board)
        chip["pins"]["NONEXISTENT"] = "SIGNAL"
        with self.assertRaisesRegex(ValueError, "terminal"):
            loads(board)


if __name__ == "__main__":
    unittest.main()
