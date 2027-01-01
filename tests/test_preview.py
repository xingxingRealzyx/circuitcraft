"""Package-level checks use tiny local fixtures and never launch a fabricated binary."""
import contextlib
import io
import json
from pathlib import Path
import plistlib
from subprocess import CompletedProcess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "release"))
import check_preview as preview
import windows_notices as notices


def fake_pe():
    return b"MZ" + b"\0" * 58 + (64).to_bytes(4, "little") + b"PE\0\0\x64\x86"


class PackageTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()

    def populate(self, mac):
        base = self.root
        if mac:
            contents = base / "CircuitCraft.app/Contents"
            for item in ("Helpers/circuitcraft", "MacOS/CircuitCraft"):
                path = contents / item
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(b"fixture")
                path.chmod(0o700)
            info = dict(CFBundleIdentifier="com.xingxingrealzyx.circuitcraft", CFBundlePackageType="APPL",
                        CFBundleExecutable="CircuitCraft", CFBundleShortVersionString="0.6.0")
            (contents / "Info.plist").write_bytes(plistlib.dumps(info))
            base = contents / "Resources"
            (base / "ui").mkdir(parents=True)
            for name in ("index.html", "workbench.css", "workbench.js", "data.js", "plot.js"):
                (base / "ui" / name).write_bytes(b"test")
        else:
            (base / "bin").mkdir()
            for path in ("CircuitCraft.exe", "bin/circuitcraft.exe"):
                (base / path).write_bytes(fake_pe())
        (base / "examples").mkdir()
        for names in preview.EXAMPLES.values():
            for name in names:
                (base / "examples" / name).write_bytes(b"fixture")
        (base / "probes.json").write_text(json.dumps(preview.PROBES))
        return base

    def test_mac_requires_every_example(self):
        base = self.populate(True)
        system, _, _, version, examples = preview.layout(self.root)
        self.assertEqual((system, version, len(examples)), ("macOS", "0.6.0", 16))
        (base / "examples/settling.json").unlink()
        with self.assertRaisesRegex(ValueError, "settling.json"):
            preview.layout(self.root)

    def test_verification_ui_requires_its_script_and_companion_command(self):
        base = self.populate(True)
        (base/"ui/index.html").write_text('<script src="verification.js"></script>')
        with self.assertRaisesRegex(ValueError, "verification.js"):
            preview.layout(self.root)
        (base/"ui/verification.js").write_bytes(b"test")
        with patch.object(preview.sys, "platform", "darwin"), patch.object(
                preview, "invoke", side_effect=[dict(commands={}), "circuitcraft 0.6.0"]), patch.object(
                preview, "discovery", return_value="0.6.0"):
            with self.assertRaisesRegex(ValueError, "verify command"):
                preview.check(self.root)

    def test_windows_pe_architecture(self):
        self.populate(False)
        self.assertEqual(preview.layout(self.root)[0], "Windows")
        (self.root / "CircuitCraft.exe").write_bytes(fake_pe()[:-2] + b"\xaa\xaa")
        with self.assertRaisesRegex(ValueError, "x64"):
            preview.layout(self.root)

    def test_windows_native_version_checked_before_examples(self):
        self.populate(False)
        profile = dict(format="circuitcraft.capabilities/1", product="circuitcraft", version="0.6.0")
        with patch.object(preview.sys, "platform", "win32"), patch.object(
                preview, "invoke", side_effect=["CircuitCraft 0.6.1", profile, "circuitcraft 0.6.0"]) as invoke:
            with self.assertRaisesRegex(ValueError, "inconsistent versions"):
                preview.check(self.root)
        self.assertEqual(invoke.call_args_list[0].args[0], self.root / "CircuitCraft.exe")

    def test_unrelated_root_and_mixed_layout(self):
        with self.assertRaises(ValueError):
            preview.layout(Path("."))
        with self.assertRaises(ValueError):
            preview.layout(self.root)
        self.populate(False)
        (self.root / "CircuitCraft.app").mkdir()
        with self.assertRaises(ValueError):
            preview.layout(self.root)

    def test_bad_bridge_version(self):
        base = self.populate(False)
        (base / "probes.json").write_text(json.dumps(dict(preview.PROBES, max_bytes=1)))
        with self.assertRaisesRegex(ValueError, "probe"):
            preview.layout(self.root)

    def test_conflicting_metadata_or_protocol(self):
        doc = dict(format="circuitcraft.capabilities/1", version="0.6.0", product="circuitcraft",
                   commands=preview.FORMATS, matrix=["dense", "auto", "sparse"],
                   analysis=list(preview.ANALYSES), limits=preview.LIMITS)
        self.assertEqual(preview.discovery(doc, "circuitcraft 0.6.0", "0.6.0"), doc["version"])
        for payload, version in [
            (doc, "0.6.1"), (dict(doc, limits=dict(preview.LIMITS, max_unknowns=8192)), "0.6.0"),
            (dict(doc, commands=dict(preview.FORMATS, trace="wrong")), "0.6.0"),
            (dict(doc, product="other"), "0.6.0"),
        ]:
            with self.assertRaises(ValueError):
                preview.discovery(payload, "circuitcraft 0.6.0", version)

    def test_sha_and_version_locations(self):
        matrix = dict(unknowns=5, backend="dense")
        header = dict(version="0.6.0", input_sha256="abc", matrix=matrix)
        for cmd, doc in [
            ("trace", dict(check=header)),
            ("study", dict(nominal=header, input_sha256="abc", matrix=matrix)),
            ("solve", dict(header)),
        ]:
            doc["format"] = preview.FORMATS[cmd]
            self.assertEqual(preview.provenance(cmd, doc, "abc", "0.6.0"), matrix)
            with self.assertRaisesRegex(ValueError, "input hash"):
                preview.provenance(cmd, doc, "def", "0.6.0")
            with self.assertRaisesRegex(ValueError, "version"):
                preview.provenance(cmd, doc, "abc", "0.5.0")

    def test_rejection_must_have_no_partial_report(self):
        for code, out, err in [(0, b"", b"{}"), (1, b"partial", b'{"error":"bad"}'), (1, b"", b"{}")]:
            with patch.object(preview.subprocess, "run", return_value=CompletedProcess([], code, out, err)):
                with self.assertRaises(ValueError):
                    preview.invoke("cli", self.root, ["solve", "-"], reject=True)

    def test_malformed_numbers_duplicate_keys_and_waveforms(self):
        for bad in (b'{"a":NaN}', b'{"a":1e999}', b'{"a":0,"a":1}', b'[]'):
            with self.assertRaises(ValueError):
                preview.record(bad)
        with self.assertRaisesRegex(ValueError, "incomplete"):
            preview.traces(dict(voltages_v={"in": [1]}, currents_a={}), 2)
        with self.assertRaisesRegex(ValueError, "axis"):
            preview.axis([0, 1, 1])

    def test_report_file_exclusive(self):
        argv = ["check_preview.py", "--root", str(self.root), "--out", str(self.root)]
        with patch.object(sys, "argv", argv), patch.object(preview, "check", return_value=dict(passed=16)):
            preview.main()
            with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                preview.main()
        self.assertEqual(json.loads((self.root / "preview-checks.json").read_bytes()), {"passed": 16})


