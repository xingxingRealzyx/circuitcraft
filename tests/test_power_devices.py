"""Offline device regressions with synthetic SDK rows, model bytes and traces."""
import argparse
from copy import deepcopy
from hashlib import sha256
import json
import math
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import check_power_devices as batch
import power_devices as devices
import power_run as run


def application(key):
    """Construct a tiny catalog in memory. No installed SDK or vendor files."""
    case = devices.CASES[key]
    pins = {str(i): None if net == "-" else net for i, net in enumerate(case["pins"].split(), 1) if net != "_"}
    chip = dict(ref="U1", part_id=case["pid"], mpn=case["mpn"], pins=pins)
    template = dict(format="pcbcraft.application/1", id="sample", revision=1, state="reviewed", parts=[chip])
    app = dict(part_id=case["pid"], id="sample", revision=1, template=template)
    nets = {v: k for k, v in case["nodes"].items()}
    rows = {}
    for line in case["passives"]:
        ref, a, b, token = line.split()
        pid = "sample-" + ref
        template["parts"].append(dict(ref=ref, part_id=pid, mpn=pid, pins={"1": nets[a], "2": nets[b]}))
        value = float(token[:-1]) * {"p": 1e-12, "n": 1e-9, "u": 1e-6, "k": 1e3}[token[-1]]
        rows[pid] = dict(nominal=dict(basis="nominal", part_id=pid, element=ref[0],
                                      value_si=value, symbol_pins=["1", "2"]))
    for part in template["parts"]:
        pads = {k: [k] for k in part["pins"]}
        if part["part_id"] == "C2870148":
            for k in ("1", "4", "7", "10"):
                pads[k].append(k+"@2")
        rows.setdefault(part["part_id"], {}).update(
            pin=devices.PIN, part=dict(part_id=part["part_id"], mpn=part["mpn"], revision="r1",
                                      pin_names=dict(part["pins"]), pin_pads=pads,
                                      symbol_sha256="1"*64, land_sha256="2"*64))
    return app, rows


class Wiring(unittest.TestCase):
    def test_repeated_ports_and_distinct_outputs(self):
        for key, order, nodes in (
            ("usb", "2 5 5 4 1 1 1 3 2", "0 in in en out out out fault 0"),
            ("transition", "14 5 6 4 11 9 2 10 1 3 12 12 7 7 15", "en fb 0 0 sw1 sw2 pg 0 en aux in in out out 0"),
            ("mux_vendor", "3 12 10 7 2 5 4 6 11 9 1 8", "0 0 ilim in in2 0 0 0 ss 0 out out"),
            ("buck", "6 5 1 2 3 4", "boot nc5 0 sw in fb"),
        ):
            with self.subTest(key=key):
                app, rows = application(key)
                case = devices.CASES[key]
                self.assertEqual(devices.PORTS[case["pid"]], order)
                self.assertEqual(case["ports"], nodes)
                devices.wiring(case, app, rows.get)
                if key == "transition":
                    self.assertTrue({"8", "13"}.isdisjoint(rows["C109322"]["part"]["pin_names"]))
                with self.assertRaisesRegex(ValueError, "port order"):
                    devices.wiring(dict(case, ports=nodes.replace("in ", "", 1)), app, rows.get)

    def test_wrong_pin_pad_bom_or_passive(self):
        for name in ("net", "extra", "duplicate", "pad", "value", "kind", "revision", "pin", "reverse"):
            app, rows = application("usb")
            parts = app["template"]["parts"]
            nominal = rows["sample-C1"]["nominal"]
            if name == "net":
                parts[0]["pins"]["4"] = "OC_N"
            elif name == "extra":
                parts[0]["pins"]["6"] = "GND"
            elif name == "duplicate":
                parts.append(parts[-1])
            elif name == "pad":
                rows["C24593"]["part"]["pin_pads"]["5"] = ["4"]
            elif name == "value":
                nominal["value_si"] *= 10
            elif name == "kind":
                nominal["element"] = "R"
            elif name == "revision":
                app["template"]["revision"] += 1
            elif name == "pin":
                rows["sample-C1"]["pin"] = {}
            else:
                parts[1]["pins"] = {"1": "GND", "2": "VIN"}
            with self.subTest(change=name), self.assertRaises(ValueError):
                devices.wiring(devices.CASES["usb"], app, rows.get)

    def test_encrypted_case_records_exclusion_and_never_loads_vendor_bytes(self):
        app, rows = application("latch")
        record = dict(pin=devices.PIN, part_id="C2870148", reason="encrypted-pspice", file_sha256="3"*64)
        with patch.object(devices, "read", return_value=(record, devices.BLOCKED)) as read:
            identity, raw = devices.bind("latch", Path("."), None, [app], rows.get)
            read.assert_called_once_with(Path("."), devices.ROOT / "blocked.json", 1)
            self.assertEqual(identity["basis"], "engineering")
            self.assertEqual(identity["blocked_vendor"]["sha256"], record["file_sha256"])
            self.assertEqual(raw, b"")
            record["reason"] = "other"
            with self.assertRaisesRegex(ValueError, "encryption"):
                devices.bind("latch", Path("."), None, [app], rows.get)
            rows["C2870148"]["part"]["pin_pads"]["10"] = ["10"]
            with self.assertRaisesRegex(ValueError, "pad map"):
                devices.bind("latch", Path("."), None, [app], rows.get)


