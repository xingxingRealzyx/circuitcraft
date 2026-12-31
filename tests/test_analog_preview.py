"""Known terminal responses and equal-length numerical corruptions."""
import math
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from check_preview import analog_checks


def bias(v, name="out"):
    return dict(kind="op", voltages_v={name: [v]})


def ac(points, start, steps, transfer, name="out"):
    frequencies = [start * 10**(i / steps) for i in range(points)]
    values = [transfer(f) for f in frequencies]
    return dict(kind="ac", frequency_hz=frequencies, voltages_v={name: [[v.real, v.imag] for v in values]})


def tran(step, **volts):
    t = [step * i for i in range(len(next(iter(volts.values()))))]
    return dict(kind="tran", time_s=t, voltages_v=volts)


def check(name, *analyses):
    return analog_checks(name + ".cir", dict(analyses=analyses))


class AnalogPreviewTests(unittest.TestCase):
    def test_reset_transient_and_phase(self):
        sweep = ac(31, 1, 10, lambda f: 1 / (1 + 2j * math.pi * f * .01), "RESET")
        # Exact recurrence for a linear ramp, then exponential relaxation.
        drop = math.exp(-.001)
        out = [0.]
        for i in range(5000):
            source, delta = .33 * min(i, 10), .33 if i < 10 else 0.
            out.append(source + (out[-1] - source) * drop + delta * (1 - 1000 * (1 - drop)))
        analyses = (bias(0, "RESET"), sweep, tran(10e-6, RESET=out))
        self.assertAlmostEqual(check("orion-reset", *analyses)["reset_50ms_v"], 3.27765, places=5)
        out[1234] += .001
        with self.assertRaisesRegex(ValueError, "ramp"):
            check("orion-reset", *analyses)
        out[1234] -= .001
        sweep["voltages_v"]["RESET"][10][1] *= -1
        with self.assertRaisesRegex(ValueError, "phase"):
            check("orion-reset", *analyses)

    def test_driver_falling_slew(self):
        def transfer(f):
            inverse = 1e-5 + 1j * f / 5e6
            return (1 + 1e-8 * inverse) / (1 + 1.00100001 * inverse)

        sweep = ac(141, 10, 20, transfer)
        low, high = .501 * transfer(0).real, 2.501 * transfer(0).real
        wave = [low + min(2., max(0., (i - 100) / 100), max(0., (800 - i) / 100))
                * (high - low) / 2 for i in range(1001)]
        args = (bias(low), sweep, tran(10e-9, out=wave))
        self.assertLess(check("driver", *args)["fall_v_per_us"], -.99)
        wave[750] += .1
        with self.assertRaisesRegex(ValueError, "slew"):
            check("driver", *args)

    def test_instrumentation_dc_and_rolloff(self):
        sweep = ac(61, 100, 12, lambda f: 11 / (1 - 22 * (f / 1e7)**2 + 13j * f / 1e7))
        x = [(i - 10) / 100 for i in range(21)]
        y = [1.65 + 11 * v for v in x]
        args = (bias(1.76), dict(kind="dc", values=x, voltages_v=dict(out=y)), sweep)
        self.assertAlmostEqual(check("instrumentation", *args)["differential_gain_v_per_v"], 11)
        y[5] += .01
        with self.assertRaisesRegex(ValueError, "differential"):
            check("instrumentation", *args)
        y[5] -= .01
        sweep["voltages_v"]["out"][-1] = [11, 0]
        with self.assertRaisesRegex(ValueError, "gain"):
            check("instrumentation", *args)

    def test_comparator_rejects_spurious_reversal(self):
        wave = [3.3 / 1.0002 if 560 <= i < 1928 else 0 for i in range(3201)]
        report = tran(10e-9, out=wave)
        self.assertAlmostEqual(check("comparator", report)["rising_s"] * 1e6, 5.6, places=2)
        wave[1510] = 0
        with self.assertRaisesRegex(ValueError, "hysteresis"):
            check("comparator", report)

    def test_acquisition_rc_and_hold(self):
        def channel(rs):
            a = [.25] * 1001
            decay = math.exp(-1e-8 / ((rs + 80) * 20e-12))
            for i in range(1, len(a)):
                target = 2.5 if i < 500 else .5
                on = 200 < i < 300 or 700 < i < 800
                a[i] = target + (a[i-1] - target) * decay if on else a[i-1]
            return a

        lag = channel(100000)
        report = tran(10e-9, sampled=channel(1000), lag=lag)
        self.assertAlmostEqual(check("acquisition", report)["fast_3p1us_v"], 2.5)
        lag[410] -= .001
        with self.assertRaisesRegex(ValueError, "hold"):
            check("acquisition", report)
        lag[410] += .001
        lag[233] += .001
        with self.assertRaisesRegex(ValueError, "RC"):
            check("acquisition", report)

    def test_preamp_integral_and_spectrum(self):
        frequencies = [20 * 10**(i / 40) for i in range(122)] + [22050]
        gain = [2 / abs(1.00002 + 1j * f / 5e6) for f in frequencies]
        white = 4 * 1.380649e-23 * 300.15 * 7000 + (1.6e-9)**2 + 2 * (4e-9)**2
        density = [math.sqrt(white + 1.6e-15 / f) for f in frequencies]
        noise = dict(kind="noise", output="out", source="VIN", input_unit="V", frequency_hz=frequencies,
                     gain=gain, input_per_sqrt_hz=density, input_rms=1.824489e-6, output_rms_v=3.648894e-6,
                     output_v_per_sqrt_hz=[x * h for x, h in zip(density, gain)])
        op = bias(2 / 1.00002)
        self.assertGreater(check("preamp", op, noise)["output_rms_v"], 3e-6)
        density[10] *= 2
        with self.assertRaisesRegex(ValueError, "density"):
            check("preamp", op, noise)
        density[10] /= 2
        noise["input_rms"] *= 1000
        with self.assertRaisesRegex(ValueError, "integrated"):
            check("preamp", op, noise)

    def test_invalid_analysis_sequence(self):
        with self.assertRaisesRegex(ValueError, "unexpected analog"):
            check("preamp", bias(1), bias(1))


if __name__ == "__main__":
    unittest.main()
