//! Audit exported samples against the expanded circuit, without re-stamping
//! the solver matrix or using any of its private current/voltage unknowns.
use super::Check;
use crate::{
    AnalysisResult, Traces,
    circuit::{Circuit, Kind, Source},
};
use num_complex::Complex64 as C;
use std::f64::consts::TAU;

pub(super) fn audit(c: &Circuit, analysis: &AnalysisResult) -> Vec<Check> {
    let real = C::from;
    match analysis {
        AnalysisResult::Op { data } => samples(c, data, [Point::Bias], real),
        AnalysisResult::Dc {
            source,
            values,
            data,
            ..
        } => samples(
            c,
            data,
            values.iter().map(|&v| Point::Sweep(source, v)),
            real,
        ),
        AnalysisResult::Ac { frequency_hz, data } => samples(
            c,
            data,
            frequency_hz.iter().copied().map(Point::Ac),
            |[re, im]| C::new(re, im),
        ),
        AnalysisResult::Tran { time_s, data } => {
            // The solver exports the bias point before the first time step.
            let points = time_s
                .iter()
                .map(|&t| if t == 0. { Point::Bias } else { Point::Time(t) });
            samples(c, data, points, real)
        }
        AnalysisResult::Noise(_) => vec![],
    }
}

#[derive(Clone, Copy)]
enum Point<'a> {
    Bias,
    Sweep(&'a str, f64),
    Ac(f64),
    Time(f64),
}

impl Point<'_> {
    fn source(self, name: &str, s: &Source) -> C {
        match self {
            Self::Ac(_) => s.ac,
            Self::Sweep(key, v) if key == name => v.into(),
            Self::Time(t) => {
                if let Some(pulse) = s.pulse {
                    return pulse.value(t).into();
                }
                if let Some(sine) = s.sine {
                    return sine.value(t).into();
                }
                // Interpolate the excitation directly at the reported time.
                let (left, right) = s.pwl.split_at(s.pwl.partition_point(|&(at, _)| at <= t));
                match (left.last(), right.first()) {
                    (Some(&(a, u)), Some(&(b, v))) => {
                        let f = (t - a) / (b - a);
                        ((1. - f) * u + f * v).into()
                    }
                    (Some(&(_, v)), _) | (_, Some(&(_, v))) => v.into(),
                    _ => s.dc.into(),
                }
            }
            _ => s.dc.into(),
        }
    }
}

#[derive(Default, Clone, Copy)]
struct Balance {
    sum: C,
    lost: C,
    unresolved: f64,
    scale: f64,
    missing: Option<&'static str>,
}

impl Balance {
    fn add(&mut self, i: C) {
        // TwoSum, component-wise. Repeating the forward solver's plain
        // addition order here could erase the very imbalance being tested.
        let two_sum = |sum: &mut C, i: C| {
            let total = *sum + i;
            let part = total - *sum;
            let error = (*sum - (total - part)) + (i - part);
            *sum = total;
            error
        };
        let error = two_sum(&mut self.sum, i);
        if error != C::ZERO {
            self.unresolved += two_sum(&mut self.lost, error).norm();
        }
        self.scale += i.norm();
    }

    fn audit(&self, kcl: &mut Check, name: &str, sample: usize) {
        if let Some(reason) = self.missing {
            kcl.skip(1, reason);
            return;
        }
        let residual = (self.sum + self.lost).norm();
        // A nontrivial residual below the resolution of the exported
        // branch currents cannot be certified by the relative tolerance.
        // Non-finite values must still be observed as violations.
        if self.scale.is_finite()
            && (residual > kcl.absolute_tolerance || self.unresolved > kcl.absolute_tolerance)
            && residual <= f64::EPSILON * self.scale
        {
            kcl.skip(1, "KCL residual below branch current resolution");
        } else {
            kcl.observe(name, sample, residual, self.scale);
        }
    }
}

// One element may expose only one of several terminal currents. Use the
// measured terminal, and mark only the nodes touched by the missing pair.
// Shorted terminal pairs make no contribution to that node's equation.
fn missing_pair(rows: &mut [Balance], a: usize, b: usize, why: &'static str) {
    if a != b {
        rows[a].missing.get_or_insert(why);
        rows[b].missing.get_or_insert(why);
    }
}

