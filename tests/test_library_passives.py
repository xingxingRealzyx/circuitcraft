"""Synthetic coverage regressions, with no private parts, SDK or measurements."""
from hashlib import sha256
import json
import math
from pathlib import Path
import sys
import tempfile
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
    return index, {"library_sha256": "test"}, parts, {}, nominal


class SpiceInventoryTests(unittest.TestCase):
    def setUp(self):
        workspace = tempfile.TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        self.root = Path(workspace.name).resolve()
        (self.root / "models/demo").mkdir(parents=True)
        (self.root / "spice").mkdir()
        self.policy = self.root / "models/spice-files.json"
        self.descriptor = self.root / "models/demo/spice.json"
        self.pin = dict(models_revision=1)

    def bind(self, group):
        body = b"* synthetic test only\n"
        digest = sha256(body).hexdigest()
        self.file = self.root / "spice" / (digest + ".cir")
        self.file.write_bytes(body)
        model = dict(part_id="demo", basis="vendor" if group == "external" else "estimated",
                     data=dict(kind="spice", file_sha256=digest))
        self.descriptor.write_text(json.dumps(model))
        self.entry = dict(part_id="demo", kind="spice", review={"status": "reviewed"},
                          sha256=sha256(self.descriptor.read_bytes()).hexdigest())
        policy = dict(format="craft.spice-files/1", internal={}, external={})
        policy[group]["demo"] = digest
        self.policy.write_text(json.dumps(policy))
        self.receipt = dict(pin=self.pin, entry=self.entry, model=model, verified_bytes=len(body),
                            level="L2" if group == "external" else "L1")

    def scan(self):
        return audit.spice_inventory("sdk", self.root, self.pin, [self.entry])

    def test_older_library_without_reviewed_spice_needs_no_new_sdk(self):
        entries = [dict(kind="microphone"), dict(kind="spice", review={"status": "candidate"})]
        with patch.object(audit, "run") as sdk:
            result = audit.spice_inventory("sdk", self.root, self.pin, entries)
            self.assertEqual(result, dict(policy_sha256=None, ready=0, missing_external=0, items={}))
            sdk.assert_not_called()

    def test_ready_requires_sdk_file_receipt(self):
        for group in ("internal", "external"):
            self.bind(group)
            with patch.object(audit, "run", return_value=json.dumps(self.receipt)) as sdk:
                result = self.scan()
                sdk.assert_called_once_with(["sdk", "spice", self.root, "demo"])
                self.assertEqual((result["ready"], result["missing_external"]), (1, 0))
                item = result["items"]["demo"]
                self.assertEqual((item["distribution"], item["status"]), (group, "ready"))
                self.assertEqual(item["verified_bytes"], self.file.stat().st_size)
                self.assertEqual(item["descriptor_sha256"], self.entry["sha256"])
                self.assertEqual(item["file_sha256"], self.file.stem)
                self.assertEqual(result["policy_sha256"], sha256(self.policy.read_bytes()).hexdigest())

    def test_missing_external_still_requires_reviewed_identity(self):
        self.bind("external")
        self.file.unlink()
        receipt = {k: self.receipt[k] for k in ("pin", "entry", "model")}
        with patch.object(audit, "run", return_value=json.dumps(receipt)) as sdk:
            result = self.scan()
            sdk.assert_called_once_with(["sdk", "model", self.root, "demo", "spice"])
            self.assertEqual((result["ready"], result["missing_external"]), (0, 1))
            self.assertEqual(result["items"]["demo"]["status"], "missing_external")
            self.assertIsNone(result["items"]["demo"]["verified_bytes"])
            sdk.return_value = json.dumps(dict(receipt, pin={}))
            with self.assertRaisesRegex(ValueError, "identity mismatch"):
                self.scan()

    def test_incomplete_policy_cannot_grant_access_to_a_local_file(self):
        self.bind("external")
        self.policy.write_text(json.dumps(dict(format="craft.spice-files/1", internal={})))
        with patch.object(audit, "run") as sdk:
            with self.assertRaisesRegex(ValueError, "distribution policy"):
                self.scan()
            sdk.assert_not_called()

    def test_internal_missing_or_either_corrupt_fails_audit(self):
        self.bind("internal")
        self.file.unlink()
        with self.assertRaisesRegex(ValueError, "missing internal"):
            self.scan()
        for group in ("internal", "external"):
            self.bind(group)
            self.file.write_bytes(b"corrupted")
            with self.assertRaisesRegex(ValueError, "corrupt " + group):
                self.scan()
            self.file.unlink()
            self.file.symlink_to("absent")
            with self.assertRaisesRegex(ValueError, "linked SPICE"):
                self.scan()
            self.file.unlink()

    def test_rejects_mismatches_and_sdk_errors(self):
        self.bind("external")
        with patch.object(audit, "run") as sdk:
            for field, value in (("verified_bytes", 0), ("level", "L1"), ("model", {}), ("entry", {})):
                sdk.return_value = json.dumps(dict(self.receipt, **{field: value}))
                with self.assertRaises(ValueError):
                    self.scan()
            sdk.side_effect = RuntimeError("SDK rejected file")
            with self.assertRaisesRegex(RuntimeError, "SDK rejected file"):
                self.scan()
        self.policy.write_text(json.dumps(dict(format="craft.spice-files/1", internal={}, external={})))
        with self.assertRaisesRegex(ValueError, "distribution policy"):
            self.scan()
        self.bind("internal")
        self.descriptor.write_text(self.descriptor.read_text() + " ")
        with self.assertRaisesRegex(ValueError, "descriptor mismatch"):
            self.scan()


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
        args[3].update(ctrl=dict(status="missing_external"), a=dict(status="ready"))
        status, _ = audit.applications(*args)
        self.assertEqual(status["status_counts"], {"missing_external_spice": 1})
        self.assertEqual(status["items"][0]["missing_external_spice"][0]["ref"], "U1")
        alt, = status["items"][0]["nominal_spice_alternatives"]
        self.assertEqual((alt["ref"], alt["status"]), ("R1", "ready"))
        self.assertEqual(status["full_circuit_verified"], 0)
        args[3]["ctrl"]["status"] = "ready"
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
