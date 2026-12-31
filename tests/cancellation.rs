use circuitcraft::{
    AnalysisResult, Backend, solve_with_backend,
    verify::{Status, verify},
};

// With two equal and opposite large sources, only the 1 nA (or 1 nS)
// contribution drives the 1 GΩ load. At 1e9 its magnitude is below one ULP.
fn exercise(name: &str, drive: &str, sources: [&str; 3]) {
    for [a, b, c] in [
        [0, 1, 2],
        [0, 2, 1],
        [1, 0, 2],
        [1, 2, 0],
        [2, 0, 1],
        [2, 1, 0],
    ] {
        let deck = format!(
            "{name}\n{drive}\n{}\n{}\n{}\nR1 a 0 1g\n.op\n.ac lin 2 10 100\n.tran 1m 2m\n.end",
            sources[a], sources[b], sources[c]
        );
        for backend in [Backend::Dense, Backend::Sparse] {
            let report = solve_with_backend(&deck, backend).unwrap();
            let near = |value: f64, expected: f64| {
                assert!(
                    (value - expected).abs() < 1e-12,
                    "{backend:?}: {value} != {expected}\n{deck}"
                );
            };
            assert_eq!(report.analyses.len(), 3);
            for analysis in &report.analyses {
                match analysis {
                    AnalysisResult::Op { data } => near(data.voltages_v["a"][0], 1.),
                    AnalysisResult::Ac { data, .. } => {
                        for &[re, im] in &data.voltages_v["a"] {
                            near(re, std::f64::consts::SQRT_2);
                            near(im, std::f64::consts::SQRT_2);
                        }
                    }
                    AnalysisResult::Tran { data, time_s } => {
                        for (&t, &v) in time_s.iter().zip(&data.voltages_v["a"]) {
                            near(v, 1. + 1000. * t);
                        }
                    }
                    _ => unreachable!(),
                }
            }
            let verification = verify(&deck, backend).unwrap();
            assert_eq!(verification.status, Status::Pass, "{verification:?}");
        }
    }
}

#[test]
fn rhs_cancellation_is_independent_of_current_source_order() {
    exercise(
        "mix",
        "",
        [
            "I1 0 a 1e9 AC 1e9 45",
            "I2 0 a DC 1n AC 2n 45 PWL(0 1n 2m 3n)",
            "I3 a 0 1e9 AC 1e9 45",
        ],
    );
}

#[test]
fn cancellation_within_a_correction_does_not_certify_the_wrong_voltage() {
    let deck = "multi
I0 0 a 1e30
I1 0 a 1e9
I2 0 a 1n
I3 a 0 1e9
I4 a 0 1e30
R1 a 0 1g
.op
.tran 1m 2m
.end";
    for backend in [Backend::Dense, Backend::Sparse] {
        let report = solve_with_backend(deck, backend).unwrap();
        for analysis in report.analyses {
            let data = match analysis {
                AnalysisResult::Op { data } | AnalysisResult::Tran { data, .. } => data,
                _ => unreachable!(),
            };
            assert!(data.voltages_v["a"].iter().all(|&v| (v - 1.).abs() < 1e-12));
        }
        assert_eq!(verify(deck, backend).unwrap().status, Status::Partial);
    }
}

#[test]
fn gmtest_cancellation_is_independent_of_controlled_source_order() {
    exercise(
        "gmtest",
        "V1 in 0 DC 1 AC 2 45 PWL(0 1 2m 3)",
        ["G1 a 0 in 0 1e9", "G3 0 a in 0 1n", "G2 0 a in 0 1e9"],
    );
}
