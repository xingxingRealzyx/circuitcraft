use circuitcraft::{
    Backend,
    spectrum::{self, Origin, solve},
};
use num_complex::Complex64 as C;
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use std::{
    f64::consts::TAU,
    io::Write,
    process::{Command, Stdio},
};

const TONES: &str = include_str!("../examples/spectrum/tones.json");
const RECTIFIER: &str = include_str!("../examples/spectrum/rectifier.json");

fn close(a: f64, b: f64, tol: f64) {
    assert!(
        (a - b).abs() < tol,
        "got {a}, expected {b}, tolerance {tol}"
    );
}

fn samples(values: &[f64], fs: f64) -> Value {
    json!({"source":{"kind":"samples","probe":"voltage","values":values,"sample_rate_hz":fs}})
}

#[test]
fn fft_matches_direct_dft_for_even_odd_and_prime_lengths() {
    for n in [8, 11, 24, 31, 32, 53, 127] {
        let x: Vec<_> = (0..n)
            .map(|i| ((17 * i * i + 3 * i + 27) % 31) as f64 * 0.125 - 2.)
            .collect();
        let mut request = samples(&x, 1_000. * n as f64);
        for window in ["rectangular", "hann"] {
            request["window"] = json!(window);
            let r = solve(&request.to_string()).unwrap();
            assert_eq!(r.bins.len(), n / 2 + 1);
            let gain = if window == "rectangular" { 1. } else { 0.5 };
            assert_eq!(r.coherent_gain, gain);
            for (k, b) in r.bins.iter().enumerate() {
                let z = x
                    .iter()
                    .enumerate()
                    .map(|(j, y)| {
                        let angle = TAU * j as f64 / n as f64;
                        let win = if window == "rectangular" {
                            1.
                        } else {
                            0.5 - 0.5 * angle.cos()
                        };
                        C::cis(-(k as f64) * angle) * (win * y)
                    })
                    .sum::<C>()
                    / (n as f64 * gain);
                let expected = if k == 0 || 2 * k == n { z } else { 2. * z };
                close(b.frequency_hz, k as f64 * 1000., 1e-9);
                close(b.peak, expected.norm(), 1e-12);
                if b.peak > 1e-10 {
                    close(
                        (C::from_polar(b.peak, b.phase_deg.unwrap().to_radians()) - expected)
                            .norm(),
                        0.,
                        1e-12,
                    );
                }
            }
        }
    }
}

#[test]
fn coherent_three_tone_example_and_cli_preserve_amplitudes() {
    let r = solve(TONES).unwrap();
    assert_eq!(r.format, "circuitcraft.spectrum/1");
    assert_eq!(r.unit, "V");
    assert_eq!(
        r.input_sha256,
        format!("{:x}", Sha256::digest(TONES.as_bytes()))
    );
    close(r.mean, 0.5, 1e-13);
    close(
        r.rms,
        (0.25_f64 + 0.5 * (1. + 0.03 * 0.03 + 0.04 * 0.04)).sqrt(),
        1e-13,
    );
    let h = r.harmonics.unwrap();
    assert!(h.coherent && r.warnings.is_empty());
    for (i, a) in [1., 0.03, 0.04].into_iter().enumerate() {
        close(h.orders[i].peak, a, 1e-13);
        close(r.bins[i + 1].peak, a, 1e-13);
    }
    close(h.thd_percent, 5., 1e-11);
    close(h.residual_rms, 0., 1e-13);
    let mut cli = Command::new(env!("CARGO_BIN_EXE_circuitcraft"))
        .args(["spectrum", "-"])
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .spawn()
        .unwrap();
    cli.stdin
        .take()
        .unwrap()
        .write_all(TONES.as_bytes())
        .unwrap();
    let run = cli.wait_with_output().unwrap();
    assert!(run.status.success());
    let output: Value = serde_json::from_slice(&run.stdout).unwrap();
    assert_eq!(output["format"], r.format);
    assert_eq!(output["input_sha256"], r.input_sha256);
    assert_eq!(output["harmonics"]["thd_percent"], h.thd_percent);
}

