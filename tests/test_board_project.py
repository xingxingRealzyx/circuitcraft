"""Synthetic board checks. No local CAD archive, solver binary or SDK required."""
import copy
from hashlib import sha256
import math
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import board_coverage as fixture
import check_board_project as project


class PinTests(unittest.TestCase):
    def test_frozen_files_only(self):
        with tempfile.TemporaryDirectory() as work:
            root = Path(work).resolve()
            board = root/"original"
            board.mkdir()
            (board/"unused").write_text("untracked")
            (board/"included").write_text("verified")
            (board/"linked").symlink_to(board/"included")
            manifest = board/"SHA256SUMS"
            line = sha256(b"verified").hexdigest()+"  "
            manifest.write_text(line+"included\n")
            expected = project.digest(manifest)
            dest = root/"new"
            files = project.copy_archive(board, dest, expected)
            self.assertEqual(list(files), ["included"])
            self.assertFalse((dest/"unused").exists())
            self.assertEqual((dest/"included").read_text(), "verified")
            with self.assertRaises(ValueError):
                project.copy_archive(board, root/"other", "0"*64)
            for i, name in enumerate(["../included", "./included", "linked", "unused", "missing",
                                      str(board/"included"), "included\n"+line+"included"]):
                manifest.write_text(line+name+"\n")
                with self.assertRaises(ValueError):
                    project.copy_archive(board, root/str(i), project.digest(manifest))

    def test_mismatched_part_binding(self):
        inv = {"U": dict(value="chip", part_id="P", model_key="k")}
        origin = dict(part_id="P", expected_model_key="k", actual_sha256="k", baseline=True,
                      library_sha256=project.PIN["library_sha256"])
        report = dict(format="pcbcraft.part-origins/1", commit="R", library_revision=30,
                      library_error=None, part_lock={"U": dict(value="chip", model_key="k")},
                      items=[dict(reference="U", value="chip", model_key="k", origin=origin,
                                  land_review=dict(status="unverified"))],
                      total=1, counts=dict(baseline=1, changed=0, unknown=0, unbound=0, unreviewed=1))
        self.assertEqual(project.audit(report, inv, "R")["land_review"], {"unverified": 1})
        for change in (dict(baseline=False), dict(part_id="wrong"), dict(actual_sha256="old")):
            data = copy.deepcopy(report)
            data["items"][0]["origin"].update(change)
            with self.assertRaises(ValueError):
                project.audit(data, inv, "R")

    def test_antenna_refresh_never_replaces_frozen_thresholds(self):
        from types import SimpleNamespace
        with tempfile.TemporaryDirectory() as d:
            args = SimpleNamespace(out=Path(d).resolve(), resimulate_antenna=True)
            original = dict(antenna=dict(solver_sha256="old", input="design"))
            params = dict(antenna_designs=["A"], antenna_acceptance="dual", frozen=["fixed"],
                          expected_antenna_sha256="original", antenna_dir="archived")
            old = copy.deepcopy(params)
            stale = dict(status="HOLD", passed=False, antenna=dict(status="STALE_EVIDENCE"))
            fresh = dict(solver_sha256="new", input="design", status="READY_FOR_LAYOUT",
                         evidence_sha256="new-id", ready_for_layout=True)
            hold = dict(inputs=dict(antenna_evidence_sha256="new-id"), status="HOLD")
            with patch.object(project, "invoke", side_effect=[stale, fresh, hold]), \
                    patch.object(project, "compare", return_value=dict(after={}, metric_changes=[])):
                r = project.replay(args, None, None, params, original, dict(emcraft="new"))
            updated, _ = project.read(args.out, "verify.json")
            self.assertEqual(r["status"], "HOLD")
            self.assertEqual(params, old)
            self.assertEqual(updated, dict(old, antenna_dir=str(args.out/"new-antenna"),
                                           expected_antenna_sha256="new-id"))

    def test_incomplete_antenna_not_promoted(self):
        from types import SimpleNamespace
        with tempfile.TemporaryDirectory() as d:
            args = SimpleNamespace(out=Path(d).resolve(), resimulate_antenna=True)
            original = dict(antenna=dict(solver_sha256="old", input="design"))
            params = dict(antenna_designs=["A"], antenna_acceptance="dual")
            stale = dict(status="HOLD", passed=False, antenna=dict(status="STALE_EVIDENCE"))
            partial = dict(solver_sha256="new", input="design", status="INCOMPLETE", ready_for_layout=False)
            with patch.object(project, "invoke", side_effect=[stale, partial]), \
                    patch.object(project, "compare", return_value=dict(after={}, metric_changes=[])):
                r = project.replay(args, None, None, params, original, dict(emcraft="new"))
            self.assertIsNone(r["refreshed"])
            self.assertEqual(r["status"], "HOLD")
            self.assertFalse((args.out/"verify.json").exists())

    def test_missing_or_nonfinite_metrics(self):
        metric = dict(key="drop", value=1.2)
        case = dict(mode="pi", name="source", metrics=[metric])
        report = dict(baseline=dict(simulation=dict(cases=[case])))
        self.assertEqual(len(project.metrics(report)), 1)
        case["metrics"].append(metric)
        with self.assertRaises(ValueError):
            project.metrics(report)
        case["metrics"].pop()
        metric["value"] = math.inf
        with self.assertRaises(ValueError):
            project.metrics(report)