class Candidate(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.app, self.rows = application("usb")
        chip = self.rows["C24593"]["part"]
        self.raw = b".SUBCKT SAMPLE A B C D\r\n+ E F G H I\r\n* synthetic\r\n.ENDS SAMPLE\r\n"
        digest = sha256(self.raw).hexdigest()
        case = dict(devices.CASES["usb"], entry="SAMPLE", model_sha256=digest, filename="sample.lib")
        change = patch.dict(devices.CASES, usb=case)
        change.start()
        self.addCleanup(change.stop)
        self.file = self.root / case["filename"]
        self.file.write_bytes(self.raw)
        self.staged = self.root / "spice" / (digest + ".cir")
        self.staged.parent.mkdir()
        self.item = dict(part_id="C24593", review=dict(status="candidate"), filename=case["filename"],
                         sha256="d"*64, size_bytes=len(self.raw))
        self.index = dict(pin=devices.PIN, entries=[self.item])
        ports = [dict(name=n, symbol_pin=p) for n, p in zip("ABCDEFGHI", "255411132")]
        self.desc = dict(chip, part_revision="r1", basis="vendor",
                         data=dict(entry_point="SAMPLE", file_sha256=digest, ports=ports))

    def bind(self):
        with patch.object(devices, "read", side_effect=[(self.index, devices.MANIFEST), (self.desc, "d"*64)]):
            return devices.bind("usb", self.root, self.root, [self.app], self.rows.get)

    def test_m27_runs_without_candidate_sources_and_never_falls_back_after_tampering(self):
        for row in self.rows.values():
            row["pin"] = devices.M27_PIN
        self.desc["data"]["kind"] = "spice"
        metadata = self.root / "models/C24593/spice.json"
        metadata.parent.mkdir(parents=True)
        metadata.write_text(json.dumps(self.desc))
        digest = sha256(metadata.read_bytes()).hexdigest()
        self.rows["C24593"]["entries"] = [dict(part_id="C24593", kind="spice", sha256=digest,
                                             review=dict(status="reviewed"))]
        identity, model = self.bind()
        self.assertEqual((identity["binding"], identity["descriptor_sha256"]), ("reviewed", digest))
        self.assertNotIn("candidate_sha256", identity)
        self.assertEqual(model, self.raw)
        metadata.write_text(json.dumps(self.desc) + " ")
        with self.assertRaisesRegex(ValueError, "reviewed SPICE"):
            self.bind()

    def test_exact_bytes_one_identity_and_external_include(self):
        identity, model = self.bind()
        self.assertEqual(model, self.raw)
        self.assertEqual(identity["vendor_sha256"], sha256(self.raw).hexdigest())
        self.assertNotIn("synthetic", json.dumps(identity))
        native, external = devices.decks("usb", model, 250)
        self.assertIn("* synthetic", native["netlist"])
        self.assertNotIn(".include", native["netlist"])
        self.assertNotIn(b"synthetic", external)
        self.assertIn(b".include vendor.lib\n", external)
        self.assertIn(b".tran 500n 40000u 0 250n", external)
        self.file.rename(self.staged)
        self.assertEqual(self.bind(), (identity, model))
        self.file.write_bytes(self.raw.replace(b"synthetic", b"incorrect"))
        with self.assertRaisesRegex(ValueError, "vendor bytes"):
            self.bind()
        self.file.unlink()
        self.file.symlink_to(self.staged)
        with self.assertRaisesRegex(ValueError, "vendor file"):
            self.bind()
        self.file.unlink()
        self.staged.unlink()
        with self.assertRaises(FileNotFoundError):
            self.bind()

    def test_mismatched_candidate_or_header(self):
        for name in ("release", "digest", "review", "revision", "footprint", "port", "header", "size"):
            with self.subTest(change=name):
                with patch.dict(self.index), patch.dict(self.item), patch.dict(self.desc):
                    self.desc["data"] = deepcopy(self.desc["data"])
                    if name == "release":
                        self.index["pin"] = {}
                    elif name == "digest":
                        self.item["sha256"] = "0"*64
                    elif name == "review":
                        self.item["review"] = dict(status="reviewed")
                    elif name == "revision":
                        self.desc["part_revision"] = "r2"
                    elif name == "footprint":
                        self.desc["land_sha256"] = "0"*64
                    elif name == "port":
                        self.desc["data"]["ports"][2]["symbol_pin"] = "1"
                    elif name == "header":
                        self.desc["data"]["ports"][2]["name"] = "X"
                    else:
                        self.item["size_bytes"] += 1
                    with self.assertRaises(ValueError):
                        self.bind()


def native_trace():
    req = dict(netlist="test\n.tran 1u 2u\n.end\n", integration="gear", voltages=["out"], currents=["V1"])
    payload = json.dumps(req, separators=(",", ":")).encode()
    check = dict(format="circuitcraft.trace-check/1", input_sha256=sha256(payload).hexdigest(),
                 netlist_sha256=sha256(req["netlist"].encode()).hexdigest(), integration="gear",
                 matrix=dict(backend="sparse", unknowns=2), temperature_c=27, samples=3,
                 voltages=["out"], currents=["V1"])
    stats = dict(trials=2, accepted=2, newton_retries=0, error_rejections=0, event_splits=0,
                 first_order_steps=1, symbolic_reuses=1, max_scaled_error=.1,
                 smallest_step_s=1e-6, largest_step_s=1e-6)
    result = dict(format="circuitcraft.trace/1", check=deepcopy(check), time_s=[0., 1.e-6, 2.e-6],
                  diagnostics=stats, voltages_v=dict(out=[0., 1., 2.]), currents_a=dict(V1=[0., -.1, -.2]))
    return check, payload, result


class Native(unittest.TestCase):
    def test_private_destination_cannot_alias_the_library_or_an_existing_directory(self):
        with tempfile.TemporaryDirectory() as folder:
            work = Path(folder)
            library = work / "library"
            library.mkdir()
            link = work / "alias"
            link.symlink_to(library, target_is_directory=True)
            argv = ["power", "--bin", folder, "--sdk", folder, "--library", str(library),
                    "--vendor-dir", folder, "--out"]
            with patch.object(sys, "argv", argv+[str(link/"output")]), self.assertRaises(ValueError):
                run.arguments(argparse.ArgumentParser())
            self.assertFalse((library/"output").exists())
            with patch.object(sys, "argv", argv+[str(work/"private")]):
                dest = run.arguments(argparse.ArgumentParser()).out
                self.assertEqual(dest.stat().st_mode & 0o777, 0o700)
                with self.assertRaises(FileExistsError):
                    run.arguments(argparse.ArgumentParser())

    def test_reject_mixed_release_and_application_index(self):
        valid = json.dumps(dict(pin=run.PIN))
        with patch.object(run, "run", return_value='{"pin":{}}'), self.assertRaisesRegex(ValueError, "R30"):
            run.bindings(Path("."), "sdk")
        with patch.object(run, "run", return_value=valid), patch.object(run, "read", return_value=({}, "bad")):
            with self.assertRaisesRegex(ValueError, "index"):
                run.bindings(Path("."), "sdk")

    def test_both_pins_keep_inspections_in_the_same_release(self):
        index = dict(format="pcbcraft.applications/1", library_sha256=run.PIN["library_sha256"], items=[])
        for pin, other in [(run.PIN, run.M27_PIN), (run.M27_PIN, run.PIN)]:
            replies = [json.dumps(dict(pin=p)) for p in (pin, pin, other)]
            with patch.object(run, "run", side_effect=replies), patch.object(run, "read", return_value=(index, run.APPS_SHA)):
                _, inspect, current = run.bindings(Path("."), "sdk")
                self.assertEqual(current, pin)
                self.assertEqual(inspect("first")["pin"], pin)
                with self.assertRaisesRegex(ValueError, "inconsistent SDK"):
                    inspect("second")
        forged = dict(run.PIN, models_revision=27)
        with patch.object(run, "run", return_value=json.dumps(dict(pin=forged))), self.assertRaisesRegex(ValueError, "R30"):
            run.bindings(Path("."), "sdk")

    def test_trace_identity_and_grid(self):
        self.assertEqual(run.validate(*native_trace(), 2, 1000)["V1"], [0., -.1, -.2])
        for field, replacement in (
            ("check", {}), ("time_s", []), ("time_s", [0., 0., 2.e-6]),
            ("time_s", [0., .9e-6, 2.e-6]), ("time_s", [0., 1.e-6, 1.9e-6]),
            ("voltages_v", {"out": [0., math.inf, 1.]}), ("currents_a", {"V1": [0., -.1]}),
            ("currents_a", {"V2": [0., -.1, -.2]}), ("diagnostics", {}),
        ):
            check, payload, result = native_trace()
            result[field] = replacement
            with self.subTest(field=field), self.assertRaises(ValueError):
                run.validate(check, payload, result, 2, 1000)
        for field, value in (("input_sha256", ""), ("netlist_sha256", ""), ("integration", "trap"),
                             ("matrix", {"backend": "dense"}), ("max_internal_step_s", 1e-6)):
            check, payload, result = native_trace()
            result["check"][field] = check[field] = value
            with self.subTest(field=field), self.assertRaises(ValueError):
                run.validate(check, payload, result, 2, 1000)

    def test_no_artifact_on_invalid_result_and_no_overwrite(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "native.json"
            check, payload, result = native_trace()
            with patch.object(run.native, "invoke", side_effect=[check, {}, check, result, check, result]):
                args = ("binary", json.loads(payload), path, 2, 1000)
                with self.assertRaises(ValueError):
                    run.solve(*args)
                self.assertFalse(path.exists())
                _, receipt = run.solve(*args)
                self.assertEqual(receipt["trace_sha256"], sha256(path.read_bytes()).hexdigest())
                with self.assertRaises(FileExistsError):
                    run.solve(*args)


def transition_trace():
    """Synthetic 100 ns trace. Input falls below VOUT and recovers."""
    t = [i*1e-7 for i in range(24001)]
    data = dict(time=t, out=[3.3*min(1., i/5000) for i in range(len(t))],
                sw1=[3.7 if i % 10 < 5 else 0. for i in range(len(t))],
                sw2=[3.3 if i % 10 < 5 else 0. for i in range(len(t))],
                pg=[3.3]*len(t), fb=[.8]*len(t), V1=[-.1]*len(t), L1=[.1]*len(t))
    data["in"] = [2.7 if 13000 <= i <= 19000 else 3.7 for i in range(len(t))]
    return data


class Transition(unittest.TestCase):
    def test_checks_each_mode_and_the_unsettled_intervals(self):
        data = transition_trace()
        result = devices.measure("transition", data)
        self.assertEqual(result["status"], "PASS")
        self.assertEqual(set(result["windows"]), {"buck", "boost", "restored"})
        self.assertAlmostEqual(result["t90_s"], .00045, delta=1.01e-7)
        for node, start, end, value, name in (
            ("out", 0, 1, 3.3, "started"),
            ("in", 17000, 17001, 3.7, "stimulus"),
            ("out", 14000, 14001, 3., "excursion"),
            ("out", 23000, 23001, 3.4, "ripple"),
            ("out", 10500, 12001, 3.19, "regulated"),
            ("pg", 11000, 11001, 0., "pg"),
            ("sw1", 10500, 12001, 0., "switching"),
            ("sw2", 16500, 18001, 0., "switching"),
            ("sw1", 22500, 24001, 0., "switching"),
        ):
            bad = dict(data)
            bad[node] = list(data[node])
            bad[node][start:end] = [value]*(end-start)
            with self.subTest(node=node, start=start):
                verdict = devices.measure("transition", bad)
                self.assertFalse(verdict["criteria"][name])
                self.assertEqual(verdict["status"], "FAIL")

    def test_truncated_gapped_or_nonfinite_trace(self):
        data = transition_trace()
        for bad in (dict(data, sw1=[]), dict(data, L1=[math.nan]*len(data["time"])),
                    {k: v for k, v in data.items() if k != "V1"},
                    {k: v[:-1] for k, v in data.items()}, {k: v[::2] for k, v in data.items()}):
            with self.assertRaises(ValueError):
                devices.transition(bad)


class Verdict(unittest.TestCase):
    def setUp(self):
        self.runs = {engine: dict(metrics=dict(status="PASS", criteria=dict(stable=True)))
                     for engine in ("native", "reference", "fine")}
        self.deltas = {engine: dict(out=dict(rms=.001, max_abs=.002)) for engine in ("reference", "fine")}

    def test_two_comparisons_and_three_complete_metrics_required(self):
        self.assertEqual(batch.verdict("usb", {}, {}), "INCOMPLETE")
        for records in (self.runs, self.deltas):
            for key in list(records):
                with self.subTest(missing=key), patch.dict(records):
                    del records[key]
                    self.assertEqual(batch.verdict("usb", self.runs, self.deltas), "INCOMPLETE")
        for bad in ({}, dict(error="solve failed"), dict(metrics={}),
                    dict(metrics=dict(status="PASS", criteria={})),
                    dict(metrics=dict(status="PASS", criteria=dict(stable="False")))):
            with self.subTest(bad=bad), patch.dict(self.runs, fine=bad):
                self.assertEqual(batch.verdict("usb", self.runs, self.deltas), "INCOMPLETE")
        for field in ("rms", "max_abs"):
            for value in (None, math.nan, math.inf, -1., False):
                with self.subTest(field=field, value=value), patch.dict(self.deltas["fine"]["out"], {field: value}):
                    self.assertEqual(batch.verdict("usb", self.runs, self.deltas), "INCOMPLETE")

    def test_engineering_never_promotes_and_both_step_limits_must_pass(self):
        for key in ("buck_proxy", "latch", "mux"):
            self.assertEqual(batch.verdict(key, self.runs, self.deltas), "ENGINEERING_PASS")
        self.assertEqual(batch.verdict("usb", self.runs, self.deltas), "VENDOR_PASS")
        for engine in self.deltas:
            with patch.dict(self.deltas[engine]["out"], rms=.006, max_abs=.01):
                self.assertEqual(batch.verdict("usb", self.runs, self.deltas), "FAIL")
        self.runs["reference"]["metrics"]["criteria"]["stable"] = False
        self.assertEqual(batch.verdict("usb", self.runs, self.deltas), "FAIL")

    def test_vendor_requires_both_pointwise_error_budgets(self):
        for engine in self.deltas:
            for rms, peak in [(.014, .048), (.002, .034)]:
                with patch.dict(self.deltas[engine]["out"], rms=rms, max_abs=peak):
                    self.assertEqual(batch.verdict("transition", self.runs, self.deltas), "FUNCTION_ONLY")

    def test_experiment_compares_every_sample_and_records_missing_reference(self):
        for mode in ("mismatch", "failure"):
            native = transition_trace()
            fine = transition_trace()
            # 1,000 startup samples differ. Both independent physical checks
            # pass, and the steady windows and the final point still match.
            fine["out"][500:1500] = [1.5]*1000
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as folder:
                args = SimpleNamespace(out=Path(folder), bin="native", ngspice="reference")
                refs = [(native, {}), (fine, {}) if mode == "mismatch" else RuntimeError("stopped")]
                with patch.object(batch, "solve", return_value=(native, {})), \
                        patch.object(batch, "reference", side_effect=refs), patch("builtins.print"):
                    result = batch.experiment(args, "transition", {}, b"* synthetic\n")
                self.assertEqual(result, json.loads((args.out / "transition/report.json").read_bytes()))
                self.assertEqual(result["deltas"]["reference"]["out"]["rms"], 0.)
                if mode == "mismatch":
                    self.assertEqual(result["runs"]["fine"]["metrics"]["status"], "PASS")
                    self.assertGreater(result["deltas"]["fine"]["out"]["max_abs"], 1.)
                    self.assertEqual(result["outcome"], "FAIL")
                else:
                    self.assertIn("error", result["runs"]["fine"])
                    self.assertEqual(result["outcome"], "INCOMPLETE")

    def test_c7_success_is_not_a_template_success(self):
        trace = dict(time=[0., .001], out=[0., 3.3])
        metrics = dict(status="PASS", criteria=dict(startup=True))
        with tempfile.TemporaryDirectory() as folder:
            args = SimpleNamespace(out=Path(folder), bin="native", ngspice="ref", feedforward=True)
            with patch.object(batch, "solve", return_value=(trace, {})) as native, \
                    patch.object(batch, "reference", return_value=(trace, {})) as refs, \
                    patch.object(batch, "measure", return_value=metrics), patch("builtins.print"):
                result = batch.experiment(args, "dual_switch", {"variant": {"part_id": "C1671"}}, b"* synthetic")
            self.assertIn("C7 out fb 47p", native.call_args.args[1]["netlist"])
            self.assertEqual(refs.call_count, 2)
            for call in refs.call_args_list:
                self.assertIn(b"C7 out fb 47p", call.args[3])
            self.assertFalse(result["template_changed"])
            self.assertEqual(result["outcome"], "VARIANT_PASS")
            self.assertFalse((args.out / "dual_switch").exists())
            self.assertTrue((args.out / "dual_switch_c7/report.json").is_file())

    def test_missing_model_keeps_other_results_and_only_vendor_passes_count(self):
        with tempfile.TemporaryDirectory() as folder:
            args = SimpleNamespace(library=None, sdk=None, out=Path(folder), jobs=1,
                                   case=["usb", "mux", "buck"], vendor_dir=None)
            bound = [({}, b"* synthetic"), ({}, b""), FileNotFoundError("missing.lib")]
            solved = [dict(application="usb-app", outcome="VENDOR_PASS"),
                      dict(application="mux-app", outcome="ENGINEERING_PASS")]
            with patch.object(batch, "arguments", return_value=args), \
                    patch.object(batch, "bindings", return_value=([], None, run.M27_PIN)), \
                    patch.object(batch, "bind", side_effect=bound), \
                    patch.object(batch, "experiment", side_effect=solved), \
                    patch.object(batch, "binaries", return_value={}), patch("builtins.print"):
                self.assertNotEqual(batch.main(), 0)
            report = json.loads((args.out / "report.json").read_bytes())
            self.assertEqual(report["pin"], run.M27_PIN)
            self.assertEqual(report["vendor_pass"], ["usb-app"])
            self.assertEqual(report["cases"]["mux"]["outcome"], "ENGINEERING_PASS")
            self.assertEqual(report["cases"]["buck"]["outcome"], "MISSING")


if __name__ == "__main__":
    unittest.main()
