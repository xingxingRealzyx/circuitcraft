"""Synthetic fixtures only. No private SDK, models, or application files required."""
from hashlib import sha256
import json
import math
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import check_power_templates as power


def component(ref, pid, a, b):
    return dict(ref=ref, part_id=pid, mpn="sample-" + pid, pins={"1": a, "2": b})


def symbol(value):
    return dict(nominal_si=value, pin_names={"1": "1", "2": "2"}, symbol_kind="capacitor")


def example():
    template = dict(parts=[component("C1", "small", "P", "GND"),
                           component("C2", "large", "GND", "P"),
                           component("C3", "small", "N", "P"),
                           component("C4", "small", "GND", "GND")], ports=["GND", "P"])
    return template, {"small": symbol(1e-6), "large": symbol(3e-6)}


def fixture():
    template, symbols = example()
    groups, _ = power.grounded_caps(template, symbols)
    return power.banks(template, groups, symbols)


def trace():
    freqs = [10 ** (1 + i / 5) for i in range(31)]
    voltages = [[0., -1 / (2 * math.pi * f * 4e-6)] for f in freqs]
    amps = {"I0": 1., "C0_0": .25, "C0_1": -.75}
    currents = {name: [[amp, 0.] for _ in freqs] for name, amp in amps.items()}
    return dict(frequency_hz=freqs, voltages_v={"B0": voltages}, currents_a=currents)


class BankTests(unittest.TestCase):
    def test_group_by_exact_net_and_report_internal_nodes(self):
        template, symbols = example()
        template["parts"].append(component("Cx", "small", "p", "GND"))
        groups, blocked = power.grounded_caps(template, symbols)
        self.assertFalse(blocked)
        banks = power.banks(template, groups, symbols)
        self.assertEqual([(b["net"], b["port"]) for b in banks], [("P", True), ("p", False)])
        self.assertEqual([c["ref"] for c in banks[0]["capacitors"]], ["C1", "C2"])
        self.assertEqual([c["net_pin"] for c in banks[0]["capacitors"]], ["1", "2"])

    def test_never_fit_a_partial_bank_or_pick_a_choice(self):
        template, symbols = example()
        template["parts"] += [dict(ref="CX", pins={"1": "GND", "2": "P"},
                                   select={"choices": [{"part_id": "large"}]}),
                              component("Cout", "large", "Q", "GND")]
        groups, blocked = power.grounded_caps(template, symbols)
        self.assertEqual(blocked, ["P"])
        self.assertEqual(list(groups), ["Q"])
        with patch.object(power.passive, "solve") as solve:
            self.assertIsNone(power.simulate("tool", []))
            solve.assert_not_called()

    def test_polarized_capacitor_requires_verified_orientation(self):
        template, symbols = example()
        groups, _ = power.grounded_caps(template, symbols)
        symbols["large"]["pin_names"] = {"1": "-", "2": "+"}
        self.assertEqual(len(power.banks(template, groups, symbols)), 1)
        for labels in ({"1": "+", "2": "-"}, {"1": "-", "2": "?"}):
            symbols["large"]["pin_names"] = labels
            with self.assertRaisesRegex(ValueError, "polarity"):
                power.banks(template, groups, symbols)

    def test_each_leg_has_a_signed_trace_and_generated_net_names(self):
        banks = fixture()
        banks[0]["net"] = "unsafe\n.end"
        with patch.object(power.passive, "solve", return_value=(trace(), {"version": 42})) as solve:
            receipt = power.simulate("tool", banks)
            self.assertEqual(receipt, {"version": 42})
            _, _, deck, mode = solve.call_args.args
        self.assertEqual(mode, "ac dec 5 10 10meg")
        self.assertEqual(deck[0], "I0 0 B0 AC 1")
        self.assertTrue(deck[1].startswith("C0_0 B0 0 "))
        self.assertTrue(deck[2].startswith("C0_1 0 B0 "))
        self.assertNotIn("unsafe", str(deck))
        self.assertLess(banks[0]["max_relative_error"], 1e-12)
        self.assertEqual(banks[0]["max_kcl_error_a"], 0)
        self.assertEqual(len(banks[0]["impedance_ohm"]), 31)

    def test_reject_incomplete_grid_phase_nonfinite_and_balanced_current_errors(self):
        for field in ("frequency", "voltage", "length", "nan", "source", "split"):
            with self.subTest(field=field):
                data = trace()
                currents = data["currents_a"]
                if field == "frequency":
                    data["frequency_hz"][3] *= 2
                elif field == "voltage":
                    data["voltages_v"]["B0"][-1][1] *= -1
                elif field == "length":
                    currents["I0"].pop()
                elif field == "nan":
                    currents["C0_1"][15][0] = float("nan")
                elif field == "source":
                    currents["I0"][1][0] = 0.
                else:
                    for name in ("C0_0", "C0_1"):
                        currents[name][7][0] += .01
                with patch.object(power.passive, "solve", return_value=(data, {})):
                    with self.assertRaises(ValueError):
                        power.simulate("tool", fixture())


class PowerAuditTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        release = self.root / "release"
        release.mkdir()
        pin = dict(library_sha256="library", library_revision=4, models_sha256=None)
        self.pin = pin

        def write(name, value):
            raw = json.dumps(value).encode()
            (release / name).write_bytes(raw)
            return sha256(raw).hexdigest()

        def app(uid, pid, rows):
            meta = dict(id=uid, revision=1, title="unrelated")
            template = dict(meta, state="reviewed", format="pcbcraft.application/1",
                            parts=[component("U", pid, "P", "GND"), *rows], ports=["P", "GND"])
            return dict(meta, part_id=pid, template=template)

        template, symbols = example()
        rows = template["parts"] + [component("D1", "other", "P", "GND"),
                                    component("D2", "other", "P", "GND"),
                                    component("J1", "link", "A", "B")]
        ctrl = "集成电路/电源管理/样例/封装"
        parts = {key: dict(category=cat, symbol_kind="ic") for key, cat in (
            ("main", ctrl), ("alt", ctrl), ("sensor", "传感器/电源管理/样例"),
            ("other", "other"), ("link", "other"))}
        parts.update(symbols)
        for key, part in parts.items():
            part.update(part_id=key, mpn="sample-" + key)
        index = dict(format="pcbcraft.applications/1", library_sha256="library", items=[
            app("first", "main", rows), app("second", "main", []), app("third", "alt", []),
            app("ignored", "sensor", rows)])
        catalog = dict(revision=4, library_sha256="library", parts=[{"summary": p} for p in parts.values()])
        digest = write("catalog.json", catalog)
        write("manifest.json", dict(revision=4, sha256="library", catalog_sha256=digest))
        nominal = {pid: ("C", s["nominal_si"], "") for pid, s in symbols.items()}
        nominal["link"] = ("jumper", 0., None)
        inventory = dict(items={"main": {"status": "missing_external"}, "alt": {"status": "ready"}})
        coverage, _ = power.passive.applications(index, pin, parts, inventory["items"], nominal)
        self.base = dict(pin=pin, applications_sha256=write("applications.json", index),
                         applications=coverage, spice_files=inventory, isolated_dividers=dict(checks=[]))

        def mock(module, name, **kwargs):
            job = patch.object(module, name, **kwargs)
            self.addCleanup(job.stop)
            return job.start()

        mock(power.passive, "audit", return_value=self.base)
        mock(power.passive, "run", return_value=json.dumps({"pin": pin}))
        self.spice = mock(power.passive, "spice_inventory", return_value=inventory)
        mock(power.output, "inspect", side_effect=lambda s, r, pin, p: (p["part_id"], p))
        self.solve = mock(power.passive, "solve", return_value=(trace(), {"deck_sha256": "ok"}))

    def test_category_main_device_and_overlapping_model_gaps(self):
        report = power.audit(self.root, "sdk", "tool")
        self.assertEqual((report["total_templates"], report["power_templates"], report["non_power_templates"]),
                         (4, 3, 1))
        self.assertEqual(report["excluded"][0]["id"], "ignored")
        self.assertEqual(report["by_category"]["样例"]["templates"], 3)
        self.assertEqual(report["by_main_part"]["main"]["template_ids"], ["first", "second"])
        self.assertEqual(report["items"][0]["status"], "missing_models")
        self.assertEqual(report["items"][0]["main_model_status"], "missing_external_spice")
        self.assertEqual(report["gap_counts"], dict(missing_models=1, missing_external_spice=2,
                                                     spice_not_validated=1, jumper_refs=1,
                                                     selection_required=0))
        self.assertEqual(report["gaps_by_part"]["other"]["occurrences"], 2)
        self.assertEqual(report["gaps_by_part"]["other"]["template_ids"], ["first"])
        self.assertEqual(report["isolated_templates_verified"], 1)
        self.assertEqual(report["impedance_checks"], 31)
        self.assertIn("skipped", report["items"][1])
        self.assertEqual(report["full_circuit_verified"], 0)
        self.solve.assert_called_once()

    def test_divider_and_ac_on_same_template_are_counted_once(self):
        self.base["applications"]["items"][0]["isolated_divider"] = [["RT"], ["RB"]]
        self.base["isolated_dividers"]["checks"].append(dict(id="first", expected=.1, actual=.1))
        report = power.audit(self.root, "sdk", "tool")
        self.assertEqual(report["isolated_templates_verified"], 1)
        self.assertEqual(report["isolated_dividers_verified"], 1)
        self.assertEqual(report["items"][0]["divider"]["actual"], .1)

    def test_reject_drift_and_mismatched_passive_audit(self):
        self.spice.return_value = {}
        with self.assertRaisesRegex(ValueError, "changed during"):
            power.audit(self.root, "sdk", "tool")
        self.base["applications_sha256"] = "wrong"
        with self.assertRaisesRegex(ValueError, "changed before"):
            power.audit(self.root, "sdk", "tool")

    def test_cli_rejects_library_and_source_destinations(self):
        for dest in (self.root / "report.json", Path(__file__).parent / "report.json"):
            args = ["check", "--library", str(self.root), "--sdk", "sdk", "--bin", "tool", "--out", str(dest)]
            with patch.object(sys, "argv", args):
                with self.assertRaisesRegex(ValueError, "outside"):
                    power.main()


if __name__ == "__main__":
    unittest.main()
