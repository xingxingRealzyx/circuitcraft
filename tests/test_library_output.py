"""Synthetic templates and traces only. The private library is not required."""
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import check_library_output as output


def row(pid, ref, *nets):
    return dict(part_id=pid, ref=ref, pins={str(i + 1): n for i, n in enumerate(nets)})


def example(family="buck"):
    labels = {"buck": ["VIN", "GND", "SW"], "boost": ["VIN", "GND", "SW"],
              "buck_boost": ["VIN", "GND", "SW1", "SW2", "VOUT"], "ldo": ["VIN", "GND", "VOUT"]}[family]
    main = row("chip", "U1", *labels)
    rows = [main, row("cap", "C1", "VOUT", "GND"), row("cap", "C2", "GND", "VOUT"),
            row("cap", "Cin", "VIN", "GND"), row("cap", "Cfb", "VOUT", "FB")]
    if family != "ldo":
        rows.append(row("choke", "L1", *sorted(output.PATH[family])))
    if family == "boost":
        rows.append(row("diode", "D1", "VOUT", "SW"))
    inputs = {k: dict(default=v, min=v, max=v, unit=u) for k, v, u in
              [("vin", 1 if family == "boost" else 5, "V"), ("vout", 3, "V"), ("iout", .2, "A")]}
    app = dict(part_id="chip", template=dict(state="reviewed", ports=["VIN", "VOUT", "GND"],
                                              inputs=inputs, parts=rows))
    category = next(k for k, v in output.FAMILIES.items() if v == family)
    symbols = dict(chip=dict(symbol_kind="ic", pin_names=main["pins"].copy(),
                             category="集成电路/电源管理/" + category),
                   cap=dict(symbol_kind="capacitor", nominal_si=1e-6, pin_names={"1": "1", "2": "2"}),
                   choke=dict(symbol_kind="inductor"),
                   diode=dict(symbol_kind="diode", pin_names={"1": "C", "2": "A"}))
    return app, symbols


def fixture(app, symbols):
    return output.extract(app, *output.candidate(app, symbols), symbols)


class OutputNetworks(unittest.TestCase):
    def test_families_and_only_direct_caps(self):
        for family in output.FAMILIES.values():
            with self.subTest(family=family):
                bank = fixture(*example(family))
                self.assertEqual(bank["family"], family)
                self.assertEqual(bank["capacitance_f"], 2e-6)
                self.assertEqual([c["ref"] for c in bank["capacitors"]], ["C1", "C2"])

    def test_boost_requires_output_or_correct_rectifier(self):
        app, symbols = example("boost")
        rows = app["template"]["parts"]
        rows[-1]["pins"] = {"1": "SW", "2": "VOUT"}
        with self.assertRaisesRegex(output.Skip, "wrong_rectifier_direction"):
            fixture(app, symbols)
        rows.pop()
        symbols["chip"]["pin_names"]["4"] = "FB"
        rows[0]["pins"]["4"] = "VOUT"
        with self.assertRaisesRegex(output.Skip, "missing_boost_rectifier"):
            fixture(app, symbols)
        symbols["chip"]["pin_names"]["4"] = "OUT"
        self.assertEqual(fixture(app, symbols)["family"], "boost")

    def test_wrong_inductor_and_controller(self):
        for family in ("buck", "boost", "buck_boost"):
            app, symbols = example(family)
            rows = app["template"]["parts"]
            rows[5]["pins"]["1"] = "GND"
            with self.assertRaisesRegex(output.Skip, "wrong_inductor_path"):
                fixture(app, symbols)
            app, symbols = example(family)
            app["template"]["parts"][0]["pins"]["3"] = "EN"
            with self.assertRaisesRegex(output.Skip, "controller_sw"):
                fixture(app, symbols)
        app, symbols = example("ldo")
        symbols["chip"]["pin_names"]["3"] = "SENSE"
        with self.assertRaisesRegex(output.Skip, "controller_vout_mismatch"):
            fixture(app, symbols)

    def test_filtered_analog_input_cannot_replace_power_input(self):
        app, symbols = example("buck_boost")
        pins = app["template"]["parts"][0]["pins"]
        pins["6"] = symbols["chip"]["pin_names"]["6"] = "VINA"
        self.assertEqual(fixture(app, symbols)["family"], "buck_boost")
        pins["1"] = "VINA"
        with self.assertRaisesRegex(output.Skip, "controller_vin_mismatch"):
            fixture(app, symbols)

    def test_polarity_and_missing_bank(self):
        app, symbols = example()
        symbols["cap"]["pin_names"] = {"1": "+", "2": "-"}
        with self.assertRaisesRegex(output.Skip, "unsupported_capacitor_polarity"):
            fixture(app, symbols)
        del app["template"]["parts"][1:3]
        with self.assertRaisesRegex(output.Skip, "no_direct_output_capacitor"):
            fixture(app, symbols)

    def test_reject_choice_missing_input_and_bad_units(self):
        app, symbols = example()
        t = app["template"]
        t["parts"][1]["select"] = {}
        with self.assertRaisesRegex(output.Skip, "selection_required"):
            fixture(app, symbols)
        del t["parts"][1]["select"]
        t["inputs"]["iout"]["unit"] = "mA"
        with self.assertRaisesRegex(output.Skip, "invalid_iout"):
            fixture(app, symbols)
        del t["inputs"]["iout"]
        with self.assertRaisesRegex(output.Skip, "missing_iout"):
            fixture(app, symbols)
        t["state"] = "draft"
        with self.assertRaisesRegex(output.Skip, "not_reviewed"):
            fixture(app, symbols)

    def test_inspect_rejects_changed_pin(self):
        with patch.object(output.passive, "run", return_value='{"part": {}, "pin": {}}'):
            with self.assertRaisesRegex(ValueError, "release mismatch"):
                output.inspect("sdk", ".", {"library_revision": 42}, {"part_id": "cap"})


