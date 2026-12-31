//! Independent signal fixtures and end-to-end circuit references.
use circuitcraft::{
    Backend,
    spectrum::{self, solve},
};
use serde_json::{Value, json};
use std::{
    f64::consts::{SQRT_2, TAU},
    process::Command,
};

const ADC: &str = include_str!("../examples/spectrum/adc-quality.json");
const PAIR: &str = include_str!("../examples/spectrum/two-tone.json");

fn close(x: f64, y: f64, tol: f64) {
    assert!((x - y).abs() <= tol, "{x} != {y} within {tol}");
}
fn samples(n: usize, fs: f64, f: impl Fn(f64) -> f64) -> Value {
    let values: Vec<_> = (0..n).map(|i| f(TAU * i as f64 / fs)).collect();
    json!({"source":{"kind":"samples","probe":"voltage","values":values,"sample_rate_hz":fs}})
}

#[test]
fn residual_includes_nyquist_harmonics_and_non_harmonic_spurs() {
    // Distortion alone is 3%. Add a 4% spur and 12% RMS at Nyquist
    // (no conjugate pair there). Total THD+N must be 13%.
    for scale in [1., 1e-135, 1e135] {
        let mut req = samples(2048, 2048., |a| {
            scale
                * (2.
                    + a.cos()
                    + 0.03 * (2. * a).sin()
                    + 0.04 * (19. * a).cos()
                    + 0.12 / SQRT_2 * (1024. * a).cos())
        });
        req["quality"] = json!({"fundamental_hz":1.});
        req["harmonics"] = json!({"fundamental_hz":1.,"max_order":4});
        for window in ["hann", "rectangular"] {
            req["window"] = json!(window);
            let r = solve(&req.to_string()).unwrap();
            let q = r.quality.unwrap();
            assert!(q.coherent);
            close(q.dc / scale, 2., 1e-12);
            close(q.signal_rms / scale, 1. / SQRT_2, 1e-12);
            close(q.noise_distortion_rms / scale, 0.13 / SQRT_2, 1e-12);
            close(q.thdn_percent.unwrap(), 13., 1e-10);
            close(q.thdn_db.unwrap(), 20. * 0.13_f64.log10(), 1e-10);
            close(q.sinad_db.unwrap(), -q.thdn_db.unwrap(), 1e-14);
            close(
                q.enob_bits.unwrap(),
                (SQRT_2 / (3_f64.sqrt() * 0.13)).log2(),
                1e-11,
            );
            close(r.harmonics.unwrap().thd_percent, 3., 1e-10);
        }
    }
}

#[test]
fn full_scale_correction_and_overrange_do_not_hide_clipping() {
    let mut req = samples(512, 512., |a| 1. + 0.5 * a.cos() + 0.005 * (3. * a).cos());
    req["quality"] = json!({"fundamental_hz":1.});
    let q0 = solve(&req.to_string()).unwrap().quality.unwrap();
    assert_eq!(q0.overrange_samples, None);
    req["quality"]["full_scale_peak"] = json!(1.);
    req["quality"]["midscale"] = json!(1.);
    let q1 = solve(&req.to_string()).unwrap().quality.unwrap();
    assert_eq!(q1.overrange_samples, Some(0));
    close(q1.enob_bits.unwrap() - q0.enob_bits.unwrap(), 1., 1e-10);
    close(q1.sinad_db.unwrap(), 40., 1e-10);
    req["quality"]["full_scale_peak"] = json!(0.4);
    let q2 = solve(&req.to_string()).unwrap().quality.unwrap();
    assert!(q2.overrange_samples.unwrap() > 0);
    assert!(q2.enob_bits.is_none());
    close(q2.sinad_db.unwrap(), 40., 1e-10);
    req["quality"]["quantizer_bits"] = json!(10);
    let q3 = solve(&req.to_string()).unwrap().quality.unwrap();
    assert_eq!(q3.overrange_samples, q2.overrange_samples);
    assert!(q3.enob_bits.is_none());
    assert!(q3.sinad_db.unwrap() < 30.);
}

#[test]
fn ideal_adc_matches_quantization_reference_and_exposes_uniform_code_centers() {
    for backend in [Backend::Dense, Backend::Sparse] {
        let r = spectrum::solve_with_backend(ADC, backend).unwrap();
        let q = r.quality.unwrap();
        close(q.lsb.unwrap(), 3.3 / 4096., 1e-15);
        close(q.noise_distortion_rms, q.lsb.unwrap() / 12_f64.sqrt(), 1e-6);
        close(q.sinad_db.unwrap(), 73.193, 0.01);
        close(q.enob_bits.unwrap(), 12., 0.01);
        assert_eq!(q.overrange_samples, Some(0));
        close(q.dc, 1.65, 1e-6);
        close(q.fundamental.peak, r.bins[31].peak, 1e-10);
        close(
            q.fundamental.peak,
            r.harmonics.unwrap().orders[0].peak,
            1e-10,
        );
    }
    let mut req = samples(8, 8., |_| 0.);
    req["source"]["values"] = json!([1., 0.9, 0.5, 0., -1., -0.9, -0.5, -0.1]);
    req["quality"] = json!({"fundamental_hz":1.,"quantizer_bits":2,"full_scale_peak":1.});
    let mut expected = samples(8, 8., |_| 0.);
    expected["source"]["values"] = json!([0.75, 0.75, 0.75, 0.25, -0.75, -0.75, -0.25, -0.25]);
    let a = solve(&req.to_string()).unwrap();
    let b = solve(&expected.to_string()).unwrap();
    for (u, v) in a.bins.iter().zip(b.bins) {
        close(u.peak, v.peak, 1e-12);
    }
}