fn samples<'a, T: Copy>(
    c: &Circuit,
    data: &Traces<T>,
    points: impl IntoIterator<Item = Point<'a>>,
    complex: fn(T) -> C,
) -> Vec<Check> {
    let mut kcl = Check::new("kcl", "A", 1e-11, 1e-7);
    let mut current = Check::new("constitutive_current", "A", 1e-12, 1e-8);
    let mut voltage = Check::new("constitutive_voltage", "V", 1e-10, 1e-8);
    let volts: Vec<_> = c
        .nodes
        .iter()
        .map(|name| data.voltages_v.get(name))
        .collect();
    let amps: Vec<_> = c
        .elements
        .iter()
        .map(|e| data.currents_a.get(&e.name))
        .collect();
    let mut rows = vec![Balance::default(); c.nodes.len()];
    for (sample, point) in points.into_iter().enumerate() {
        rows.fill(Balance::default());
        let v = |i: usize| {
            if i == 0 {
                Some(C::ZERO)
            } else {
                volts[i].map(|trace| complex(trace[sample]))
            }
        };
        let drop = |p, n| Some(v(p)? - v(n)?);
        let amp = |k: usize| amps[k].map(|trace| complex(trace[sample]));
        for (k, e) in c.elements.iter().enumerate() {
            let (p, n) = (e.p, e.n);
            if let Kind::Initial(value) = e.kind {
                // The hidden .ic voltage clamp is removed after the bias solve.
                if matches!(point, Point::Bias) {
                    missing_pair(&mut rows, p, n, "initial clamp current is private");
                    compare(&mut voltage, &e.name, sample, drop(p, n), value.into());
                }
                continue;
            }
            let i = amp(k);
            if let Some(i) = i {
                if p != n {
                    rows[p].add(i);
                    rows[n].add(-i);
                }
            } else {
                missing_pair(&mut rows, p, n, "private branch current");
            }
            match e.kind {
                Kind::Q { base, .. } => {
                    missing_pair(&mut rows, base, n, "base current unavailable")
                }
                Kind::M {
                    gate,
                    cgs,
                    cgd,
                    model,
                    ..
                } if matches!(point, Point::Ac(_) | Point::Time(_))
                    && (cgs > 0. || (cgd > 0. && gate != p) || model.cox_wl > 0.) =>
                {
                    missing_pair(&mut rows, gate, n, "gate displacement current unavailable")
                }
                Kind::T { p2, n2, .. } => {
                    missing_pair(&mut rows, p2, n2, "second port current unavailable")
                }
                _ => (),
            }

            // Exactly one constitutive comparison per branch when possible.
            // Voltage-defined and current-defined laws use different units.
            let dv = drop(p, n);
            let check_i =
                |check: &mut Check, expected: C| compare(check, &e.name, sample, i, expected);
            let check_v =
                |check: &mut Check, expected: C| compare(check, &e.name, sample, dv, expected);
            match &e.kind {
                Kind::R(r) => {
                    if let Some(v) = dv {
                        check_i(&mut current, v / *r)
                    } else {
                        current.skip(1, "private resistor terminal")
                    }
                }
                Kind::I(s) => check_i(&mut current, point.source(&e.name, s)),
                Kind::V(s) => check_v(&mut voltage, point.source(&e.name, s)),
                Kind::C(cap) => match point {
                    Point::Ac(f) => {
                        if let Some(v) = dv {
                            check_i(&mut current, C::new(0., TAU * f * cap) * v)
                        } else {
                            current.skip(1, "private capacitor terminal")
                        }
                    }
                    // Dynamic C/L laws are interval checks, implemented in
                    // storage.rs on the refined trajectory. Do not count
                    // pointwise finite differences as additional evidence.
                    Point::Time(_) => {}
                    _ => check_i(&mut current, C::ZERO),
                },
                Kind::L(l) => match point {
                    Point::Ac(f) => {
                        if let Some(i) = i {
                            check_v(&mut voltage, C::new(0., TAU * f * l) * i)
                        } else {
                            voltage.skip(1, "private inductor current")
                        }
                    }
                    Point::Time(_) => {}
                    _ => check_v(&mut voltage, C::ZERO),
                },
                Kind::Saturable(_) => match point {
                    Point::Ac(_) | Point::Time(_) => {
                        voltage.skip(1, "operating flux or history unavailable")
                    }
                    _ => check_v(&mut voltage, C::ZERO),
                },
                Kind::G { plus, minus, gain } | Kind::E { plus, minus, gain } => {
                    let expected = drop(*plus, *minus).map(|value| value * *gain);
                    match (expected, matches!(e.kind, Kind::E { .. })) {
                        (Some(value), true) => check_v(&mut voltage, value),
                        (Some(value), false) => check_i(&mut current, value),
                        (None, true) => voltage.skip(1, "private control voltage"),
                        (None, false) => current.skip(1, "private control voltage"),
                    }
                }
                Kind::CurrentControlled {
                    voltage: is_v,
                    index,
                    gain,
                    ..
                } => match (amp(*index), *is_v) {
                    (Some(control), true) => check_v(&mut voltage, control * *gain),
                    (Some(control), false) => check_i(&mut current, control * *gain),
                    (None, true) => voltage.skip(1, "private control current"),
                    (None, false) => current.skip(1, "private control current"),
                },
                Kind::A { .. } => voltage.skip(1, "internal amplifier state unavailable"),
                Kind::T { .. } => voltage.skip(1, "second port current unavailable"),
                Kind::Behavior {
                    voltage: is_v,
                    expr,
                } => {
                    let value = if matches!(point, Point::Ac(_)) {
                        None // A small signal alone does not determine the bias.
                    } else {
                        expr.observed(|node| v(node).map(|z| z.re), |k| amp(k).map(|z| z.re))
                    };
                    match (is_v, value) {
                        (true, Some(value)) => check_v(&mut voltage, value.into()),
                        (false, Some(value)) => check_i(&mut current, value.into()),
                        (true, None) => {
                            voltage.skip(1, "behavioral voltage model not independently checked")
                        }
                        (false, None) => {
                            current.skip(1, "behavioral current model not independently checked")
                        }
                    }
                }
                Kind::S { plus, minus, model } if !matches!(point, Point::Ac(_)) => {
                    if let (Some(control), Some(port)) = (drop(*plus, *minus), dv) {
                        // Independently interpolate log resistance, without the
                        // device's conductance derivative or linearized current.
                        let resistance = if model.on == model.off {
                            if control.re > model.on {
                                model.ron
                            } else {
                                model.roff
                            }
                        } else {
                            let x =
                                ((control.re - model.off) / (model.on - model.off)).clamp(0., 1.);
                            let t = x * x * (3. - 2. * x);
                            ((1. - t) * model.roff.ln() + t * model.ron.ln()).exp()
                        };
                        check_i(&mut current, port / resistance)
                    } else {
                        current.skip(1, "nonlinear device model not independently checked")
                    }
                }
                Kind::Q { .. } | Kind::M { .. } | Kind::D(_) | Kind::S { .. } => {
                    current.skip(1, "nonlinear device model not independently checked")
                }
                Kind::Initial(_) => unreachable!(),
            }
        }
        // Ground is the reference. Counting its dependent row would duplicate evidence.
        for (name, row) in c.nodes.iter().zip(&rows).skip(1) {
            row.audit(&mut kcl, name, sample);
        }
    }
    vec![kcl, current, voltage]
}

