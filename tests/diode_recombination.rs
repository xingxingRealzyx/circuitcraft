//! Synthetic generation/recombination junctions. No vendor deck is required.
use circuitcraft::{AnalysisResult as A, Backend, solve_with_backend};

fn bias(temperature: f64, v: f64, params: &str, backend: Backend) -> (f64, [f64; 2]) {
    let deck = format!(
        "Recombination probe
V1 d 0 DC {v} AC 1
D1 d 0 m
.model m D(IS=100p VJ=.75 {params})
.temp {temperature}
.op
.ac lin 1 1k 1k
.end"
    );
    let report = solve_with_backend(&deck, backend).unwrap();
    let [A::Op { data: op }, A::Ac { data: ac, .. }] = report.analyses.as_slice() else {
        panic!()
    };
    (op.currents_a["D1"][0], ac.currents_a["D1"][0])
}

fn close(x: f64, reference: f64, tolerance: f64) {
    assert!(
        (x - reference).abs() <= tolerance * reference.abs() + 1e-19,
        "got {x:e}, expected {reference:e}"
    );
}

#[test]
fn transport_current_and_derivative_match_external_dc_and_centered_differences() {
    // ngspice 47, gmin=1e-18. The last column is dI/dV via +/-1 uV DC
    // perturbations. The oracle AC Jacobian is approximate when M is nonzero.
    for (temp, v, n, nr, dc, slope) in [
        (-20., 0.12, 1., 2., 8.250490658287e-9, 2.002841819601e-7),
        (27., -0.40, 1., 2., -3.167625437686e-8, 2.725791728934e-13),
        (27., -0.03, 1., 2., -1.77881135843e-8, 4.406560909583e-7),
        (27., 0., 1., 2., 0., 7.774216606877e-7),
        (27., 0.12, 1., 2., 3.673220457311e-7, 7.965609231612e-6),
        (85., 0.12, 1., 2., 1.823638574896e-5, 4.619477732297e-4),
        (85., 0.25, 1.3, 1.7, 3.669167116455e-4, 7.00627673792e-3),
    ] {
        for backend in [Backend::Dense, Backend::Sparse] {
            let params = format!("N={n} ISR=40n NR={nr} M=.1593 IKF=0");
            let (i, [g, imag]) = bias(temp, v, &params, backend);
            close(i, dc, 1e-5);
            close(g, slope, 1e-5);
            assert_eq!(imag, 0.);
        }
    }
}

#[test]
fn flat_generation_factor_matches_reference_ac_and_default_nr_is_two() {
    let run = |extra| bias(27., 0.25, &format!("M=0 ISR=40n {extra}"), Backend::Auto);
    let (i, [g, _]) = run("");
    close(i, 6.55897355452e-6, 1e-5);
    close(g, 1.580453506437e-4, 1e-5);
    assert_eq!(run(""), run("NR=2 IKF=0"));
}

#[test]
fn disabled_recombination_preserves_the_original_current_and_capacitance() {
    for temp in [-20., 27., 85.] {
        for v in [-0.3, 0.0, 0.24] {
            let run = |extra| bias(temp, v, &format!("TT=1n CJO=1p {extra}"), Backend::Auto);
            assert_eq!(run(""), run("ISR=0 NR=1.4 IKF=0"));
        }
    }
}

#[test]
fn ac_jacobian_includes_series_resistance_and_diffusion_charge() {
    let params = "ISR=3n NR=2.2 M=.38";
    for v in [-0.2, -0.02, 0.1, 0.22] {
        let run = |at, extra| bias(60., at, &format!("{params} {extra}"), Backend::Sparse);
        let h = 1e-6;
        let dc_slope = (run(v + h, "RS=15").0 - run(v - h, "RS=15").0) / (2. * h);
        let g = run(v, "RS=15").1[0];
        close(g, dc_slope, 1e-5);
        let [re, im] = run(v, "TT=2n").1;
        close(im, std::f64::consts::TAU * 1000. * 2e-9 * re, 1e-10);
    }
}

#[test]
fn unsupported_high_injection_and_invalid_parameters_are_not_silently_dropped() {
    for params in [
        "IKF=2",
        "IKF=-1",
        "ISR=-1p",
        "NR=0",
        "NR=-1",
        "ISR=1p isr=2p",
        "ISR=1p NR=1e-9",
        "ISR=1p VJ=1m",
        "ISR=1p NR=1e309",
    ] {
        let deck =
            format!("Invalid diode\nV1 x 0 0\nD1 x 0 m\n.model m D({params})\n.temp 85\n.op\n.end");
        assert!(
            solve_with_backend(&deck, Backend::Auto).is_err(),
            "{params}"
        );
    }
}