class FixtureTests(unittest.TestCase):
    def test_sdk_nominal_independent_units(self):
        part = dict(part_id="P", symbol_kind="capacitor", value="1uF", pin_names={"1": "", "2": ""})
        m = dict(element="C", value_si=1e-6, unit="F", part_id="P", symbol_pins=["1", "2"], basis="nominal")
        result = dict(entries=[], nominal=m)
        self.assertEqual(fixture.inventory_row(part, result, False, "k")["scope"], "dnp")
        self.assertEqual(fixture.inventory_row(part, result, True, "k")["scope"], "C")
        for change in [dict(value_si=1e-9), dict(value_si=True), dict(symbol_pins=["2", "1"]),
                       dict(unit="H"), dict(part_id="other"), dict(value_si=math.nan)]:
            with self.assertRaises(ValueError):
                fixture.inventory_row(part, dict(result, nominal=dict(m, **change)), True, "k")

    def test_ideal_merge_and_dnp(self):
        links = {"a.1": "s", "a.2": "r", "b.1": "r", "b.2": "GND",
                 "c.1": "GND", "c.2": "s", "d.1": "v", "d.2": "GND"}
        rows = {k: dict(fitted=k != "d", element="jumper" if k == "a" else "C", value_si=1e-6)
                for k in "abcd"}
        branches, jumpers, merged = fixture.extract_network(links, rows)
        self.assertEqual(merged["s"], merged["r"])
        self.assertEqual(jumpers, {"a": ["s", "r"]})
        self.assertEqual(fixture.banks(branches, rows), {"r": ["b", "c"]})
        rows["b"]["element"] = "jumper"
        with self.assertRaises(ValueError):
            fixture.extract_network(links, rows)

    def test_ac_complex_current_and_kcl(self):
        branches = {"ref": ["a\n.end", "GND"]}
        rows = {"ref": dict(value_si=1e-6, element="C")}
        f = [1e4*10**(i/4) for i in range(13)]
        c = [[0, math.tau*t*1e-9] for t in f]
        data = dict(kind="ac", frequency_hz=f, voltages_v=dict(n1=[[.001, 0]]*13),
                    currents_a=dict(C1=c, Vn1=[[0, -x] for _, x in c]))

        def execute(name, mode, text):
            self.assertEqual(text.count(".end"), 1)
            return dict(analyses=[data], matrix={})

        self.assertEqual(fixture.ac_fixture(branches, rows, execute)["branch_count"], 1)
        for key in ("C1", "Vn1"):
            data["currents_a"][key][-1][1] *= -1
            with self.assertRaises(ValueError):
                fixture.ac_fixture(branches, rows, execute)
            data["currents_a"][key][-1][1] *= -1
        data["frequency_hz"][-1] *= 1.01
        with self.assertRaises(ValueError):
            fixture.ac_fixture(branches, rows, execute)

    def test_filter_load_and_lead_are_checked(self):
        paths = dict(L1=["BUCK_SW", "3V3"], R12=["3V3", "BUCK_FB"], R13=["BUCK_FB", "GND"],
                     L2=["HP_SW", "HP_CORE"], R14=["HP_CORE", "HP_FB"], R15=["HP_FB", "GND"],
                     C52=["HP_CORE", "HP_FB"], C1=["3V3", "GND"], C2=["HP_CORE", "GND"])
        groups = {"3V3": ["C1"], "HP_CORE": ["C2"]}
        rows = {r: dict(element=r[0], value_si={"R": 1000., "C": 1e-6, "L": 1e-6}[r[0]]) for r in paths}
        values = {n: [] for n in ("3V3", "HP_CORE", "BUCK_FB", "HP_FB")}
        grid = [100*10**(i/20) for i in range(81)]
        for f in grid:
            y = 2j*math.pi*f*1e-6
            for out, fb, lead in [("3V3", "BUCK_FB", 0), ("HP_CORE", "HP_FB", y)]:
                gain = (.001+lead)/(.002+lead)
                v = 1/(1+(.2+y)*(y+.001*gain))
                values[out].append([v.real, v.imag])
                values[fb].append([(v*gain).real, (v*gain).imag])

        def execute(*_):
            return dict(analyses=[dict(kind="ac", frequency_hz=grid, voltages_v=values)])

        fixture.filters(paths, rows, groups, execute)
        values["HP_FB"][5][1] += .1
        with self.assertRaises(ValueError):
            fixture.filters(paths, rows, groups, execute)
        paths["C52"] = ["HP_FB", "GND"]
        with self.assertRaisesRegex(ValueError, "topology"):
            fixture.filters(paths, rows, groups, execute)

    def test_load_step_checks_interior_samples(self):
        rows = {"a": dict(value_si=1e-6)}
        t = [i*1e-7 for i in range(241)]
        # Numerically integrate the specified piecewise-linear current by trapezoids.
        current = [min(1, i/10, max(0, 22-i/10))*.001 for i in range(241)]
        volts = [1.]
        for a, b in zip(current, current[1:]):
            volts.append(volts[-1]-.05*(a+b))

        def execute(*_):
            return dict(analyses=[dict(kind="tran", time_s=t, voltages_v=dict(n1=volts))])

        result = fixture.load_step({"rail": ["a"]}, rows, execute)
        self.assertAlmostEqual(result["rail"]["peak_drop_v"], .021)
        volts[50] += .001
        with self.assertRaises(ValueError):
            fixture.load_step({"rail": ["a"]}, rows, execute)