fn compare(check: &mut Check, name: &str, sample: usize, actual: Option<C>, expected: C) {
    if let Some(value) = actual {
        check.observe(
            name,
            sample,
            (value - expected).norm(),
            value.norm().max(expected.norm()),
        );
    } else {
        check.skip(1, "terminal sample unavailable");
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::verify::Status;

    fn fixture(deck: &str) -> (Circuit, Vec<AnalysisResult>) {
        (
            crate::parse_deck(deck).unwrap(),
            crate::solve(deck).unwrap().analyses,
        )
    }

    #[test]
    fn observed_switch_law_checks_both_polarities_and_excludes_unbiased_ac() {
        let (c, mut analyses) = fixture(
            "switches
V1 a 0 1
Vc ctrl 0 .5 AC 1
S1 a 0 ctrl 0 hi
S2 a 0 ctrl 0 lo
.model hi VSWITCH(VON=1 VOFF=0 RON=1 ROFF=100)
.model lo VSWITCH(VON=0 VOFF=1 RON=1 ROFF=100)
.dc Vc -1 2 .25
.ac lin 1 1k 1k
.end",
        );
        let checks = audit(&c, &analyses[0]);
        assert_eq!(checks[1].status, Status::Pass);
        assert_eq!(checks[1].checked, 26);
        assert_eq!(audit(&c, &analyses[1])[1].skipped, 2);
        let AnalysisResult::Dc { data, .. } = &mut analyses[0] else {
            panic!()
        };
        // Keep KCL satisfied by shuffling current between branches.
        data.currents_a.get_mut("S1").unwrap()[6] += 1e-4;
        data.currents_a.get_mut("S2").unwrap()[6] -= 1e-4;
        let checks = audit(&c, &analyses[0]);
        assert_eq!(checks[0].status, Status::Pass);
        assert_eq!(checks[1].violations, 2);
    }

    #[test]
    fn observed_expressions_use_reported_probes_and_lazy_arms() {
        let (c, mut analyses) = fixture(
            "observable E/G
V1 a 0 2
R1 a b 1k
Vsense b 0 0
E1 y 0 VALUE={IF(V(a)>=0,LIMIT(1k*I(Vsense),3,0),1/0)}
G1 0 z TABLE {ABS(V(y))} (0,0) (4,2m)
R2 z 0 1k
.op
.end",
        );
        assert!(
            audit(&c, &analyses[0])
                .iter()
                .all(|a| a.status == Status::Pass)
        );
        let AnalysisResult::Op { data } = &mut analyses[0] else {
            panic!()
        };
        data.voltages_v.get_mut("y").unwrap()[0] += 1.;
        let checks = audit(&c, &analyses[0]);
        assert_eq!(checks[1].violations, 1);
        assert_eq!(checks[2].violations, 1);
        assert_eq!(checks[2].worst.as_ref().unwrap().probe, "E1");
    }

    #[test]
    fn kcl_cannot_certify_a_missing_small_branch_between_cancelling_currents() {
        let (c, mut analyses) = fixture(
            "cancellation
I1 0 a 1e9 AC 1e9 45
I2 0 a 1n AC 1n 45
I3 a 0 1e9 AC 1e9 45
R1 a 0 1g
V1 b 0 1
.op
.ac lin 1 1 1
.tran 1m 2m
.end",
        );
        for result in &mut analyses {
            assert_eq!(audit(&c, result)[0].status, Status::Pass);
            // Reproduce an erroneous 0 V solution. Ohm's law and every
            // source are still exact, and naive KCL would also report 0.
            match result {
                AnalysisResult::Op { data } | AnalysisResult::Tran { data, .. } => {
                    data.currents_a.get_mut("R1").unwrap()[0] = 0.;
                    data.voltages_v.get_mut("a").unwrap()[0] = 0.;
                }
                AnalysisResult::Ac { data, .. } => {
                    data.currents_a.get_mut("R1").unwrap()[0] = [0.; 2];
                    data.voltages_v.get_mut("a").unwrap()[0] = [0.; 2];
                }
                _ => unreachable!(),
            }
            let checks = audit(&c, result);
            assert_eq!(checks[0].status, Status::Partial);
            assert_eq!(checks[0].skipped, 1);
            assert!(checks[1..].iter().all(|c| c.status == Status::Pass));
        }
    }

    #[test]
    fn kcl_and_ohms_law_detect_different_errors() {
        let (c, mut analyses) = fixture("divider\nVx a 0 1\nR1 a b 1k\nR2 b 0 1k\n.op\n.end");
        let r = &mut analyses[0];
        let checks = audit(&c, r);
        assert!(checks.iter().all(|c| c.status == Status::Pass));
        assert_eq!(checks[0].checked, 2);
        let AnalysisResult::Op { data } = r else {
            panic!()
        };
        data.currents_a.get_mut("Vx").unwrap()[0] += 1e-4;
        let checks = audit(&c, r);
        assert_eq!(checks[0].violations, 1);
        assert_eq!(checks[0].worst.as_ref().unwrap().probe, "a");
        assert_eq!(checks[1].violations, 0);
        let AnalysisResult::Op { data } = r else {
            panic!()
        };
        for r in ["R1", "R2"] {
            data.currents_a.get_mut(r).unwrap()[0] -= 1e-4;
        }
        // Errors cancel around the loop but both resistors violate V=IR.
        let checks = audit(&c, r);
        assert_eq!(checks[0].status, Status::Pass);
        assert_eq!(checks[1].violations, 2);
    }

    #[test]
    fn complex_currents_keep_phase_and_polarity() {
        let (c, mut analyses) =
            fixture("ac\nV1 a 0 AC 2 90\nR1 a b 10\nC1 b 0 1u\nL1 b 0 1m\n.ac lin 3 100 1k\n.end");
        let r = &mut analyses[0];
        assert!(audit(&c, r).iter().all(|c| c.status == Status::Pass));
        let AnalysisResult::Ac { data, .. } = r else {
            panic!()
        };
        data.currents_a.get_mut("C1").unwrap()[2][1] += 1e-3;
        data.currents_a.get_mut("L1").unwrap()[2][1] -= 1e-3;
        let checks = audit(&c, r);
        assert_eq!(checks[0].status, Status::Pass);
        assert_eq!(checks[1].worst.as_ref().unwrap().probe, "C1");
        assert_eq!(checks[2].worst.as_ref().unwrap().probe, "L1");
        for check in &checks[1..] {
            assert_eq!(check.violations, 1);
            assert_eq!(check.worst.as_ref().unwrap().sample, 2);
        }
    }

    #[test]
    fn sweep_and_controlled_sources_use_the_sampled_excitation() {
        let (c, analyses) = fixture(
            "controls
V1 in 0 1 AC 1 45
R1 in 0 1k
I1 a 0 1m AC 2m
G1 a 0 in 0 1m
R2 a 0 1k
E1 out 0 in a 2
F1 b 0 v1 -2
R3 b 0 10k
H1 x 0 v1 1000
.op
.dc v1 1 -1 -.5
.dc I1 0 2m 1m
.ac lin 1 1k 1k
.end",
        );
        for analysis in &analyses {
            let checks = audit(&c, analysis);
            assert!(
                checks.iter().all(|c| c.status == Status::Pass),
                "{checks:?}"
            );
        }
    }

    #[test]
    fn transient_bias_and_waveform_have_distinct_source_values() {
        let (c, analyses) = fixture(
            "rc
V1 bus 0 DC 0 PWL(0 1 1m 2)
R1 bus out 1k
C1 out 0 1u
.ic V(out)=.5
.tran 50u 2m
.end",
        );
        let checks = audit(&c, &analyses[0]);
        let AnalysisResult::Tran { time_s, .. } = &analyses[0] else {
            panic!()
        };
        assert_eq!(checks[0].skipped, 1);
        assert_eq!(checks[0].checked, 2 * time_s.len() - 1);
        assert_eq!(checks[1].checked, time_s.len() + 1);
        assert_eq!(checks[1].skipped, 0);
        assert_eq!(checks[2].checked, time_s.len() + 1);
        assert!(checks.iter().all(|c| c.violations == 0), "{checks:?}");
    }

    #[test]
    fn private_diode_series_branch_only_omits_incident_rows() {
        let (c, analyses) =
            fixture("diode\nV1 in 0 1\nR1 in a 1k\nD1 a 0 d\n.model d D(RS=5)\n.op\n.end");
        let checks = audit(&c, &analyses[0]);
        assert_eq!((checks[0].checked, checks[0].skipped), (1, 2));
        assert_eq!((checks[1].checked, checks[1].skipped), (1, 2));
        assert_eq!(checks[0].worst.as_ref().unwrap().probe, "in");
        assert!(checks.iter().all(|x| x.violations == 0));
    }

    #[test]
    fn collector_and_first_line_port_are_observable() {
        let (c, analyses) = fixture(
            "ports
VB b 0 .67
VC c 0 1
VE e 0 0
Q1 c b e q
.model q NPN(IS=1e-15 BF=90 BR=3)
V1 in 0 1 AC 1
R1 in a 50
T1 a 0 out 0 Z0=50 TD=250n
Rload out 0 50
.op
.ac lin 1 1meg 1meg
.end",
        );
        for analysis in &analyses {
            let checks = audit(&c, analysis);
            assert_eq!((checks[0].checked, checks[0].skipped), (3, 3));
            assert_eq!(checks[0].status, Status::Partial);
        }
    }

    #[test]
    fn gate_displacement_only_limits_dynamic_gate_and_source_rows() {
        let (c, analyses) = fixture(
            "overlap
VD d 0 1 AC 2
VS s 0 0 AC .5
VG g 0 0 AC 1
M1 d g s s m W=10u L=2u
.model m NMOS(VTO=10 CGSO=2n CGDO=1n)
.op
.ac lin 2 1meg 2meg
.end",
        );
        let op = audit(&c, &analyses[0]);
        let ac = audit(&c, &analyses[1]);
        assert_eq!((op[0].checked, op[0].skipped), (3, 0));
        assert_eq!((ac[0].checked, ac[0].skipped), (2, 4));
        assert_eq!(ac[0].worst.as_ref().unwrap().probe, "d");
        assert_eq!(ac[0].status, Status::Partial);
    }

    #[test]
    fn shorted_gate_drain_overlap_does_not_hide_kcl() {
        let (c, analyses) = fixture(
            "short
VD d 0 1 AC 2
VS s 0 0 AC .5
M1 d d s s m W=10u L=2u
.model m NMOS(VTO=10 CGDO=1n)
.ac lin 2 1meg 2meg
.end",
        );
        let ac = audit(&c, &analyses[0]);
        assert_eq!((ac[0].checked, ac[0].skipped), (4, 0));
        assert_eq!(ac[0].status, Status::Pass);
    }
}
