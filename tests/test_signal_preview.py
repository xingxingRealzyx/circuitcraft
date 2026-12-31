"""Fault injection against compact, synthetic circuit reports, without a CLI."""
import math
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from check_preview import signal_checks


def rc(v, low, high, dt, tau):
    # Independent affine particular solution plus a decaying homogeneous term.
    shift = tau * (high - low) / dt
    return (high - shift) + (v - low + shift) * math.exp(-dt / tau)


class SignalPreviewTests(unittest.TestCase):
    def test_quantizer_band_power(self):
        step, peak = 125000 / 4096, 1.5
        bins = [dict(frequency_hz=i*step, peak=0.) for i in range(2049)]
        bins[31]["peak"] = peak
        signal = peak / math.sqrt(2)
        tone = dict(frequency_hz=step*31, peak=peak, phase_deg=-90)

        def band(noise):
            return dict(noise_distortion_rms=noise, sinad_db=20*math.log10(signal/noise),
                        thdn_percent=100*noise/signal)

        # Assign one residual line in band and one at Nyquist. The latter is
        # single sided and must not incur the sinusoidal 1/sqrt(2) factor.
        full, audio = .00023223, .00013531
        bins[41]["peak"] = audio * math.sqrt(2)
        bins[-1]["peak"] = math.sqrt(full*full - audio*audio)
        in_band = dict(band_hz=[20, 20000], first_bin_hz=step, last_bin_hz=655*step, **band(audio))
        q = dict(coherent=True, quantizer_bits=12, overrange_samples=0, lsb=3.3/4096, fundamental=tone,
                 signal_rms=signal, dc=1.65, in_band=in_band, enob_bits=12.002, **band(full))
        report = dict(samples=4096, sample_rate_hz=125000, window="rectangular", bins=bins, quality=q)
        self.assertGreater(signal_checks("adc-quality.json", report)["sinad_db"], 73)
        bins[41]["peak"], bins[800]["peak"] = 0, bins[41]["peak"]
        with self.assertRaisesRegex(ValueError, "integrated residual"):
            signal_checks("adc-quality.json", report)

    def test_two_tone_intermodulation(self):
        carrier, second, third = .505625, .0125, .001875
        bins = [dict(frequency_hz=i*100, peak=0., phase_deg=None) for i in range(501)]

        def tone(f, v, phi):
            bins[f//100].update(peak=v, phase_deg=phi)
            return dict(bins[f//100])

        products = []
        for f, phi in [(200, 0), (2000, -180), (700, -90), (1300, -90), (2900, 90), (3100, 90)]:
            order, peak = (2, second) if f in [200, 2000] else (3, third)
            products.append(dict(order=order, tone=tone(f, peak, phi), dbc=20*math.log10(peak/carrier)))
        imd = dict(lower=tone(900, carrier, -90), upper=tone(1100, carrier, -90), dc=second,
                   coherent=True, products=products, worst_close_in_im3_dbc=-48.61654534)
        report = dict(intermodulation=imd, bins=bins)
        self.assertLess(signal_checks("two-tone.json", report)["im3_dbc"], -48.)
        bins[7]["phase_deg"] = 90
        with self.assertRaisesRegex(ValueError, "phasor"):
            signal_checks("two-tone.json", report)

    def test_stability_requires_complete_sweep_and_margin(self):
        points = []
        for i in range(601):
            f = 10**(i/100)
            h = 4 / (1 + 1j*f/1000)**3
            angle = math.degrees(math.atan2(h.imag, h.real))
            points.append(dict(frequency_hz=f, gain_db=20*math.log10(abs(h)),
                               phase_deg=angle if angle <= 0 else angle-360))
        report = dict(status="margins_available", points=points,
                      unity_gain_crossings=[dict(direction="falling", frequency_hz=1232.8, phase_margin_deg=27.143)],
                      phase_crossings=[dict(direction="falling", frequency_hz=1732.05, gain_margin_db=6.021)],
                      minimum_phase_margin_deg=27.143, minimum_gain_margin_db=6.021)
        self.assertGreater(signal_checks("three-pole.json", report)["phase_margin_deg"], 27)
        report["minimum_phase_margin_deg"] = 42
        with self.assertRaisesRegex(ValueError, "margin"):
            signal_checks("three-pole.json", report)
        points[302]["gain_db"] += .01
        with self.assertRaisesRegex(ValueError, "response"):
            signal_checks("three-pole.json", report)

    def test_buck_weights_and_startup(self):
        # Nonuniform grid with a short extra interval near the leading edge.
        waveform = dict(time_s=[348e-6, 348.1e-6, 349e-6, 350e-6], voltage_v=[2.393, 2.3944, 2.407, 2.393],
                        current_a=[1.075, 1.1, 1.325, 1.075])
        rms = math.sqrt(.275 * 1.075**2 + .475 * 1.325**2 + .25 * 1.1**2)
        stats = dict(mean_v=2.4, mean_a=1.2, rms_a=rms, ripple_v_pp=.014, peak_abs_a=1.325)
        report = dict(last_cycle=waveform, steady_state=stats, period_s=2e-6, cycles_in_tolerance=5,
                      drift_detected=False, peak_v=3.2, peak_current_a=1.9, status="out_of_spec",
                      violations=["peak_voltage", "peak_current"])
        self.assertAlmostEqual(signal_checks("buck.json", report)["mean_v"], 2.4)
        report["status"] = "within_limits"
        with self.assertRaisesRegex(ValueError, "startup"):
            signal_checks("buck.json", report)
        stats["mean_v"] = sum(waveform["voltage_v"]) / 4
        with self.assertRaisesRegex(ValueError, "integrals"):
            signal_checks("buck.json", report)

    def test_divider_tick_alignment(self):
        t = [(10*i+j)*1e-6 for i in range(10) for j in [0, 1, 2, 4, 6, 8]] + [100e-6]
        q = [False, True]*5 + [False]
        clk = [0.] + [3.3*bit for bit in q[:-1] for _ in range(6)]
        out = [0.]
        for i in range(1, len(t)):
            out.append(rc(out[-1], clk[i-1], clk[i], t[i]-t[i-1], 10e-6))
        i_c = [(u-v)/1000 for u, v in zip(clk, out)]
        report = dict(time_s=t, voltages_v=dict(clk=clk, out=out), currents_a=dict(C1=i_c),
                      tick_indices=list(range(0, 61, 6)), digital=dict(q=q, q_bar=[not bit for bit in q]))
        self.assertEqual(signal_checks("divider.json", report)["high_ticks"], 5)
        report["tick_indices"][4] += 1
        with self.assertRaisesRegex(ValueError, "toggle"):
            signal_checks("divider.json", report)

    def test_feedback_checks_activity_before_decimation(self):
        t, drive, y = [], [], []
        pattern = [False]*3 + [True]*5
        state = 1.85321316
        for i in range(201):
            high = 3.3*pattern[i % 8]
            before = 3.3*pattern[(i-1) % 8]
            t.append(.38 + i*1e-4)
            drive.append(before)
            y.append(state)
            if i < 200:
                mid = rc(state, before-.5, high-.5, 10, 1000)
                t.append(t[-1] + 48e-6)
                drive.append(high)
                y.append(rc(mid, high-.5, high-.5, 38, 1000))
                state = rc(mid, high-.5, high-.5, 90, 1000)
        clocks = list(range(0, 200, 13)) + [200]
        heat = dict(high_ticks=125, transitions=50, drive_intervals=200, high_intervals=125)
        cap = dict(tick_numbers=[3800+i for i in clocks], activity=dict(heat=heat), repeat=dict(period_ticks=8),
                   comparison=dict(passed=True, compared_ticks=193, digital_mismatches=0))
        report = dict(time_s=t, voltages_v=dict(drive=drive, sense=y), currents_a=dict(Iload=[.0005]*401),
                      capture=cap, tick_indices=[2*i for i in clocks], digital=dict(heat=[pattern[i%8] for i in clocks]))
        self.assertEqual(signal_checks("settling.json", report)["high_ticks"], 125)
        heat["high_ticks"] = sum(report["digital"]["heat"])
        with self.assertRaisesRegex(ValueError, "activity"):
            signal_checks("settling.json", report)
        report["digital"]["heat"][0] = True
        with self.assertRaisesRegex(ValueError, "tick"):
            signal_checks("settling.json", report)

    def test_trace_rejects_kcl_break(self):
        t = [i*1e-6 for i in range(201)]
        drive = [3.3 if 1 <= i % 100 <= 51 else 0 for i in range(201)]
        # Solve each trapezoidal step by bisection on diode current.
        diode, out, amps = [0.], [0.], [0.]
        for source in drive[1:]:
            left, right = 0., .033
            for _ in range(68):
                i = .5 * (left + right)
                v = i + .0258649257863 * math.log1p(i / 1e-12)
                current = (source - v) / 100 - i
                if v - out[-1] > .5 * (amps[-1] + current):
                    right = i
                else:
                    left = i
            diode.append(i)
            out.append(v)
            amps.append(current)
        report = dict(time_s=t, voltages_v=dict(out=out), currents_a=dict(C1=amps, D1=diode))
        self.assertLess(signal_checks("trace.json", report)["max_kcl_error_a"], 1e-10)
        amps[45] += .0005
        with self.assertRaisesRegex(ValueError, "KCL"):
            signal_checks("trace.json", report)
        amps[45] -= .0005
        out[1], diode[1], amps[1] = 0, 0, .033
        with self.assertRaisesRegex(ValueError, "charge"):
            signal_checks("trace.json", report)

    def test_long_trace_dip_is_between_display_samples(self):
        t = [.22 + i*.0002 for i in range(151)]
        edge = rc(rc(3.3, 3.3, 2.8, 50, 100), 2.8, 3.3, 10, 100)
        y = [3.3 if x <= .230001 else 3.3 + (edge-3.3)*math.exp(-1e4*(x-.23006)) for x in t]
        low = dict(min=3.1789, min_time_s=.230058)
        report = dict(time_s=t, check=dict(grid_samples=250001), extrema={"V(out)": low},
                      voltages_v={"in": [3.3]*151, "out": y}, currents_a=dict(C1=[(3.3-v)/1e3 for v in y]))
        self.assertGreater(signal_checks("long-trace.json", report)["captured_min_v"], low["min"])
        low.update(min=min(y), min_time_s=t[y.index(min(y))])
        with self.assertRaisesRegex(ValueError, "narrow dip"):
            signal_checks("long-trace.json", report)


if __name__ == "__main__":
    unittest.main()
