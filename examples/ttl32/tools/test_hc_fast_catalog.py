"""The small R14 snapshot works without a local library or any CAD resources."""

import json
import unittest
from unittest.mock import Mock, patch

import hc_fast_catalog as catalog


class FastCatalog(unittest.TestCase):
    def test_offline_subset(self):
        data = json.loads(catalog.FAST.read_bytes())
        self.assertEqual(data["library_revision"], 14)
        self.assertEqual(data["library_commit"], catalog.COMMIT)
        self.assertEqual(data["library_sha256"], catalog.LIBRARY)
        self.assertEqual(data["supplement_sha256"], catalog.BODIES)
        self.assertEqual(data["digital_sha256"], catalog.TABLES)
        self.assertEqual(data["ambient_c"], [-40, 85])
        self.assertEqual(data["output_load_pf"], 50)
        parts = catalog.models()
        self.assertEqual(set(parts), {"74AC08", "74AC32", "74ACT244"})
        for name, part in parts.items():
            self.assertNotIn("resources", part)
            self.assertNotIn("step", part)
            self.assertEqual(part["part_id"], catalog.PARTS[name])
            self.assertEqual(part["part_id"], part["timing"]["part_id"])
            self.assertEqual(part["operation"], part["logic"]["operation"])
            self.assertEqual(part["timing"]["timing_vcc_range_v"], [4.5, 5.5])

    def test_gate_functions_and_delays(self):
        parts = catalog.models()
        for name, truth, delay in (("74AC08", [0, 0, 0, 1], 8.5), ("74AC32", [0, 1, 1, 1], 9)):
            p = parts[name]
            self.assertEqual(p["mpn"], "SN" + name + "DR")
            self.assertEqual(p["footprint"], "D0014A")
            self.assertEqual(p["pins"], "1A 1B 1Y 2A 2B 2Y GND 3Y 3A 3B 4Y 4A 4B VCC".split())
            self.assertEqual(p["logic"]["table"], truth)
            self.assertEqual(p["timing"]["max_ns"]["ab_y"], delay)

    def test_buffer_banks_in_package_order(self):
        part = catalog.models()["74ACT244"]
        self.assertEqual(part["mpn"], "SN74ACT244PWR")
        self.assertEqual(part["footprint"], "PW0020A")
        self.assertEqual(
            part["pins"],
            "/OE1 A0 Y7 A1 Y6 A2 Y5 A3 Y4 GND A4 Y3 A5 Y2 A6 Y1 A7 Y0 /OE2 VCC".split(),
        )
        self.assertEqual(part["logic"]["enable_by_lane"], ["/OE1"] * 4 + ["/OE2"] * 4)
        self.assertEqual(part["logic"]["table"], [0, 1, 3, 3])
        self.assertEqual(part["timing"]["max_ns"], dict(data=10, enable=10.5, disable=10.5))

    def test_edited_offline_snapshot_rejected(self):
        fake = Mock()
        data = json.loads(catalog.FAST.read_bytes())
        data["models"]["74ACT244"]["pins"][0] = "OE"
        fake.read_bytes.return_value = json.dumps(data).encode()
        with patch.object(catalog, "FAST", fake), self.assertRaisesRegex(ValueError, "checksum"):
            catalog.models()

    def test_check_release_resources(self):
        # Minimal synthetic fixture for the importer, no STEP or schematic source.
        model = {"part_id": "test", "mpn": "test-mpn", "pins": ["A", "Y"], "footprint": "package"}
        ids = ["1", "2"]
        resources = {}

        def resource(name, payload):
            resources[name] = json.dumps(payload)
            return dict(
                status="ready", source=dict(path=name, sha256=catalog.sha(resources[name].encode()))
            )

        symbol = resource(
            "symbol", dict(pins=[dict(id=i, name=n) for i, n in zip(ids, model["pins"])])
        )
        land = resource("land", dict(footprint_id="package", pads=[dict(id=i) for i in ids]))
        land.update(
            footprint_id="package", pin_pad_map=[dict(symbol_pin=i, land_pad=i) for i in ids]
        )
        bundle = dict(
            resources=resources,
            resource_errors=[],
            manifest=dict(
                id="test", part={"value": "test-mpn"}, facets=dict(symbol=symbol, land=land)
            ),
        )
        body = dict(
            footprint_id="package",
            status="ready",
            source={"sha256": catalog.sha(b"fixture")},
            contact_anchors=[dict(pad_id=i) for i in ids],
        )
        item = dict(part_id="test", step="fixture", body=body)
        catalog.verify_part(model, bundle, item)
        with self.assertRaisesRegex(ValueError, "symbol pin mismatch"):
            catalog.verify_part(dict(model, pins=["Y", "A"]), bundle, item)
        with self.assertRaisesRegex(ValueError, "STEP mismatch"):
            catalog.verify_part(model, bundle, dict(item, step="changed"))
        land["pin_pad_map"][0]["land_pad"] = "2"
        with self.assertRaisesRegex(ValueError, "physical pin mapping"):
            catalog.verify_part(model, bundle, item)