def graph(root, name="crate", version="1.0.0"):
    p = dict(id="p", name=name, version=version, source=notices.REGISTRY, license="MIT",
             license_file=None, manifest_path=str(root / "Cargo.toml"), repository=notices.UPSTREAM)
    nodes = [dict(id="root", deps=[dict(pkg="dev", dep_kinds=[dict(kind="dev")]),
                                  dict(pkg="p", dep_kinds=[dict(kind="build")])]),
             dict(id="p", deps=[])]
    return dict(packages=[p], resolve=dict(root="root", nodes=nodes))


class NoticeTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.out = self.root / "notices"

    def test_shared_build_dependency_is_included_once(self):
        (self.root / "LICENSE").write_bytes(b"license")
        (self.root / "NOTICE").write_bytes(b"credits")
        sources = [("desktop", graph(self.root)), ("solver", graph(self.root))]
        result = notices.write(self.out, notices.TARGETS[0], sources)
        self.assertEqual((result["packages"], result["files"]), (1, 2))
        index = (self.out / "index.json").read_bytes()
        item, = json.loads(index)["packages"]
        self.assertEqual(item["used_by"], ["desktop", "solver"])
        self.assertNotIn(str(self.root).encode(), index)
        with self.assertRaisesRegex(ValueError, "empty"):
            notices.write(self.out, notices.TARGETS[0], sources)

    def test_missing_unknown_license_leaves_no_output(self):
        source = graph(self.root, "webview2-com", "9.9.9")
        with self.assertRaisesRegex(ValueError, "No local license"):
            notices.write(self.out, notices.TARGETS[0], [("solver", source)])
        self.assertFalse(self.out.exists())

    def test_pinned_notice_only_for_corresponding_repository(self):
        source = graph(self.root, "webview2-com", "0.38.2")
        rows, texts = notices.inventory([("desktop", source)])
        self.assertIn("Bill Avery", next(iter(texts.values())).decode())
        self.assertEqual(rows[0]["notices"][0]["original"], "upstream/LICENSE")
        source["packages"][0]["repository"] = "other"
        with self.assertRaisesRegex(ValueError, "No local license"):
            notices.inventory([("desktop", source)])

    def test_explicit_file_must_stay_in_the_crate(self):
        crate = self.root / "dep"
        crate.mkdir()
        (self.root / "other.txt").write_bytes(b"external")
        source = graph(crate)
        source["packages"][0]["license_file"] = "../other.txt"
        with self.assertRaisesRegex(ValueError, "invalid license file"):
            notices.inventory([("solver", source)])

    def test_metadata_never_fetches(self):
        with patch.object(notices.subprocess, "run", return_value=CompletedProcess([], 0, b"{}")) as run:
            notices.metadata(notices.MANIFESTS[0], notices.TARGETS[1])
        command = run.call_args.args[0]
        self.assertIn("--locked", command)
        self.assertIn("--offline", command)
        self.assertEqual(command[command.index("--filter-platform") + 1], notices.TARGETS[1])
        self.assertEqual(run.call_args.kwargs["env"]["CARGO_NET_OFFLINE"], "true")


if __name__ == "__main__":
    unittest.main()
