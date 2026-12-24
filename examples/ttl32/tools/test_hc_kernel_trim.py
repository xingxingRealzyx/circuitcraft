"""Keep configuration cuts independent from timer and optimization choices."""

import importlib.util
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

location = Path(__file__).resolve().parent.parent / "linux" / "build_control.py"
spec = importlib.util.spec_from_file_location("ttl32_kernel_build", location)
build = importlib.util.module_from_spec(spec)
spec.loader.exec_module(build)


class KernelTrim(unittest.TestCase):
    def test_trim_only_touches_kconfig(self):
        with tempfile.TemporaryDirectory() as root:
            source = Path(root)
            for profile in ("board", "minimal"):
                with patch.object(build.subprocess, "run") as run:
                    build.trim(source, source / ".config", {}, profile)
                run.assert_called_once()
                self.assertEqual(run.call_args.kwargs["cwd"], source)
                arguments = run.call_args.args[0]
                self.assertEqual(arguments[:3], ["scripts/config", "--file", source / ".config"])
                options = dict(zip(arguments[4::2], arguments[3::2]))
                self.assertFalse(any(key.startswith("HZ") for key in options))
                self.assertTrue(all(options[key] == "--disable" for key in build.LEAN_DISABLE))
                self.assertEqual("PROC_SYSCTL" in options, profile == "minimal")
                self.assertTrue(
                    all(
                        key not in options
                        for key in (
                            "POSIX_TIMERS",
                            "FRAME_POINTER",
                            "CC_OPTIMIZE_FOR_SIZE",
                            "VFAT_FS",
                            "GPIO_CDEV",
                            "INPUT_EVDEV",
                        )
                    )
                )
                self.assertFalse(list(source.iterdir()))

    def test_effective_optimization_and_kernel_binding(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            data = b"image"
            (root / "Image").write_bytes(data)
            for name in build.FLAG_SAMPLES:
                target = root / name
                target.parent.mkdir(parents=True, exist_ok=True)
                flags = "-Os" if name.startswith("init/") else "-Os -O2"
                target.with_name("." + target.name + ".cmd").write_text(
                    f"cmd := gcc {flags} -c sample.c\n"
                )
            build.record_flags(root, root)
            build.check_flags(root, data, True)
            record = json.loads((root / "optimization.json").read_text())
            self.assertEqual(record["optimization"]["kernel/time/timekeeping.o"], "-O2")
            for payload, lean in [(data, False), (data + b"x", True)]:
                with self.assertRaisesRegex(ValueError, "optimization"):
                    build.check_flags(root, payload, lean)

    def test_trim_does_not_change_scheduler_default(self):
        with patch.object(build, "build") as run:
            for switches, expected in [
                ([], 20),
                (["--lean"], 12),
                (["--hz", "16"], 16),
                (["--lean", "--hz", "16"], 16),
            ]:
                for profile in ("board", "minimal"):
                    argv = [
                        "build_control.py",
                        "--peripherals",
                        "--from-dir",
                        "input",
                        *switches,
                        "--trim",
                        profile,
                        "out",
                    ]
                    with patch("sys.argv", argv):
                        build.main()
                    self.assertEqual(run.call_args.args[2], expected)
                    self.assertEqual(run.call_args.args[5], "--lean" in switches)
                    self.assertEqual(run.call_args.args[6], profile)