#[test]
fn off_bin_joint_fit_recovers_signed_dc_amplitudes_and_phase() {
    let n = 337;
    let fs = 24_000.;
    let f = 813.75;
    let x: Vec<_> = (0..n)
        .map(|j| {
            let phase = TAU * f * j as f64 / fs;
            -0.7 + 1.2 * (phase - 0.42).cos()
                + 0.024 * (2. * phase).sin()
                + 0.012 * (3. * phase + 0.4).cos()
        })
        .collect();
    let t: Vec<_> = (0..n).map(|j| 0.08 + (j as f64) / fs).collect();
    let mut req = json!({
        "source":{"kind":"samples","probe":"current","time_s":t,"values":x},
        "harmonics":{"fundamental_hz":f,"max_order":5}
    });
    for window in ["hann", "rectangular"] {
        req["window"] = json!(window);
        let r = solve(&req.to_string()).unwrap();
        let h = r.harmonics.unwrap();
        assert_eq!(r.unit, "A");
        close(r.start_s, 0.08, 1e-13);
        close(r.sample_rate_hz, fs, 1e-9);
        assert!(!h.coherent);
        assert!(r.warnings.iter().any(|w| w.contains("leakage")));
        close(h.dc, -0.7, 1e-12);
        close(h.orders[0].peak, 1.2, 1e-12);
        close(
            h.orders[0].phase_deg.unwrap(),
            (-0.42_f64).to_degrees(),
            1e-9,
        );
        close(h.orders[1].phase_deg.unwrap(), -90., 1e-9);
        close(h.orders[2].peak, 0.012, 1e-12);
        close(h.orders[2].phase_deg.unwrap(), 0.4_f64.to_degrees(), 1e-9);
        close(h.thd_percent, 5_f64.sqrt(), 1e-10);
        close(h.residual_rms, 0., 1e-12);
    }
}

#[test]
fn independent_shockley_loadline_recovers_rectifier_spectrum() {
    // Solve the memoryless diode load line with bisection, independently of
    // the transient integrator, nonlinear stamping and harmonic regression.
    let vt = 300.15 * 1.380649e-23 / 1.602176634e-19;
    let n = 400;
    let output: Vec<_> = (0..n)
        .map(|j| {
            let v = (TAU * j as f64 / 200.).sin();
            let (mut lo, mut hi) = (-1., 1.);
            for _ in 0..64 {
                let guess = 0.5 * (lo + hi);
                if 1e-12 * ((v - guess) / vt).exp_m1() > guess / 1000. {
                    lo = guess;
                } else {
                    hi = guess;
                }
            }
            0.5 * (lo + hi)
        })
        .collect();
    let reference: Vec<_> = (1..=10)
        .map(|order| {
            let z = output
                .iter()
                .enumerate()
                .map(|(j, &v)| C::cis(-TAU * (order * j) as f64 / 200.) * v)
                .sum::<C>();
            z.norm() * 2. / n as f64
        })
        .collect();
    let expected = 100. * reference[1..].iter().map(|v| v * v).sum::<f64>().sqrt() / reference[0];
    for backend in [Backend::Dense, Backend::Sparse] {
        let r = spectrum::solve_with_backend(RECTIFIER, backend).unwrap();
        assert!(
            matches!(r.source,Origin::Transient {matrix,extra_breakpoints:0,..} if matrix.backend==backend)
        );
        assert_eq!(r.samples, n);
        close(r.bin_hz, 500., 1e-9);
        let h = r.harmonics.unwrap();
        for (k, &amp) in reference.iter().enumerate() {
            close(h.orders[k].peak, amp, 1e-9);
            close(r.bins[(k + 1) * 2].peak, amp, 1e-9);
        }
        close(h.thd_percent, expected, 1e-6);
        assert!(h.residual_rms > 0.002 && r.warnings.iter().any(|w| w.contains("residual")));
    }
}

