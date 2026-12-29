"""Synthetic coverage regressions, with no private parts, SDK or measurements."""
import json
import math
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import check_library_passives as audit


def release():
    def entry(ref, pid, a, b):
        return dict(ref=ref, part_id=pid, mpn="synthetic-" + pid, pins={"1": a, "2": b})

    rows = [
        entry("U1", "ctrl", "FB", "GND"),
        entry("R1", "a", "VOUT", "tap"),
        entry("R2", "b", "FB", "tap"),
        entry("R3", "c", "FB", "s"),
        entry("R4", "short", "s", "GND"),
    ]
    meta = dict(id="loop", title="test", revision=1)
    t = dict(meta, format="pcbcraft.application/1", state="reviewed", parts=rows)
    item = dict(meta, part_id="ctrl", template=t)
    index = dict(format="pcbcraft.applications/1", library_sha256="test", items=[item])
    parts = {p["part_id"]: p for p in rows}
    nominal = {k: ("R", v, str(v)) for k, v in (("a", 2000.), ("b", 5000.), ("c", 3000.))}
    nominal["short"] = ("jumper", 0., None)
    return index, {"library_sha256": "test"}, parts, set(), nominal


class CoverageTests(unittest.TestCase):
    def test_catalog_si_suffixes_and_invalid_values(self):
        def read(kind, value):
            return audit.published(dict(part_id="demo", value=value, symbol_kind=kind))

        self.assertEqual(read("resistor", "0.0Ω"), ("jumper", 0.))
        self.assertEqual(read("resistor", "1MΩ"), ("R", 1e6))
        self.assertEqual(read("resistor", "1mΩ"), ("R", 1e-3))
        self.assertEqual(read("capacitor", "1µF"), ("C", 1e-6))
        self.assertEqual(read("inductor", "1nH"), ("L", 1e-9))
        for bad in ("1Ω", "0F", "1e-400F", "1e400F", "-1F", "1 UF"):
            with self.assertRaises(ValueError):
                read("capacitor", bad)

    def test_pin_order_and_values_are_independently_checked(self):
        part = dict(symbol_kind="resistor", value="1MΩ", part_id="demo")
        for reply in ("R1 n p 1e6", "R1 p n 1e-3", "R1 p n 1e6\n.end", "C1 p n 1e6"):
            with patch.object(audit, "run", return_value=reply):
                with self.assertRaisesRegex(ValueError, "netlist differs"):
                    audit.sdk_part(None, None, {}, part)

    def test_divider_isolated_and_no_active_model_is_implied(self):
        args = release()
        status, chains = audit.applications(*args)
        self.assertEqual(status["status_counts"], {"missing_models": 1})
        self.assertEqual(status["full_circuit_verified"], 0)
        self.assertEqual(status["missing_parts"][0]["part_id"], "ctrl")
        self.assertEqual(status["items"][0]["jumper_refs"], ["R4"])
        self.assertEqual(chains, [("loop", ([("R2", "b"), ("R1", "a")], [("R3", "c")]))])
        with patch.object(audit, "solve", return_value=({"voltages_v": {"fb0": [.3]}}, {})):
            result = audit.check_dividers(None, chains, args[-1])
            self.assertEqual(result["checks"][0]["expected"], .3)
        with patch.object(audit, "solve", return_value=({"voltages_v": {"fb0": [.31]}}, {})):
            with self.assertRaisesRegex(ValueError, "divider mismatch"):
                audit.check_dividers(None, chains, args[-1])
        args[3].add("ctrl")
        status, _ = audit.applications(*args)
        self.assertEqual(status["status_counts"], {"spice_not_validated": 1})
        self.assertEqual(status["full_circuit_verified"], 0)

    def test_branch_or_loop_is_not_a_series_divider(self):
        for pins in ({"1": "tap", "2": "GND"}, {"1": "FB", "2": "s"}):
            args = release()
            rows = args[0]["items"][0]["template"]["parts"]
            rows.append(dict(rows[2], ref="Rx", pins=pins))
            self.assertEqual(audit.applications(*args)[1], [])
        args = release()
        rows = args[0]["items"][0]["template"]["parts"]
        rows[1]["pins"]["1"] = "FB"
        rows[3]["pins"]["1"] = "VOUT"
        self.assertEqual(audit.applications(*args)[1], [])

    def test_catalog_mismatch_and_variant_choices(self):
        args = release()
        index = args[0]
        rows = index["items"][0]["template"]["parts"]
        rows[2] = dict(ref="R2", pins=rows[2]["pins"], select={"choices": [rows[2]]})
        coverage, chains = audit.applications(*args)
        self.assertEqual(chains, [])
        self.assertEqual(coverage["items"][0]["selection_required"], ["R2"])
        rows[2]["select"]["choices"].append(dict(part_id="b", mpn="wrong"))
        with self.assertRaisesRegex(ValueError, "MPN mismatch"):
            audit.applications(*args)
        index["library_sha256"] = "other"
        with self.assertRaisesRegex(ValueError, "stale"):
            audit.applications(*args)
        with self.assertRaisesRegex(ValueError, "duplicate"):
            json.loads('{"x": 1, "x": 2}', object_pairs_hook=audit.unique)

    def test_complex_impedance_compares_phase_and_checks_every_frequency(self):
        f = [10 ** (1 + i / 5) for i in range(31)]
        values = {"coil": ("L", 1e-3, "1e-3"), "strap": ("jumper", 0., None)}
        z = [[0., 2 * math.pi * h * 1e-3] for h in f]
        result = {"frequency_hz": f, "voltages_v": {"N0": z}}
        with patch.object(audit, "solve", return_value=(result, {})):
            self.assertEqual(audit.ac_check(None, values)["checks"], len(f))
            z[-1][1] *= -1.
            with self.assertRaisesRegex(ValueError, "impedance mismatch"):
                audit.ac_check(None, values)
            f.pop()
            with self.assertRaisesRegex(ValueError, "incomplete"):
                audit.ac_check(None, values)


if __name__ == "__main__":
    unittest.main()
