"""Exercise preview diagnostics with small, self-contained numerical fixtures."""
from copy import deepcopy
from hashlib import sha256
import itertools
import math
from pathlib import Path
import statistics
import struct
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import check_preview as preview


def summarize(rows):
    """Use the standard library's interpolated quantiles as an independent oracle."""
    values = [r["value"] for r in rows]
    p = statistics.quantiles(values, n=100, method="inclusive")
    return dict(min=min(values), max=max(values), mean=statistics.mean(values),
                stddev=statistics.pstdev(values), p05=p[4], p50=statistics.median(values),
                p95=p[94], passed=sum(r["pass"] for r in rows))


def study_report(spec, cases_for_temp, nominal):
    low, high = spec["lower"], spec["upper"]
    groups, rows, failures = [], [], set()
    for temp in spec["temperatures_c"]:
        cases = []
        for index, (parts, value) in enumerate(cases_for_temp(temp)):
            passed = low <= value <= high
            if not passed:
                failures.add(index)
            cases.append({"values_si": parts, "temperature_c": temp,
                          "value": value, "pass": passed})
        groups.append(dict(temperature_c=temp, summary=summarize(cases)))
        rows.extend(cases)
    temperatures = dict(combinations=len(cases), passed_at_all_temperatures=len(cases)-len(failures),
                        by_temperature=groups)
    ranked = sorted((row["value"], i) for i, row in enumerate(rows, 1))
    margin, limiting = min((min(v-low, high-v), i) for v, i in ranked)
    worst = dict(min_row=ranked[0][1], max_row=ranked[-1][1], limiting_row=limiting, margin=margin)
    data = dict(rows=rows, summary=summarize(rows), temperature_summary=temperatures,
                unit="V", nominal=nominal, worst_case=worst)
    return dict(study=spec, nominal=dict(analyses=[dict(kind="op", voltages_v=dict(out=[nominal]))]),
                study_result=data)


def hot_switch():
    parts = [dict(reference="VIN", parameter="DC", tolerance_pct=3.),
             dict(reference="S1", parameter="RON", tolerance_pct=30., tc_ppm_per_c=4000.),
             dict(reference="ILOAD", parameter="DC", tolerance_pct=10.)]
    spec = dict(kind="worst_case", parts=parts, temperatures_c=[-40, 27, 85], points=5, samples=None,
                seed=None, workers=4, probe="voltage", measure="last", lower=4.8, upper=5.2)

    def runs(temp):
        for current, resistance, supply in itertools.product([.9, .95, 1., 1.05, 1.1],
                                                             [.021, .0255, .03, .0345, .039],
                                                             [4.85, 4.925, 5., 5.075, 5.15]):
            ron = resistance * (1 + (temp - 27) * .004)
            yield [supply, ron, current], supply - ron * current

    return study_report(spec, runs, 4.97)


def matched_divider():
    parts = [dict(reference="R1", tolerance_pct=1.), dict(reference="R2", tolerance_pct=1.)]
    spec = dict(kind="monte_carlo", parts=parts, temperatures_c=[-40, 27, 85], samples=1024,
                seed=42, workers=4, probe="voltage", measure="last", lower=1.645, upper=1.655,
                correlation=[[1., .9], [.9, 1.]])

    def normal(index, col):
        def fraction(pos):
            stream = b"circuitcraft.uniform/1" + struct.pack(">III", 42, index, pos)
            bits = int.from_bytes(sha256(stream).digest()[:8], "big") >> 11
            return bits * 2.**-53
        return math.sqrt(-2 * math.log(1 - fraction(col))) * math.cos(2 * math.pi * fraction(col+1))

    standard = statistics.NormalDist()
    a = 2 * math.cos(math.radians(63))
    b = math.sqrt(1 - a*a)
    draws = []
    for i in range(1024):
        x = normal(i, 0)
        y = a*x + b*normal(i, 2)
        draws.append((9900 + 200*standard.cdf(x), 9900 + 200*standard.cdf(y)))

    def runs(temp):
        for first, second in draws:
            top = first * (1 + (temp-27)*50e-6)
            bottom = second * (1 + (temp-27)*55e-6)
            yield [top, bottom], 3.3 / (1 + top/bottom)

    return study_report(spec, runs, 1.65)