#[test]
fn transient_current_and_differential_voltage_use_regular_half_open_grid() {
    let deck = "Nonuniform transient\nVin IN 0 SIN(0 2 1k)\nR1 IN out 2k\nR2 out 0 2k\nV2 aux 0 PWL(0 0 0.137m 1 1.237m 0)\n.tran 10u 2m\n.end";
    let mut req = json!({
        "source":{"kind":"transient","netlist":deck,"probe":"voltage","target":"in","reference":"OUT", "start_s":0.001},
        "harmonics":{"fundamental_hz":1000.,"max_order":5}
    });
    let r = solve(&req.to_string()).unwrap();
    assert_eq!(r.samples, 100);
    assert!(matches!(
        r.source,
        Origin::Transient {
            extra_breakpoints: 1,
            ..
        }
    ));
    close(r.bins[1].peak, 1., 1e-10);
    close(r.bins[1].phase_deg.unwrap(), -90., 1e-9);
    close(r.harmonics.unwrap().thd_percent, 0., 1e-9);
    assert!(r.warnings.iter().any(|s| s.contains("off-grid")));
    req["source"]["reference"] = json!("0");
    close(solve(&req.to_string()).unwrap().bins[1].peak, 2., 1e-10);
    req["source"]["probe"] = json!("current");
    req["source"]["target"] = json!("r2");
    req["source"].as_object_mut().unwrap().remove("reference");
    req["source"]["start_s"] = json!(0.);
    req["source"]["stop_s"] = json!(0.001);
    let current = solve(&req.to_string()).unwrap();
    assert_eq!(current.samples, 100);
    assert_eq!(current.unit, "A");
    close(current.bins[1].peak, 0.0005, 1e-13);
}

#[test]
fn invalid_sources_bounds_and_harmonics_are_rejected() {
    let mut req: Value = serde_json::from_str(RECTIFIER).unwrap();
    for (field, value) in [
        ("netlist", json!("invalid\nV1 in 0 DC 1\n.op\n.end")),
        ("target", json!("GHOST")),
        ("reference", json!("OUT")),
        ("start_s", json!(0.000001)),
        ("stop_s", json!(0.0005)),
        ("stop_s", json!(0.0031)),
        ("extra", json!(true)),
    ] {
        let mut test = req.clone();
        test["source"][field] = value;
        assert!(solve(&test.to_string()).is_err(), "{field}");
    }
    req["source"] = json!({"kind":"samples","probe":"voltage","values":[1,2,3,4,1,2,3,4],"sample_rate_hz":8000});
    for (field, value) in [
        ("values", json!([1, 2, 3])),
        ("sample_rate_hz", json!(0)),
        ("time_s", json!([0, 1, 2, 3, 4, 5, 6, 7])),
    ] {
        let mut test = req.clone();
        test["harmonics"] = Value::Null;
        test["source"][field] = value;
        assert!(solve(&test.to_string()).is_err(), "{field}");
    }
    req["source"]
        .as_object_mut()
        .unwrap()
        .remove("sample_rate_hz");
    for t in [
        json!([0, 1, 2, 3, 4, 5, 6]),
        json!([0, 1, 2, 3, 4, 4, 6, 7]),
        json!([0, 1, 2, 3, 4, 5, 6, 8]),
    ] {
        req["source"]["time_s"] = t;
        req["harmonics"] = Value::Null;
        assert!(solve(&req.to_string()).is_err());
    }
    for (hz, order) in [
        (0., 3),
        (500., 2),
        (1000., 1),
        (1000., 33),
        (4000., 2),
        (2700., 3),
    ] {
        let mut test: Value = serde_json::from_str(TONES).unwrap();
        test["harmonics"] = json!({"fundamental_hz":hz,"max_order":order});
        assert!(solve(&test.to_string()).is_err());
    }
    let mut test = samples(&[1.; 16], 16_000.);
    assert_eq!(solve(&test.to_string()).unwrap().bins[1].phase_deg, None);
    test["harmonics"] = json!({"fundamental_hz":1000,"max_order":2});
    assert!(
        solve(&test.to_string())
            .unwrap_err()
            .contains("fundamental absent")
    );
    assert!(solve(&samples(&vec![0.; 100_001], 1_000.).to_string()).is_err());
    assert!(solve(&" ".repeat(spectrum::MAX_REQUEST_BYTES + 1)).is_err());
}

#[test]
fn zero_dc_and_nyquist_are_not_doubled() {
    for peak in [0., 1e-150, 1e150] {
        let mut data = [peak; 32];
        for value in data.iter_mut().skip(1).step_by(2) {
            *value = -peak;
        }
        let r = solve(&samples(&data, 32000.).to_string()).unwrap();
        assert_eq!(r.bins.len(), 17);
        assert_eq!(r.bins[0].peak, 0.);
        assert_eq!(r.bins[16].peak, peak);
        assert_eq!(r.bins[16].frequency_hz, 16_000.);
        assert_eq!(r.rms, peak);
    }
}
