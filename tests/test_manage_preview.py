"""Local installation transaction and protocol tests, without releasing an archive."""
from hashlib import sha256
import json
import math
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/"release"))
import manage_preview as manager


def version(number):
    return "0.6.0-preview."+str(number)


def write_manifest(package, number, target=manager.WIN):
    manifest = dict(format="circuitcraft.preview/1", version=version(number),
                    platform=target, files=manager.inventory(package))
    (package/"manifest.json").write_text(json.dumps(manifest), encoding="utf-8")


def profile():
    return dict(product="circuitcraft", version="0.6.0", format="circuitcraft.capabilities/1",
                commands=dict(manager.PROTOCOLS), matrix=["dense", "auto", "sparse"],
                analysis=["op", "ac", "tran", "dc", "noise"],
                limits=dict(netlist_bytes=2**21, request_bytes=6*2**20, dense_unknowns=256,
                            max_unknowns=32768, max_points=100000))


def reset_data(key):
    shared = dict(input_sha256=key, matrix=dict(unknowns=5, backend="dense"))
    check = dict(format="circuitcraft.check/1", samples=5033, **shared)
    f = [10**(i/10) for i in range(31)]
    z = [1/(1+2j*math.pi*v*.01) for v in f]
    time = [i*1e-5 for i in range(5001)]
    ratio = .01/1e-4
    volts = [3.3*(min(t/1e-4, 1.)-ratio*(1-math.exp(-min(t, 1e-4)/.01))*math.exp(-max(0., t-1e-4)/.01))
             for t in time]
    rows = [dict(kind="op", voltages_v={"RESET": [0.]}),
            dict(kind="ac", frequency_hz=f, voltages_v={"RESET": [[v.real, v.imag] for v in z]}),
            dict(kind="tran", time_s=time, voltages_v={"RESET": volts})]
    return check, dict(format="circuitcraft.result/1", version="0.6.0", analyses=rows, **shared)