class NumericPreviewTests(unittest.TestCase):
    def test_axis_and_vector_require_finite_reals(self):
        self.assertEqual(preview.axis([-1, 0., 1]), 3)
        self.assertTrue(preview.vector([0., 1], 2))
        for value in [False, True, None, "0", [], [0.], math.inf, -math.inf, math.nan]:
            with self.subTest(value=value):
                self.assertFalse(preview.numeric(value))
                self.assertFalse(preview.vector([value], 1))
                with self.assertRaises(ValueError):
                    preview.axis([value])
        for axis in [[], [1., 1.], [1, 0], "12", [0] * (preview.LIMITS["max_points"] + 1)]:
            with self.subTest(count=len(axis)), self.assertRaises(ValueError):
                preview.axis(axis)

    def test_complex_samples_reject_bad_components_even_with_correct_row_count(self):
        ac = dict(kind="ac", frequency_hz=[10, 20], voltages_v={"out": [[1., 0.], [0., -1.]]},
                  currents_a={"V1": [[0., 0.], [.001, 0.]]})

        def solve():
            return preview.measure("solve", dict(analyses=[ac]), dict(samples=2))

        self.assertEqual(solve(), 2)
        for group in (ac["voltages_v"]["out"], ac["currents_a"]["V1"]):
            original = group[1]
            for bad in [None, False, 0, [1], [1, 0, 1], [None, 0], [0, False], ["1", 0],
                        [[0], 0], [math.inf, 0], [0, math.nan], {"re": 0, "im": 0}]:
                with self.subTest(sample=bad), self.assertRaises(ValueError):
                    group[1] = bad
                    solve()
            group[1] = original

    def test_real_waveform_rejects_boolean_null_and_complex_values(self):
        report = dict(time_s=[0, .1], voltages_v=dict(a=[0., 1]), currents_a=dict(b=[.01, .02]),
                      check=dict(samples=2))
        self.assertEqual(preview.measure("trace", report, report["check"]), 2)
        for bad in [True, False, None, [0, 0], math.nan, "0"]:
            with self.subTest(value=bad), self.assertRaises(ValueError):
                report["currents_a"]["b"][0] = bad
                preview.measure("trace", report, report["check"])

    def test_mixed_requires_ordered_in_range_integer_clock_indices(self):
        report = dict(time_s=[0, .2, .4], voltages_v=dict(a=[0., 1., 1.]), currents_a={},
                      tick_indices=[0, 2], digital=dict(q=[False, True]))
        check = dict(samples=3, ticks=2)
        self.assertEqual(preview.measure("mixed", report, check), 3)
        for bad in [[False, 2], [0, True], [0., 2], [0, None], [-1, 2], [2, 0], [1, 1],
                    [0, 3], [0], [], "02"]:
            with self.subTest(ticks=bad), self.assertRaises(ValueError):
                preview.measure("mixed", dict(report, tick_indices=bad), check)

    def test_mixed_requires_boolean_samples_for_every_signal(self):
        for wrong in [[0, 1], [True, 0.], [False, None], ["false", True], [], [False], "01", None]:
            d = dict(tick_indices=[0, 1], digital=dict(valid=[False, True], broken=wrong))
            with self.subTest(row=wrong), self.assertRaises(ValueError):
                preview.check_ticks(d, 2, 2)
        with self.assertRaises(ValueError):
            preview.check_ticks(dict(tick_indices=[0, 1], digital={}), 2, 2)

    def test_count_of_one_cannot_be_a_boolean_or_float(self):
        trace = dict(voltage=1, voltages_v=dict(a=[1]), currents_a={}, time_s=[0.])
        for wrong in (True, 1., "1"):
            with self.subTest(count=wrong):
                with self.assertRaises(ValueError):
                    preview.check_ticks(dict(tick_indices=[0], digital=dict(q=[True])), 1, wrong)
                with self.assertRaises(ValueError):
                    preview.measure("solve", dict(analyses=[dict(trace, kind="op")]), dict(samples=wrong))
                with self.assertRaises(ValueError):
                    preview.measure("trace", dict(trace, check=dict(samples=wrong)), dict(samples=1))

    def test_noise_period_and_frequency_response_vectors(self):
        noise = dict(kind="noise", frequency_hz=[20., 100.], gain=[2., 2.],
                     output_v_per_sqrt_hz=[2e-8, 1e-8], input_per_sqrt_hz=[1e-8, 5e-9],
                     output_rms_v=3e-6, input_rms=1.5e-6)
        self.assertEqual(preview.measure("solve", dict(analyses=[noise]), dict(samples=2)), 2)
        for key in ["gain", "output_v_per_sqrt_hz", "input_per_sqrt_hz", "output_rms_v", "input_rms"]:
            with self.subTest(key=key), self.assertRaises(ValueError):
                changed = dict(noise)
                changed[key] = True if "rms" in key else [0., None]
                preview.measure("solve", dict(analyses=[changed]), dict(samples=2))
        cycle = dict(time_s=[0., 1.], voltage_v=[2.4, 2.4], current_a=[1., 1.])
        self.assertEqual(preview.measure("periodic", dict(last_cycle=cycle), None), 2)
        for bad in [[1, True], [None, 1], [1, math.nan]]:
            with self.subTest(amps=bad), self.assertRaises(ValueError):
                preview.measure("periodic", dict(last_cycle=dict(cycle, current_a=bad)), None)
        zero = dict(frequency_hz=0., peak=0., phase_deg=None)
        self.assertEqual(preview.measure("spectrum", dict(bins=[zero]), None), 1)
        for bad in [dict(peak=.1), dict(peak=-1.), dict(peak=True), dict(phase_deg=False)]:
            with self.subTest(bin=bad), self.assertRaises(ValueError):
                preview.measure("spectrum", dict(bins=[dict(zero, **bad)]), None)
        for bad in [dict(gain_db=False), dict(phase_deg=None)]:
            point = dict(frequency_hz=100., gain_db=0., phase_deg=-90.)
            with self.subTest(point=bad), self.assertRaises(ValueError):
                preview.measure("stability", dict(points=[dict(point, **bad)]), None)


class HotSwitchTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.report = hot_switch()

    def check(self, report):
        return preview.study_checks("hot-switch.json", report)

    def test_125_unique_combinations_at_three_temperatures(self):
        result = self.check(self.report)
        self.assertEqual(result["combinations"], 125)
        self.assertEqual(result["passed_at_all_temperatures"], 123)
        self.assertEqual(result["passed_runs"], 373)
        self.assertEqual(result["failed_runs"], 2)
        self.assertAlmostEqual(result["min_v"], 4.7971472)
        self.assertAlmostEqual(result["max_v"], 5.1361652)

    def test_reject_forged_sample_voltage_temperature_flag_and_parameter(self):
        for key, bad in [("value", None), ("value", 0.), ("value", False), ("temperature_c", 27.),
                         ("pass", 1), ("pass", False), ("values_si", [4.85, 0., .9]),
                         ("values_si", [4.85, None, .9]), ("values_si", [4.85, .015372, True]),
                         ("values_si", [4.85, .015372]), ("values_si", [4.85, .015373, .9])]:
            changed = deepcopy(self.report)
            changed["study_result"]["rows"][0][key] = bad
            with self.subTest(key=key, value=bad), self.assertRaises(ValueError):
                self.check(changed)

    def test_reject_parameter_changes_even_if_voltage_and_statistics_are_identical(self):
        changed = deepcopy(self.report)
        row = changed["study_result"]["rows"][171]
        row["values_si"][1] *= 2
        row["values_si"][2] /= 2
        with self.assertRaisesRegex(ValueError, "study parameters"):
            self.check(changed)
        for key, bad in [("points", 7), ("seed", 0), ("temperatures_c", [85, 27, -40])]:
            with self.subTest(field=key), self.assertRaises(ValueError):
                self.check(dict(self.report, study=dict(self.report["study"], **{key: bad})))
        changed = deepcopy(self.report)
        changed["study"]["parts"][1]["tc_ppm_per_c"] = 0.
        with self.assertRaisesRegex(ValueError, "population"):
            self.check(changed)

    def test_reject_nominal_drift_and_forged_worst_case(self):
        for key in ["min_row", "max_row", "limiting_row", "margin"]:
            changed = deepcopy(self.report)
            changed["study_result"]["worst_case"][key] += 1
            with self.subTest(field=key), self.assertRaises(ValueError):
                self.check(changed)
        changed = deepcopy(self.report)
        changed["nominal"]["analyses"][0]["voltages_v"]["out"][0] = 4.7
        with self.assertRaisesRegex(ValueError, "nominal"):
            self.check(changed)

    def test_reject_forged_per_temperature_and_overall_statistics(self):
        for key in ["mean", "stddev", "min", "max", "p05", "p50", "p95", "passed"]:
            for index in [None, 0, 1, 2]:
                changed = deepcopy(self.report)
                data = changed["study_result"]
                if index is not None:
                    data = data["temperature_summary"]["by_temperature"][index]
                data["summary"][key] += 1
                with self.subTest(field=key, group=index), self.assertRaises(ValueError):
                    self.check(changed)

    def test_reject_missing_rows_moved_groups_and_changed_acceptance(self):
        for mutation in ("population", "all_temperatures", "temperature_order", "missing", "lower", "upper"):
            changed = deepcopy(self.report)
            data = changed["study_result"]
            summary = data["temperature_summary"]
            if mutation == "population":
                summary["combinations"] = 375
            elif mutation == "all_temperatures":
                summary["passed_at_all_temperatures"] = 125
            elif mutation == "temperature_order":
                summary["by_temperature"].reverse()
            elif mutation == "missing":
                data["rows"].pop()
            else:
                changed["study"][mutation] += .01
            with self.subTest(mutation=mutation), self.assertRaises(ValueError):
                self.check(changed)


class MatchedDividerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.report = matched_divider()

    def check(self, report):
        return preview.study_checks("matched-divider.json", report)

    def test_correlated_seed42_population_reused_across_temperatures(self):
        summary = self.check(self.report)
        self.assertEqual(summary["combinations"], 1024)
        self.assertEqual(summary["passed_at_all_temperatures"], 983)
        self.assertEqual(summary["failed_runs"], 103)

    def test_reject_different_correlation_seed_or_sample_size(self):
        for key, bad in [("correlation", [[1, .8], [.8, 1]]), ("seed", 41),
                         ("correlation", [[True, .9], [.9, True]]), ("samples", 2048)]:
            with self.subTest(field=key), self.assertRaisesRegex(ValueError, "population"):
                self.check(dict(self.report, study=dict(self.report["study"], **{key: bad})))

    def test_reject_temperature_drift_even_if_division_unchanged(self):
        changed = deepcopy(self.report)
        row = changed["study_result"]["rows"][-6]
        row["values_si"] = [v*1.000001 for v in row["values_si"]]
        with self.assertRaisesRegex(ValueError, "parameters"):
            self.check(changed)


if __name__ == "__main__":
    unittest.main()
