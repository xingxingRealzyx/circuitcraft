"""Binary ngspice fixtures generated locally, with no model dependency."""
from array import array
import math
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))

import power_waveforms as wave


def raw(times=(0., .5e-9, 1.5e-9, 2e-9)):
    header = (f"Title: example\nDate: Thu Dec 31 00:00:00  2026\nCommand: ngspice-47, Build \n"
              f"Plotname: Transient Analysis\nFlags: real\nNo. Variables: 3\nNo. Points: {len(times)}   \n"
              "Variables:\n\t0\ttime\ttime\n\t1\tv(in)\tvoltage\n\t2\ti(v1)\tcurrent\nBinary:\n")
    return header.encode("ascii") + array("d", (x for t in times for x in (t, 1., -2.))).tobytes()


class Raw(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "trace.raw"

    def read(self, data, **kwargs):
        self.path.write_bytes(data)
        opts = dict(voltages=["In"], currents=["V1"], max_step_ns=1., stop_us=.002)
        return wave.read_raw(self.path, **dict(opts, **kwargs))

    def test_all_samples_with_original_names(self):
        data = self.read(raw())
        self.assertEqual(list(data), ["time", "In", "V1"])
        self.assertTrue(all(isinstance(a, array) and a.typecode == "d" for a in data.values()))
        self.assertEqual(list(data["time"]), [0., .5e-9, 1.5e-9, 2.e-9])
        self.assertEqual(list(data["In"]), [1.] * 4)
        self.assertEqual(list(data["V1"]), [-2.] * 4)

    def test_reject_header_and_probe_changes(self):
        for old, new in ((b"ngspice-47", b"ngspice-46"), (b"real", b"real fastaccess"),
                         (b"Flags: real", b"Flags: complex\nFlags: real"),
                         (b"Transient Analysis", b"AC Analysis"), (b"Variables: 3", b"Variables: 4"),
                         (b"Points: 4", b"Points: 10000001"), (b"v(in)", b"v(out)"),
                         (b"i(v1)", b"i(V1)"), (b"voltage", b"current"),
                         (b"2\ti(v1)", b"1\ti(v1)"), (b"Binary:", b"Values:")):
            with self.subTest(old=old, new=new), self.assertRaises(ValueError):
                self.read(raw().replace(old, new))
        for opts in (dict(currents=["in"]), dict(currents=["time"]),
                     dict(voltages=["In", "IN"]), dict(voltages="In")):
            with self.subTest(opts=opts), self.assertRaises(ValueError):
                self.read(raw(), **opts)

    def test_reject_truncated_extra_and_nonfinite(self):
        for value in (raw()[:-1], raw() + b"\0", raw() * 2, raw()[:-8] + array("d", [math.inf]).tobytes()):
            with self.assertRaises(ValueError):
                self.read(value)
        with patch.object(wave, "MAX_BYTES", 95), self.assertRaises(ValueError):
            self.read(raw())

    def test_first_interval_stop_and_strict_order(self):
        for ns in ((.01, 1., 2.), (0., 1.01, 2.), (0., .5, .5, 1.5, 2.),
                   (0., 1., .5, 1.5, 2.), (0., 1., 1.99), (0., 1., 2., 2.01)):
            with self.subTest(ns=ns), self.assertRaises(ValueError):
                self.read(raw([n * 1.e-9 for n in ns]))
        for cap in (0., -1., math.nan, math.inf):
            with self.assertRaises(ValueError):
                self.read(raw(), max_step_ns=cap)

    def test_step_across_binary_read_blocks(self):
        times = [i * 1.e-9 for i in range(8194)]
        self.assertEqual(len(self.read(raw(times), stop_us=8.193)["time"]), len(times))
        times[8192] += .5e-9
        with self.assertRaisesRegex(ValueError, "incomplete raw grid"):
            self.read(raw(times), stop_us=8.193)


class Compare(unittest.TestCase):
    def test_interpolates_at_every_left_sample_and_weights_time(self):
        left = dict(time=[0., .25, .75, 1.], V1=[1., 1.5, 2.5, 3.], out=[2., 0., 4., 0.])
        right = dict(time=array("d", [0., .125, .5, 1.]), out=array("d", [0.] * 4),
                     V1=array("d", [1., 1.25, 2., 3.]))
        result = wave.compare(left, right)
        self.assertEqual(result["V1"], dict(rms=0., max_abs=0.))
        self.assertEqual(result["out"]["max_abs"], 4.)
        self.assertAlmostEqual(result["out"]["rms"], math.sqrt(.125 * 4 + .375 * 16))
        self.assertNotEqual(result["out"], wave.compare(right, left)["out"])

    def test_no_silent_truncation_extrapolation_or_skipped_bad_sample(self):
        normal = dict(time=[0., 1.], v=[1., 1.])
        for bad in (dict(time=[0., 1.], V=[1., 1.]), dict(time=[0., 1.], v=[1.]),
                    dict(time=[0., 1.01], v=[1., 1.]), dict(time=[.01, 1.], v=[1., 1.]),
                    dict(time=[0., .5, 1.], v=[1., math.nan, 1.]),
                    dict(time=[0., .5, .5, 1.], v=[1.] * 4), dict(time=[0.], v=[1.])):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                wave.compare(normal, bad)


if __name__ == "__main__":
    unittest.main()
