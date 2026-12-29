use circuitcraft::{
    Backend,
    stability::{Direction, solve, solve_with_backend},
};
use serde_json::{Value, json};
use sha2::{Digest, Sha256};

const THREE: &str = include_str!("../examples/stability/three-pole.json");
const LOW: &str = include_str!("../examples/stability/low-margin.json");

fn request(body: &str, sweep: &str) -> String {
    json!({"netlist":format!("response\nVin in 0 AC 1\n{body}\n{sweep}\n.end"),
        "injection":"in","returned":"out","polarity":"as_measured"})
    .to_string()
}

#[test]
fn equal_poles_agree_with_analytical_margins_in_both_backends() {
    // L=K/(1+j f/fp)^3. At unity f/fp=sqrt(K^(2/3)-1), at -180° f/fp=sqrt(3).
    for backend in [Backend::Dense, Backend::Sparse] {
        for (source, k) in [(THREE, 4_f64), (LOW, 16_f64)] {
            let r = solve_with_backend(source, backend).unwrap();
            assert_eq!(r.format, "circuitcraft.stability/1");
            assert_eq!(r.input_sha256, format!("{:x}", Sha256::digest(source)));
            assert_eq!(
                r.netlist_sha256,
                format!(
                    "{:x}",
                    Sha256::digest(
                        serde_json::from_str::<Value>(source).unwrap()["netlist"]
                            .as_str()
                            .unwrap()
                    )
                )
            );
            assert_eq!(r.unity_gain_crossings.len(), 1);
            assert_eq!(r.phase_crossings.len(), 1);
            let g = &r.unity_gain_crossings[0];
            let p = &r.phase_crossings[0];
            let cut = (k.powf(2. / 3.) - 1.).sqrt();
            assert_eq!(g.direction, Direction::Falling);
            assert_eq!(p.direction, Direction::Falling);
            assert!((g.point.frequency_hz / (1000. * cut) - 1.).abs() < 0.0001);
            assert!((p.point.frequency_hz / (1000. * 3f64.sqrt()) - 1.).abs() < 0.0001);
            assert!(
                (g.phase_margin_deg.unwrap() - (180. - 3. * cut.atan().to_degrees())).abs() < 0.01
            );
            assert!((p.gain_margin_db.unwrap() - 20. * (8. / k).log10()).abs() < 0.005);
            assert_eq!(r.minimum_phase_margin_deg, g.phase_margin_deg);
            assert_eq!(r.minimum_gain_margin_db, p.gain_margin_db);
            assert!(r.points.last().unwrap().phase_deg < -269.);
            if k < 8. {
                assert_eq!(r.status, "margins_available");
                assert!(r.warnings.is_empty());
            } else {
                assert_eq!(r.status, "review");
                assert!(r.warnings.iter().any(|s| s.contains("nonpositive")));
            }
        }
    }
}

#[test]
fn missing_crossing_does_not_imply_an_infinite_margin() {
    let r = solve(&request(
        "E1 src 0 in 0 10\nR1 src out 1k\nC1 out 0 1n",
        ".ac dec 50 10 10meg",
    ))
    .unwrap();
    assert!(r.minimum_phase_margin_deg.unwrap() > 90.);
    assert!(r.minimum_gain_margin_db.is_none());
    assert!(r.phase_crossings.is_empty());
    assert_eq!(r.status, "incomplete");
    assert!(r.warnings.iter().any(|s| s.contains("Gain margin")));
}

#[test]
fn narrow_bandpass_finds_both_directions() {
    let r = solve(&request(
        "E1 s 0 in 0 10\nL1 s x 1m\nC1 x out 1u\nR1 out 0 10",
        ".ac dec 100 10 1meg",
    ))
    .unwrap();
    assert_eq!(r.unity_gain_crossings.len(), 2);
    let up = &r.unity_gain_crossings[0];
    let down = &r.unity_gain_crossings[1];
    assert_eq!(up.direction, Direction::Rising);
    assert_eq!(down.direction, Direction::Falling);
    let resonance = 1. / (2. * std::f64::consts::PI * (1e-3f64 * 1e-6).sqrt());
    assert!(up.point.frequency_hz < resonance && down.point.frequency_hz > resonance);
    assert!(r.warnings.iter().any(|s| s.contains("Multiple")));
}

