use circuitcraft::{AnalysisResult, Backend, solve_with_backend};
use std::f64::consts::TAU;

const EXAMPLE: &str = include_str!("../examples/power/magnetics.cir");
const R_DC: f64 = 0.04;
const R_SKIN: f64 = 0.2;
const L_SKIN: f64 = 100e-9;
const KNEE: f64 = 1.5;

fn close(observed: f64, expected: f64) {
    let scale = expected.abs().max(1.);
    assert!(
        (observed - expected).abs() <= 1e-10 * scale,
        "got {observed:e}, expected {expected:e}"
    );
}

#[test]
fn biased_port_impedance_and_loss_match_the_network() {
    // At |I| = IKNEE the differential inductance lies halfway between
    // the small-signal and asymptotic values. The parallel leg is separate.
    for backend in [Backend::Dense, Backend::Sparse] {
        for (bias, l_inc) in [(0., 8e-6), (KNEE, 5e-6), (-KNEE, 5e-6), (2. * KNEE, 3.2e-6)] {
            let deck = EXAMPLE.replace("DC 1.5 AC", &format!("DC {bias} AC"));
            let run = solve_with_backend(&deck, backend).unwrap();
            let [
                AnalysisResult::Op { data: dc },
                AnalysisResult::Ac { frequency_hz, data },
            ] = run.analyses.as_slice()
            else {
                panic!("expected DC operating point followed by AC sweep")
            };
            close(dc.voltages_v["port"][0], R_DC * bias);
            close(dc.currents_a["Lcore"][0], bias);
            close(dc.currents_a["Lskin"][0], bias);
            close(dc.currents_a["Rskin"][0], 0.);
            assert_eq!(frequency_hz.len(), 81);
            let mut last_r = R_DC;
            for (k, &f) in frequency_hz.iter().enumerate() {
                let omega = TAU * f;
                let x = omega * L_SKIN / R_SKIN;
                let expected_r = R_DC + R_SKIN * x * x / (1. + x * x);
                let expected_x = omega * l_inc + R_SKIN * x / (1. + x * x);
                let [re, im] = data.voltages_v["port"][k];
                close(re, expected_r);
                close(im, expected_x);
                close(re.hypot(im), expected_r.hypot(expected_x));
                close(im.atan2(re), expected_x.atan2(expected_r));
                assert!(re > last_r && re < R_DC + R_SKIN);
                last_r = re;
                // At 1 A rms all real power must end up in the two resistors.
                let [a, b] = data.currents_a["Rskin"][k];
                close(re, R_DC + R_SKIN * (a * a + b * b));
                let [copper_re, copper_im] = data.voltages_v["copper"][k];
                close(re - copper_re, 0.);
                close(im - copper_im, omega * l_inc);
            }
        }
    }
}

#[test]
fn winding_loss_corner_has_half_the_added_series_resistance() {
    let corner = R_SKIN / (TAU * L_SKIN);
    let deck = EXAMPLE.replace(
        ".ac dec 20 1k 10meg",
        &format!(".ac lin 1 {corner} {corner}"),
    );
    for backend in [Backend::Dense, Backend::Sparse] {
        let run = solve_with_backend(&deck, backend).unwrap();
        let AnalysisResult::Ac { data, .. } = &run.analyses[1] else {
            panic!()
        };
        let [r, x] = data.voltages_v["port"][0];
        close(r, 0.14);
        close(x, 10.1);
        let [r, i] = data.currents_a["Rskin"][0];
        close(r, 0.5);
        close(i, 0.5);
    }
}