#[test]
fn non_coherent_fit_does_not_turn_leakage_into_noise_or_unbounded_bits() {
    let mut req = samples(733, 10000., |t| 0.5 + (738.23 * t + 0.4).sin());
    req["quality"] = json!({"fundamental_hz":738.23});
    let record = solve(&req.to_string()).unwrap();
    let q = record.quality.unwrap();
    assert!(!q.coherent && q.below_resolution);
    assert!(q.sinad_db.is_none() && q.enob_bits.is_none() && q.thdn_percent.is_none());
    assert!(record.warnings.iter().any(|w| w.contains("Non-coherent")));
    close(q.noise_distortion_rms, 0., 1e-12);
    close(q.fundamental.peak, 1., 1e-12);
}

#[test]
fn stride_samples_actual_grid_and_excludes_breakpoints() {
    // 32 us delay from the start, every 16 us, last grid interval
    // truncated. The PWL breakpoint between two grid points isn't a sample.
    let req = json!({"source":{"kind":"transient","probe":"voltage","target":"x","start_s":32e-6,
           "stop_s":282e-6,"stride":8,
           "netlist":"ADC hold\nV1 x 0 SIN(0 1 7812.5)\nR1 x 0 1k\nV2 y 0 PWL(0 0 49u 2)\n.tran 2u 300u\n.end"},
           "quality":{"fundamental_hz":7812.5}});
    let report = solve(&req.to_string()).unwrap();
    assert_eq!(report.samples, 16);
    assert_eq!(serde_json::to_value(&report.source).unwrap()["stride"], 8);
    close(report.sample_rate_hz, 62500., 1e-8);
    close(report.bins[2].peak, 1., 1e-10);
    close(report.bins[2].phase_deg.unwrap(), 0., 1e-8);
    assert!(report.warnings.iter().any(|w| w.contains("anti-alias")));
    assert!(report.warnings.iter().any(|w| w.contains("off-grid")));
    for n in [0, 10_000] {
        let mut bad = req.clone();
        bad["source"]["stride"] = json!(n);
        assert!(solve(&bad.to_string()).is_err());
    }
}

#[test]
fn joint_cubic_fit_excludes_pure_harmonics_and_measures_six_products() {
    // y=x+0.05x^2+0.02x^3 with x=A(sin(a)+sin(b)).
    // Both sum/difference products have amplitude 0.05 A², and
    // each third-order product 3/4 × 0.02 A³.
    let a = 0.5_f64;
    let k2 = 0.05 * a.powi(2);
    let k3 = 0.75 * 0.02 * a.powi(3);
    let carrier = a + 3. * k3;
    for backend in [Backend::Dense, Backend::Sparse] {
        let r = spectrum::solve_with_backend(PAIR, backend)
            .unwrap()
            .intermodulation
            .unwrap();
        assert!(r.coherent);
        close(r.dc, k2, 1e-12);
        close(r.lower.peak, carrier, 1e-12);
        close(r.upper.peak, carrier, 1e-12);
        close(r.imd2_percent.unwrap(), 100. * k2 / carrier, 1e-10);
        close(r.imd3_percent.unwrap(), 100. * SQRT_2 * k3 / carrier, 1e-10);
        close(
            r.imd_percent.unwrap(),
            100. * k2.hypot(SQRT_2 * k3) / carrier,
            1e-10,
        );
        close(
            r.worst_close_in_im3_dbc.unwrap(),
            20. * (k3 / carrier).log10(),
            1e-9,
        );
        close(r.residual_rms, 0., 1e-12);
        assert_eq!(r.products.len(), 6);
        for (p, f) in r
            .products
            .iter()
            .zip([200., 2000., 700., 1300., 2900., 3100.])
        {
            close(p.tone.frequency_hz, f, 1e-10);
            close(p.tone.peak, if p.order == 2 { k2 } else { k3 }, 1e-12);
        }
    }
}