def trace():
    # 0.2 A at 170 ns equivalent duration draws 34 nC. Two 1 uF capacitors lose 17 mV.
    times = [i * 1e-8 for i in range(21)]
    load = [0., 0., 0., .1] + [.2] * 17
    volts = [3., 3., 3., 2.99975] + [3 - i * .001 for i in range(1, 18)]
    return dict(time_s=times, voltages_v=dict(hold=volts),
                currents_a=dict(Iload=load, C0=[-i / 2 for i in load], C1=[i / 2 for i in load]))


class Transient(unittest.TestCase):
    def test_build_and_check(self):
        with patch.object(output.passive, "solve", return_value=(trace(), {})) as solve:
            result = output.simulate("tool", fixture(*example()))
            _, _, deck, mode = solve.call_args.args
            self.assertEqual(mode, "tran 10n 200n")
            self.assertEqual(len(deck), 4)
            self.assertTrue(deck[0].startswith("C0 hold 0 "))
            self.assertTrue(deck[1].startswith("C1 0 hold "))
            self.assertAlmostEqual(result["load_charge_c"], 34e-9, places=16)
            self.assertAlmostEqual(result["end_v"], 2.983)

    def test_every_sample_and_individual_current_are_checked(self):
        for field, error in [("v", "charge"), ("time", "sample grid"), ("nan", "invalid transient"),
                             ("load", "load waveform"), ("split", "capacitor current")]:
            with self.subTest(field=field):
                data = trace()
                if field == "v":
                    data["voltages_v"]["hold"][6] += .001
                elif field == "time":
                    data["time_s"][1] = 0.
                elif field == "nan":
                    data["voltages_v"]["hold"][1] = float("nan")
                elif field == "load":
                    data["currents_a"]["Iload"][3] = .2
                else:
                    for branch in ("C0", "C1"):  # Opposite polarities keep KCL balanced.
                        data["currents_a"][branch][9] += .01
                with self.assertRaisesRegex(ValueError, error):
                    output.verify(data, fixture(*example()))


if __name__ == "__main__":
    unittest.main()
