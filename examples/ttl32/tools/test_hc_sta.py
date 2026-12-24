"""Clock/path regressions without proprietary or downloaded boot images."""

import unittest
from collections import Counter
from types import SimpleNamespace

from hc_cpu import build
from hc_load import loads
from hc_sta import Screen, analyze, choose
from test_hc_backplane import BOOT, TREE, binary


class Timing(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.board = build(binary(BOOT), rx=True, dtb=TREE, divider=32)
        cls.report = analyze(cls.board)

    def test_coverage(self):
        r = self.report
        self.assertFalse(r["physical_signoff"])
        self.assertEqual(r["packages"], len(self.board["chips"]))
        self.assertEqual(r["state_count"], len(self.board["states"]))
        self.assertEqual(r["memory_packages"], 136)
        self.assertEqual(
            r["register_inputs"],
            r["screened_register_inputs"] + sum(r["excluded_register_inputs"].values()),
        )
        self.assertEqual(set(r["excluded_register_inputs"]), {"GND", "VCC", "RX"})
        rows = Counter(row["kind"] for row in r["endpoints"])
        self.assertEqual(rows["sram_data"], 128 * 8)
        self.assertEqual(rows["sram_address"], 128 * 19)
        self.assertEqual(rows["memory_cycle"], 136)
        self.assertEqual(rows["write_pulse"], 4)
        self.assertEqual(rows["clock_pulse"] + rows["write_pulse"], r["clock_nets"])
        self.assertTrue(r["hold_unproven"] and r["release_to_z"] and r["async_arrival_ns"])
        self.assertFalse(any(v.startswith("MEM_PRESCALE_") for v in r["loads"]["net_pf"]))

    def test_physical_budget(self):
        r = self.report
        self.assertEqual(r["recommended_divider"], 32)
        self.assertEqual(r["negative_slack"], 0)
        critical = r["critical"]
        self.assertEqual(critical["period_ns"], max(a["period_ns"] for a in r["endpoints"]))
        self.assertEqual(critical["path"][0], "CLK")
        self.assertNotEqual(critical["launch"], critical["capture"])
        self.assertEqual(
            critical["period_ns"],
            2 * (critical["arrival_ns"] + critical["requirement_ns"] + r["divider_uncertainty_ns"]),
        )
        self.assertGreater(r["loads"]["summary"]["above_largest"], 0)
        self.assertEqual(r["loads"]["net_pf"]["XO_OUT"], 15)

    def test_faster_divider_fails(self):
        fast = analyze(build(binary(BOOT), rx=True, dtb=TREE, divider=16))
        self.assertGreater(fast["negative_slack"], 0)
        self.assertGreater(fast["recommended_divider"], 16)
        self.assertGreater(choose(4000000, 30, 3200), choose(4000000, 0, 3200))

    def test_load_table_applies_before_arc_construction(self):
        data = loads(self.board)
        chip = next(
            c
            for c in self.board["chips"]
            if c["model"] == "74HC157" and c["pins"]["1A"] not in ("GND", "VCC")
        )
        y = chip["pins"]["1Y"]

        def delay(pf):
            data["net_pf"][y] = pf
            return next(
                a[1] for a in Screen(self.board, data).arcs[y] if a[2] == chip["ref"] + ".1A>1Y"
            )

        self.assertEqual(delay(51) - delay(50), 9)

    def test_fast_setup_pins_and_structural_comparison(self):
        r = analyze(build(binary(BOOT), rx=True, dtb=TREE, divider=16, fast=True))
        old = r["structural"]
        self.assertEqual((old["period_ns"], old["negative_slack"]), (4038, 6))
        self.assertEqual((r["negative_slack"], r["recommended_divider"]), (0, 16))
        self.assertEqual(r["critical"]["kind"], "gate_control")
        self.assertEqual(r["state_predecessors"]["S_R0"], ["S_R0_SET"])
        self.assertTrue(r["state_refinement"])
        self.assertIn("IR_CLK", r["state_strobes"]["S_FETCH_DATA"]["fall"])
        self.assertNotIn("IR_CLK", r["state_strobes"]["S_R0"]["fall"])
        self.assertTrue(r["side_inputs"])
        self.assertTrue(any(row["deferred"] for row in r["endpoints"]))
        baseline = {(row["kind"], row["sink"]): row for row in old["endpoints"]}
        self.assertEqual(len(baseline), len(r["endpoints"]))
        period = 1e9 / r["clock"]["cpu_hz"] / (1 + r["clock"]["tolerance_ppm"] / 1e6)
        for row in r["endpoints"]:
            prior = baseline.pop((row["kind"], row["sink"]))
            self.assertLessEqual(row["period_ns"], prior["period_ns"])
            if row["kind"] not in {"register", "sram_data", "sram_address", "sram_select"}:
                self.assertEqual(row, prior)
            if row["deferred"]:
                self.assertNotEqual(row["launch"], row["capture"])
                self.assertEqual(row["cycles"], 1)
            self.assertEqual(row["slack_ns"], round((period - row["period_ns"]) * row["cycles"], 2))
        self.assertFalse(baseline)

    def test_symbolic_d_and_ambiguous_controls(self):
        # Unknown D admits every predecessor. Unknown clear admits no
        # refinement. Names are deliberately unrelated to the CPU states.
        s = Screen.__new__(Screen)
        s.net = SimpleNamespace(
            states=["a", "b"],
            sources={q: [("ff", q, "GND", False)] for q in ("a", "b")},
            groups=[(("CLK", "VCC", "VCC"), [("a", "RX"), ("b", "a")])],
        )
        self.assertEqual(s.predecessors(), {"a": {"a", "b"}, "b": {"a"}})
        s.net.groups[0] = (("CLK", "RX", "VCC"), s.net.groups[0][1])
        self.assertEqual(s.predecessors(), {})
        for rail in ("GND", "VCC"):
            s.net.groups[0] = (("CLK", "VCC", "VCC"), [("a", rail), ("b", rail)])
            self.assertEqual(s.predecessors(), {})

    def test_transition_window_and_side_inputs(self):
        s = Screen.__new__(Screen)
        s.strobes = {"one", "two", "three", "other"}
        s.pred = {"c": {"a", "b"}}
        s.active_by_state = {("a", 0): {"one"}, ("b", 0): {"two"}, ("c", 1): {"three"}}
        s.side_inputs = {
            "and_external": ("d", 1),
            "and_predecessor": ("a", 1),
            "and_current": ("c", 1),
            "or_current": ("c", 0),
        }
        self.assertEqual(s.constraints("c", 0), ({"three"}, {"and_external"}))
        self.assertEqual(s.constraints("c", 1), ({"one", "two"}, {"and_external"}))
        s.pred["c"] = {"c"}
        self.assertEqual(
            s.constraints("c", 0)[1], {"and_external", "and_predecessor", "or_current"}
        )
        s.pred["c"] = set()
        self.assertEqual(s.constraints("c", 1), (s.strobes, set()))
        self.assertEqual(s.constraints("c", 0), ({"three"}, set()))
        s.pred = {}
        self.assertEqual(s.constraints("c", 0), (s.strobes, set()))

    def test_live_half_cycle_survives_longer_deferred_path(self):
        s = Screen(self.board, loads(self.board))
        state = s.net.states[0]
        s.pred = {state: {state}}
        s.active_by_state = {(state, 1): {"live"}}
        s.uncertainty = 0
        s.tree = {"live": (60, ("live",)), "old": (100, ("old",))}
        s.edges = {"live": {1}, "old": {1}}
        s.regs = [("capture", "data", "sink", {"setup": 0})]
        s.arcs = {}
        s.launch = {"data": [("live", 0, "live.Q", "GND"), ("old", 0, "old.Q", "GND")]}
        s.asynchronous, s.mem, s.ports, s.release = set(), [], [], []
        s.measure(state, 0, {"capture"})
        key = ("register", "sink")
        self.assertEqual(s.worst[key]["period_ns"], 200)
        self.assertEqual(s.conditioned[key]["period_ns"], 120)
        self.assertEqual(s.conditioned[key]["path"][-1], "live.Q")
        self.assertEqual(s.conditioned[key]["cycles"], 0.5)