class Management(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.home = Path(temporary.name).resolve()
        self.root = self.home/"独立 安装"
        mocked = patch.object(manager, "host", return_value=manager.WIN)
        mocked.start()
        self.addCleanup(mocked.stop)
        self.versions = self.root/"versions"

    def package(self, number):
        path = self.home/("package "+str(number))
        path.mkdir()
        (path/"bin").mkdir()
        (path/"examples").mkdir()
        example = path/"examples/orion-reset.cir"
        example.write_bytes(b"example")
        (path/"probes.json").write_text(json.dumps(dict(format="circuitcraft.desktop/1",
                                                       probe_format="circuitcraft.probes/1", max_bytes=25165824)))
        fake = b"MZ"+b"\0"*58+(64).to_bytes(4, "little")+b"PE\0\0\x64\x86"
        (path/"CircuitCraft.exe").write_bytes(fake)
        (path/"bin/circuitcraft.exe").write_bytes(fake)
        write_manifest(path, number)
        return path

    @staticmethod
    def local_verify(path, expected, pinned):
        manager.inspect_package(path, expected, pinned)
        return {}

    def test_install_rollback_and_reactivate(self):
        with patch.object(manager, "verify", side_effect=self.local_verify):
            self.assertIsNone(manager.manage(self.root, "install", self.package(9))["previous"])
            with self.assertRaises(ValueError):
                manager.manage(self.root, "rollback")
            second = self.package(10)
            selected = manager.manage(self.root, "install", second)
            self.assertEqual(selected["installed"], [version(9), version(10)])
            self.assertEqual(manager.manage(self.root, "rollback")["current"], version(9))
            with self.assertRaises(ValueError):
                manager.manage(self.root, "install", second)
            self.assertEqual(manager.manage(self.root, "activate", version=version(10)), selected)
            self.assertEqual(manager.manage(self.root, "status"), selected)
            with self.assertRaises(ValueError):
                manager.manage(self.root, "activate", version="../outside")
            with self.assertRaises(ValueError):
                manager.manage(self.root, "install", self.package(2))

    def test_failed_upgrade_preserves_selection_and_retries(self):
        def fail_after_rename(path, expected, pin):
            self.local_verify(path, expected, pin)
            if path.parent == self.versions:
                raise ValueError("failed health check")
            return {}

        with patch.object(manager, "verify", side_effect=self.local_verify):
            manager.manage(self.root, "install", self.package(1))
            previous = (self.root/manager.STATE).read_bytes()
            next_package = self.package(2)
            for failure in (patch.object(manager, "verify", side_effect=fail_after_rename),
                            patch.object(manager.os, "replace", side_effect=PermissionError("busy"))):
                with failure, self.assertRaises((PermissionError, ValueError)):
                    manager.manage(self.root, "install", next_package)
                self.assertEqual((self.root/manager.STATE).read_bytes(), previous)
                self.assertFalse((self.versions/version(2)).exists())
                self.assertEqual(manager.manage(self.root, "status")["current"], version(1))
            self.assertEqual(manager.manage(self.root, "install", next_package)["current"], version(2))

    def test_failed_first_install_leaves_empty_root(self):
        with patch.object(manager, "verify", side_effect=ValueError("rejected")), self.assertRaises(ValueError):
            manager.manage(self.root, "install", self.package(1))
        self.assertEqual(list(self.root.iterdir()), [])

    def test_previous_replacement_rejected_even_with_new_manifest(self):
        with patch.object(manager, "verify", side_effect=self.local_verify):
            for n in [1, 2]:
                manager.manage(self.root, "install", self.package(n))
            old = self.versions/version(1)
            (old/"probes.json").write_bytes(b"substitute")
            write_manifest(old, 1)
            with self.assertRaises(ValueError):
                manager.manage(self.root, "rollback")
            self.assertEqual(manager.manage(self.root, "status")["current"], version(2))

    def test_unknown_destination_and_lock(self):
        package = self.package(1)
        self.root.mkdir()
        own = self.root/"keep.txt"
        own.write_text("personal")
        with self.assertRaises(ValueError):
            manager.manage(self.root, "install", package)
        self.assertEqual(own.read_text(), "personal")
        with manager.exclusive(self.root), self.assertRaises(ValueError):
            manager.manage(self.root, "install", package)
        with self.assertRaises(ValueError):
            manager.manage(package/"inside", "install", package)

    def test_refuse_edited_missing_extra_and_unsafe_paths(self):
        package = self.package(1)
        for name in ("../escape", "/absolute", "x\\name", "missing"):
            values = json.loads((package/"manifest.json").read_bytes())
            values["files"][name] = "1"*64
            (package/"manifest.json").write_text(json.dumps(values))
            with self.assertRaises(ValueError):
                manager.inspect_package(package)
            write_manifest(package, 1)
        payload = package/"bin/circuitcraft.exe"
        payload.write_bytes(b"modified")
        with self.assertRaises(ValueError):
            manager.inspect_package(package)
        payload.unlink()
        with self.assertRaises(ValueError):
            manager.inspect_package(package)
        write_manifest(package, 1, target=manager.MAC)
        with self.assertRaises(ValueError):
            manager.inspect_package(package)
        write_manifest(package, 1)
        (package/"additional").write_bytes(b"new")
        with self.assertRaises(ValueError):
            manager.inspect_package(package)

    def test_links_never_followed(self):
        package = self.package(1)
        try:
            (package/"extra").symlink_to(package/"probes.json")
        except OSError:
            self.skipTest("symlinks unavailable")
        with self.assertRaises(ValueError):
            manager.inventory(package)

    def test_synthetic_windows_launch_and_verification(self):
        packages = self.package(1)
        key = sha256(b"example").hexdigest()
        check, result = reset_data(key)
        outputs = {"--version": b"circuitcraft 0.6.0\n", "--capabilities": json.dumps(profile()).encode(),
                   "check": json.dumps(check).encode(), "solve": json.dumps(result).encode(), "--self-test": b""}
        tested = []

        def runner(cmd, **kwargs):
            if cmd[1] == "--version" and cmd[0].name == "CircuitCraft.exe":
                return subprocess.CompletedProcess(cmd, 0, b"CircuitCraft 0.6.0\n")
            if cmd[1] == "--self-test":
                env = kwargs["env"]
                local = Path(env["LOCALAPPDATA"])
                self.assertNotEqual(env["LOCALAPPDATA"], os.getenv("LOCALAPPDATA"))
                self.assertTrue(local.is_dir())
                self.assertNotIn(kwargs["cwd"], local.parents)
                self.assertEqual(Path(env["WEBVIEW2_USER_DATA_FOLDER"]).parent, local)
                (local/"prefs.json").write_text("{}")
                tested.append(local)
            return subprocess.CompletedProcess(cmd, 0, outputs[cmd[1]])

        with patch.object(manager.subprocess, "run", side_effect=runner):
            info = manager.manage(self.root, "install", packages)
        self.assertEqual(len(tested), 2)
        self.assertFalse(any(path.exists() for path in tested))
        self.assertAlmostEqual(info["reset_v"], 3.2776532, places=6)
        self.assertEqual(Path(info["desktop"]).name, "CircuitCraft.exe")
        wrong = packages/"CircuitCraft.exe"
        wrong.write_bytes(b"not PE")
        with self.assertRaises(ValueError):
            manager.check_pe(wrong)

    def test_webview_handles_have_bounded_cleanup_retries(self):
        # Intercept only the synthetic profile. No global temp path is removed.
        profile_dir = str(self.home/"mock-webview")
        with patch.object(manager.tempfile, "mkdtemp", return_value=profile_dir), \
                patch.object(manager.time, "sleep") as pause, \
                patch.object(manager.shutil, "rmtree", side_effect=[PermissionError(), PermissionError(), None]) as clean:
            with manager.command_home(["app", "--self-test"]) as path:
                self.assertEqual(path, profile_dir)
            self.assertEqual(clean.call_count, 3)
            self.assertEqual(pause.call_count, 2)
        with patch.object(manager.tempfile, "mkdtemp", return_value=profile_dir), \
                patch.object(manager.time, "sleep") as pause, \
                patch.object(manager.shutil, "rmtree", side_effect=PermissionError()) as clean:
            with self.assertRaises(PermissionError), manager.command_home(["app", "--self-test"]):
                pass
            self.assertEqual(clean.call_count, 7)
            self.assertEqual(pause.call_count, 6)
        with patch.object(manager.tempfile, "mkdtemp", return_value=profile_dir), \
                patch.object(manager.time, "sleep") as pause, \
                patch.object(manager.shutil, "rmtree", side_effect=OSError("other")) as clean:
            with self.assertRaisesRegex(OSError, "other"), manager.command_home(["app", "--self-test"]):
                pass
            self.assertEqual(clean.call_count, 1)
            pause.assert_not_called()

    def test_metadata_and_wire_compatibility(self):
        for change in (dict(product="not-circuitcraft"), dict(version="0.6.1"),
                       dict(commands=dict(manager.PROTOCOLS, solve="old")),
                       dict(matrix=["auto"]), dict(limits=dict(profile()["limits"], max_points=False))):
            with self.assertRaises(ValueError):
                manager.capabilities(dict(profile(), **change), "0.6.0")
        for malformed in (b'{"a":1,"a":2}', b'{"list":{"a":1,"a":2}}', b' '*1048577):
            with self.assertRaises(ValueError):
                manager.decode(malformed)
        for invalid in ["1.2.3", "../1.2.3-preview.1", "1.2.3-preview.0", "1.2.3-preview.01"]:
            with self.assertRaises(ValueError):
                manager.version_key(invalid)

    def test_reset_fixture_refuses_wrong_content_and_internal_samples(self):
        check, result = reset_data("expected")
        with self.assertRaises(ValueError):
            manager.reset_test(check, result, "different", "0.6.0")
        result["analyses"][-1]["voltages_v"]["RESET"][33] = math.nan
        with self.assertRaises(ValueError):
            manager.reset_test(check, result, "expected", "0.6.0")


@unittest.skipUnless(os.environ.get("CIRCUITCRAFT_TEST_PREVIEW"), "set CIRCUITCRAFT_TEST_PREVIEW to a trusted package")
class NativePreview(unittest.TestCase):
    def test_real_directory_install_health_upgrade_and_rollback(self):
        import shutil
        manager_script = Path(manager.__file__).resolve()
        source = Path(os.environ["CIRCUITCRAFT_TEST_PREVIEW"]).resolve()
        original, pin = manager.inspect_package(source)
        base, suffix = original.rsplit(".", 1)
        previous = base+"."+str(int(suffix)-1)
        self.assertGreater(int(suffix), 1, "use preview.2 or later")
        with TemporaryDirectory() as td:
            root = Path(td)/"安装 test"

            def run(*args, fail=False):
                cmd = [sys.executable, "-B", manager_script, "--root", root, *args]
                p = subprocess.run(cmd, capture_output=True, check=False, timeout=240)
                if fail:
                    self.assertNotEqual(p.returncode, 0)
                    return p.stderr
                self.assertEqual(p.returncode, 0, p.stderr.decode(errors="replace"))
                info = json.loads(p.stdout)
                self.assertTrue(Path(info["desktop"]).exists())
                self.assertTrue(Path(info["cli"]).is_file())
                self.assertAlmostEqual(info["reset_v"], 3.2776532, places=6)
                return info["current"]

            def copy_fixture(suffix):
                path = Path(td)/("local-"+suffix)
                if manager.host() == manager.MAC:
                    manager.command(["/usr/bin/ditto", source, path], source)
                else:
                    shutil.copytree(source, path)
                return path

            local = copy_fixture("previous")
            manifest = json.loads((local/"manifest.json").read_bytes())
            # The application's actual code is unchanged. Only this local
            # release label is synthetic, to exercise version selection.
            manifest.update(version=previous)
            (local/"manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
            self.assertEqual(run("install", local), previous)
            self.assertEqual(run("install", source), original)
            self.assertEqual(run("rollback"), previous)
            self.assertEqual(run("activate", original), original)
            damaged = copy_fixture("damaged")
            probes = (damaged/"CircuitCraft.app/Contents/Resources" if manager.host() == manager.MAC
                      else damaged)/"probes.json"
            probes.write_text("{}", encoding="utf-8")
            manifest.update(version=base+"."+str(int(suffix)+1), files=manager.inventory(damaged))
            (damaged/"manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
            before = (root/manager.STATE).read_bytes()
            error = run("install", damaged, fail=True)
            self.assertIn(b"codesign" if manager.host() == manager.MAC else b"format", error)
            self.assertEqual(before, (root/manager.STATE).read_bytes())
            self.assertEqual(run("status"), original)
        self.assertEqual(manager.inspect_package(source), (original, pin))