#[test]
fn exact_sample_is_counted_once_and_edge_or_plateau_is_inconclusive() {
    let body = "E1 s 0 in 0 {sqrt(2)}\nR1 s out 1k\nC1 out 0 {1/(2*pi*1k*1k)}";
    let r = solve(&request(body, ".ac dec 30 10 100k")).unwrap();
    assert_eq!(r.unity_gain_crossings.len(), 1);
    let cross = &r.unity_gain_crossings[0];
    assert!((cross.point.frequency_hz - 1000.).abs() < 1e-9);
    assert!((cross.phase_margin_deg.unwrap() - 135.).abs() < 1e-8);
    let edge = solve(&request(body, ".ac dec 30 1k 100k")).unwrap();
    assert_eq!(edge.unity_gain_crossings[0].direction, Direction::Endpoint);
    assert_eq!(edge.minimum_phase_margin_deg, None);
    let flat = solve(&request("E1 out 0 in 0 -1", ".ac lin 3 100 300")).unwrap();
    assert_eq!(flat.unity_gain_crossings.len(), 1);
    assert_eq!(flat.phase_crossings.len(), 1);
    assert_eq!(flat.phase_crossings[0].direction, Direction::Plateau);
    assert_eq!(flat.phase_crossings[0].end_hz, Some(300.));
    assert_eq!(flat.minimum_phase_margin_deg, None);
    assert_eq!(flat.minimum_gain_margin_db, None);
}

#[test]
fn threshold_tangency_is_not_a_crossing() {
    let r = solve(&request(
        "L1 in mid 1m\nC1 mid out {1/(1m*(2*pi*1000)^2)}\nR1 out 0 10",
        ".ac lin 3 500 1500",
    ))
    .unwrap();
    assert_eq!(r.unity_gain_crossings[0].direction, Direction::Touch);
    assert_eq!(r.minimum_phase_margin_deg, None);
}

#[test]
fn explicit_low_frequency_sign_and_coarse_sweeps_prompt_review() {
    let source = THREE
        .replace("negated", "as_measured")
        .replace("dec 100", "dec 1");
    let r = solve(&source).unwrap();
    assert!(r.warnings.iter().any(|s| s.contains("polarity")));
    assert!(r.warnings.iter().any(|s| s.contains("density")));
    assert!(r.warnings.iter().any(|s| s.contains("unwrapping")));
}

#[test]
fn invalid_probes_analysis_drive_count_and_requests_fail_early() {
    let base = request("E1 out 0 in 0 1", ".ac lin 10 10 20");
    for (source, msg) in [
        (base.replace("AC 1", "DC 1"), "AC drive"),
        (base.replace("AC 1", "AC 1\\nI1 in 0 AC 1"), "AC drive"),
        (base.replace("10 10 20", "1 10 20"), "three"),
        (base.replace(".ac lin 10 10 20", ".op"), "one .ac"),
        (
            base.replace(".ac lin 10 10 20", ".op\\n.ac lin 10 10 20"),
            "one .ac",
        ),
        (base.replace("\"out\"", "\"IN\""), "distinct"),
        (base.replace("\"out\"", "\"none\""), "unknown"),
        (base.replace("\"out\"", "\"0\""), "ground"),
        (base.replace("as_measured", "unknown"), "unknown variant"),
        (base.replace("0 in 0 1", "0 in 0 0"), "zero"),
        (
            base.replace("\"injection\"", "\"mystery\""),
            "unknown field",
        ),
    ] {
        let err = solve(&source).unwrap_err();
        assert!(err.contains(msg), "{source}: {err}");
    }
}

#[test]
fn cli_outputs_a_report_from_the_documented_request() {
    let out = std::process::Command::new(env!("CARGO_BIN_EXE_circuitcraft"))
        .args([
            "stability",
            "--matrix",
            "sparse",
            "examples/stability/three-pole.json",
        ])
        .output()
        .unwrap();
    assert!(
        out.status.success(),
        "{}",
        String::from_utf8_lossy(&out.stderr)
    );
    let json: Value = serde_json::from_slice(&out.stdout).unwrap();
    assert_eq!(json["format"], "circuitcraft.stability/1");
    assert_eq!(json["matrix"]["backend"], "sparse");
    assert_eq!(json["status"], "margins_available");
}

#[test]
fn every_odd_phase_threshold_is_preserved_for_eight_poles() {
    let mut body = String::from("E0 first 0 in 0 10\n");
    let mut source = String::from("first");
    for i in 1..=8 {
        body.push_str(&format!(
            "R{i} {source} pole{i} 1k\nC{i} pole{i} 0 {{1/(2*pi*1k*1k)}}\n"
        ));
        source = if i == 8 {
            "out".into()
        } else {
            format!("b{i}")
        };
        body.push_str(&format!("E{i} {source} 0 pole{i} 0 1\n"));
    }
    let r = solve(&request(&body, ".ac dec 100 1 1meg")).unwrap();
    assert_eq!(r.phase_crossings.len(), 2);
    for (phase, cross) in [180_f64, 540.].into_iter().zip(&r.phase_crossings) {
        let angle = (phase / 8.).to_radians();
        assert!((cross.point.phase_deg + phase).abs() < 1e-8);
        assert!((cross.point.frequency_hz / (1000. * angle.tan()) - 1.).abs() < 1e-4);
        let expected = -20. * (10. * angle.cos().powi(8)).log10();
        assert!((cross.gain_margin_db.unwrap() - expected).abs() < 0.01);
    }
    assert_eq!(
        r.minimum_gain_margin_db,
        r.phase_crossings[0].gain_margin_db
    );
    assert_eq!(r.status, "review");
}
