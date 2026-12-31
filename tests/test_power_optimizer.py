"""Discrete component selection and optimizer safety. No TI files required."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/"tools"))
from check_power_optimizer import CRITERIA, POINTS, STRESS, optimize, violations
from power_optimizer import (BASELINE, PREVIOUS, ORIGINAL, Design, allowed, candidates, estimates,
                             inspect_options, neighbors, seeds)
from power_sweep import LOOP_STRESSES, NOMINAL, stimulus


def trial(ok=True, rms=.001, peak=3.33):
    metrics = dict(criteria=dict.fromkeys(CRITERIA, True), status="PASS" if ok else "FAIL",
                   score=.1, peak_v=peak, ripple_v=.002)
    metrics["criteria"]["peak"] = ok
    return dict(native=metrics, reference=metrics, difference={"out": dict(rms=rms, max_abs=.01)})


def good_loop(*args):
    return dict(screening_pass=True, unity=dict(hz=10000, phase_margin_deg=60), both_margins_pass=False)


def search(evaluate, inject=good_loop, rounds=2):
    with ThreadPoolExecutor(max_workers=2) as pool:
        return optimize(rounds, pool, evaluate, inject)


class TestPowerOptimizer(unittest.TestCase):
    def test_exact_original_and_changed_fixture(self):
        # Identically named parts in the vendor text must not be edited.
        model = b"* C2 out 0 10u\nR1 out divh 887k"
        for c in POINTS:
            for d in (BASELINE, PREVIOUS):
                self.assertEqual(d.request("in out", model, c), stimulus("in out", model, d.pf, *c))
        d = Design(1.5, (10, 22), (1000,), (178,), 33)
        req = d.request("in out", model, STRESS, 10, -.5)
        head, tail = req["netlist"].rsplit("\nV1 in 0 PWL(", 1)
        self.assertIn(model.decode(), head)
        for line in ("R1 sense fb 1010k", "R3 fb 0 176.22k", "L1 sw1 sw2 1.2u",
                     "C2 out 0 9u", "C3 out 0 19.8u", "C5 sense fb 31.35p", "C4 vina 0 0.1u"):
            self.assertIn(line, tail.splitlines())
        self.assertNotIn("divh", tail)
        self.assertNotIn("divl", tail)
        self.assertEqual(d.parts(), dict(L1="C167217", C2="C380331", C3="C380338",
                                         R1="C22935", R3="C22823", C5="C1663"))
        self.assertNotIn("C5", BASELINE.parts())

    def test_nominals_and_constraints(self):
        with self.assertRaisesRegex(ValueError, "incorrect optimizer part"):
            inspect_options(lambda p: dict(part=dict(part_id=p), nominal=dict(part_id="other")))
        self.assertFalse(allowed(Design(2.2, (10, 10), (887,), (10,), 47)))
        self.assertFalse(allowed(Design(2.2, (5, 5), *ORIGINAL, 47)))
        self.assertFalse(allowed(Design(.5, (10, 10), *ORIGINAL, 47)))
        self.assertAlmostEqual(estimates(PREVIOUS)["feedforward_target_pf"], 2200/897)
        options = list(candidates())
        self.assertEqual(len(options), len({d.key for d in options}))
        self.assertNotIn(PREVIOUS, options)
        initial = seeds(options)
        self.assertEqual(len(initial), 4)
        self.assertTrue(all(allowed(d) and d.parts() for d in options))
        for attr in ("uf", "uh", "pf", "high", "low"):
            self.assertGreater(len({getattr(d, attr) for d in initial}), 1)
        changed = neighbors(initial[0], options, set(initial), ["ripple"])
        self.assertEqual(len(changed), 4)
        self.assertFalse(set(initial) & set(changed))
        self.assertGreater(sum(changed[0].uf), sum(initial[0].uf))
        self.assertLess(sum(neighbors(initial[0], options, set(initial), ["loop"])[0].uf), sum(initial[0].uf))

    def test_no_promotion_without_evidence(self):
        self.assertEqual(violations({}), ["incomplete"])
        partial = trial()
        del partial["native"]["criteria"]["startup"]
        self.assertIn("incomplete", violations(partial))
        self.assertIn("agreement", violations(trial(rms=.00331)))
        self.assertNotIn("agreement", violations(trial(ok=False)))
        failed = search(lambda *_: {})
        self.assertEqual(failed["status"], "HOLD")
        self.assertIsNone(failed["selected"])
        self.assertFalse(failed["template_changed"])
        self.assertEqual(len(failed["rounds"]), 2)

    def test_approved_baseline_is_left_untouched(self):
        report = search(lambda *_: trial())
        self.assertEqual(report["status"], "BASELINE_PASS")
        self.assertEqual(report["rounds"], [])
        self.assertEqual(len(report["records"]), 18)
        self.assertIsNone(report["selected"])

    def test_retry_includes_worst_corner_then_checks_full_set(self):
        initial = seeds(list(candidates()))
        worst = LOOP_STRESSES[1]
        def point(d, c, step):
            if d in (BASELINE, PREVIOUS):
                return trial(ok=False)
            return trial(rms=.009 if d in initial and c == worst else .001)
        report = search(point)
        first, second = report["rounds"]
        self.assertEqual(first["summary"]["agreement"], 15)
        self.assertFalse(first["summary"]["transient_pass"])
        self.assertEqual(second["probes"], [STRESS, worst])
        self.assertEqual(second["summary"]["agreement"], 16)
        self.assertEqual(report["selected"], second["design"])
        self.assertFalse(report["template_changed"])
        self.assertEqual(report["status"], "SCREEN_PASS")
        self.assertFalse(second["summary"]["both_margins_pass"])

    def test_failed_refinement_or_loop_cannot_win(self):
        def point(d, c, step):
            return trial(ok=d not in (BASELINE, PREVIOUS), peak=3.34 if step == 10 else 3.33)
        report = search(point, rounds=1)
        self.assertIn("refinement", report["rounds"][0]["faults"])
        self.assertIsNone(report["selected"])
        report = search(lambda d, *_: trial(ok=d not in (BASELINE, PREVIOUS)),
                        lambda *_: dict(screening_pass=False), rounds=1)
        self.assertEqual(report["rounds"][0]["faults"], ["loop"])
        self.assertEqual(report["status"], "HOLD")
        self.assertIsNone(report["selected"])