#[test]
fn unequal_off_bin_carriers_use_stronger_reference_and_ignore_harmonics() {
    let (a, b) = (815.32, 1132.065);
    let mut req = samples(4097, 20000., |t| {
        (a * t).cos() + 0.25 * (b * t).sin() + 0.04 * (3. * a * t).cos() + 0.02 * (2. * b * t).sin()
    });
    req["intermodulation"] = json!({"lower_hz":a,"upper_hz":b});
    let r = solve(&req.to_string()).unwrap().intermodulation.unwrap();
    assert!(!r.coherent && r.imd_percent.is_none());
    assert!(r.products.iter().all(|p| p.dbc.is_none()));
    let changed = samples(4097, 20000., |t| {
        (a * t).cos() + 0.25 * (b * t).sin() + 0.01 * ((2. * a - b) * t).cos()
    });
    req["source"] = changed["source"].clone();
    let r = solve(&req.to_string()).unwrap().intermodulation.unwrap();
    close(r.worst_close_in_im3_dbc.unwrap(), -40., 1e-9);
    close(r.imd_percent.unwrap(), 1. / 1_f64.hypot(0.25), 1e-9);
}

#[test]
fn invalid_groups_missing_tones_and_aliases_are_rejected() {
    let mut base = samples(1024, 10000., |t| (950. * t).cos());
    base["quality"] = json!({"fundamental_hz":950.});
    for (field, value) in [
        ("fundamental_hz", json!(2500)),
        ("fundamental_hz", json!(0)),
        ("fundamental_hz", json!(1)),
        ("midscale", json!(1)),
        ("full_scale_peak", json!(-1)),
        ("quantizer_bits", json!(12)),
        ("typo", json!(1)),
    ] {
        let mut bad = base.clone();
        bad["quality"][field] = value;
        assert!(solve(&bad.to_string()).is_err(), "{field}");
    }
    for bits in [1, 25] {
        let mut bad = base.clone();
        bad["quality"]["full_scale_peak"] = json!(2.);
        bad["quality"]["quantizer_bits"] = json!(bits);
        assert!(solve(&bad.to_string()).is_err());
    }
    base["harmonics"] = json!({"fundamental_hz":1000.,"max_order":3});
    assert!(solve(&base.to_string()).is_err());
    base["intermodulation"] = json!({"lower_hz":950.,"upper_hz":1100.});
    assert!(solve(&base.to_string()).is_err());
    base["harmonics"] = Value::Null;
    base["quality"] = Value::Null;
    // Missing the upper tone, aliasing of 3f2, a sub-bin spacing,
    // collision between f2 and 2f1, invalid frequency ordering.
    for (a, b) in [
        (950., 1100.),
        (950., 2100.),
        (950., 952.),
        (700., 1400.),
        (1100., 950.),
    ] {
        base["intermodulation"] = json!({"lower_hz":a,"upper_hz":b});
        assert!(solve(&base.to_string()).is_err(), "{a} {b}");
    }
}

#[test]
fn cli_preserves_legacy_fields_and_exposes_both_measurements() {
    for (name, field) in [
        ("adc-quality", "quality"),
        ("two-tone", "intermodulation"),
        ("tones", "harmonics"),
    ] {
        let cmd = Command::new(env!("CARGO_BIN_EXE_circuitcraft"))
            .args(["spectrum", &format!("examples/spectrum/{name}.json")])
            .output()
            .unwrap();
        assert!(cmd.status.success());
        let report: Value = serde_json::from_slice(&cmd.stdout).unwrap();
        assert!(report[field].is_object());
        if name == "tones" {
            assert!(report.get("quality").is_none() && report.get("intermodulation").is_none());
        }
    }
}

#[test]
fn in_band_uses_parseval_on_the_residual_and_preserves_full_band_enob() {
    for n in [1024, 1025] {
        let mut req = samples(n, n as f64, |t| {
            0.7 + (37. * t).cos() + 0.03 * (74. * t).sin() + 0.04 * (310. * t).sin()
        });
        req["quality"] = json!({"fundamental_hz":37.,"band_hz":[20.,300.5]});
        let q = solve(&req.to_string()).unwrap().quality.unwrap();
        close(q.thdn_percent.unwrap(), 5., 1e-10);
        let b = q.in_band.unwrap();
        close(b.thdn_percent.unwrap(), 3., 1e-10);
        close(b.first_bin_hz, 20., 1e-12);
        close(b.last_bin_hz, 300., 1e-12);
        req["quality"]["band_hz"] = json!([0., n as f64 / 2.]);
        let all = solve(&req.to_string()).unwrap().quality.unwrap();
        close(all.in_band.unwrap().thdn_percent.unwrap(), 5., 1e-10);
        assert_eq!(all.enob_bits, q.enob_bits);
    }
    let mut req = samples(1024, 1024., |t| (37. * t).cos() + 0.01 * (512. * t).cos());
    req["quality"] = json!({"fundamental_hz":37.,"band_hz":[0,512]});
    let q = solve(&req.to_string()).unwrap().quality.unwrap();
    close(q.in_band.unwrap().noise_distortion_rms, 0.01, 1e-12);
    for band in [[-1., 511.], [0., 513.], [38., 511.], [37., 37.], [0., 36.]] {
        req["quality"]["band_hz"] = json!(band);
        assert!(solve(&req.to_string()).is_err());
    }
    req["quality"] = json!({"fundamental_hz":37.1,"band_hz":[0,512]});
    assert!(solve(&req.to_string()).is_err());
}
