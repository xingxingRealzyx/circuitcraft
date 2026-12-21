//! Modified nodal analysis. Unknowns are node voltages (including a fixed
//! ground), branch currents and op amp states. Report current entering pin 1.
mod channel;
mod charge;
mod devices;
mod junction;
pub(crate) mod noise;
mod returns;
mod transient;
pub(crate) use transient::StepControl;

use crate::circuit::{Circuit, Diode, Element, Kind, Source};
use crate::matrix::{Backend, Cache, Matrix, MatrixInfo};
use num_complex::Complex64 as C;
use std::f64::consts::TAU;

pub(crate) const TEMP_C: f64 = 27.0;
const VT: f64 = (TEMP_C + 273.15) * 1.380649e-23 / 1.602176634e-19;
const MAX_ITERATIONS: usize = 100;

pub(crate) struct Solver<'a> {
    pub circuit: &'a Circuit,
    pub matrix: MatrixInfo,
    cache: Cache,
    labels: Vec<String>,
    // First public branch unknown per element. Used for devices with a
    // branch equation in stamping, terminal currents and noise injections.
    branches: Vec<usize>,
    nonlinear: Vec<&'a Element>,
    amps: Vec<(&'a Element, usize)>,
    capacitors: Vec<Capacitor>,
    charges: Vec<charge::Charge<'a>>,
}

// Both explicit capacitors and MOS overlaps use one branch unknown per
// distinct capacitance so TR-BDF2 can recover its previous displacement current.
struct Capacitor {
    p: usize,
    n: usize,
    farads: f64,
    branch: usize,
    drain_owner: Option<usize>,
}

impl Capacitor {
    fn voltage(&self, x: &[C]) -> C {
        x[self.p] - x[self.n]
    }

    fn stamp(&self, a: &mut Matrix, mode: Mode<'_>) {
        let k = self.branch;
        let (rate, history) = mode.companion(self.farads, |x| self.voltage(x), |x| x[k]);
        a.add(self.p, k, 1.);
        a.add(self.n, k, -1.);
        a.add(k, self.p, -rate);
        a.add(k, self.n, rate);
        a.add(k, k, 1.);
        a.rhs(k, history);
    }
}

#[derive(Clone, Copy)]
pub(crate) enum Mode<'a> {
    Bias,
    Dc(&'a str, f64),
    Ac(f64, &'a [C]),
    Time(f64, History<'a>),
}

/// TR-BDF2 splits each time interval at gamma * dt. The two implicit
/// stages share the same diagonal coefficient 2 / (gamma * dt).
const GAMMA: f64 = 2.0 - std::f64::consts::SQRT_2;
#[derive(Clone, Copy)]
pub(crate) enum History<'a> {
    Euler {
        step: f64,
        previous: &'a [C],
    },
    Trapezoid {
        step: f64,
        previous: &'a [C],
    },
    Bdf {
        step: f64,
        previous: &'a [C],
        stage: &'a [C],
    },
}

impl Mode<'_> {
    fn source(self, name: &str, s: &Source) -> C {
        match self {
            Self::Ac(..) => s.ac,
            Self::Dc(swept, value) if name == swept => C::from(value),
            Self::Time(t, _) if !s.pwl.is_empty() => {
                let j = s.pwl.partition_point(|&(time, _)| time < t);
                let v = match j {
                    0 => s.pwl[0].1,
                    j if j == s.pwl.len() => s.pwl[j - 1].1,
                    _ => {
                        let (t0, v0) = s.pwl[j - 1];
                        let (t1, v1) = s.pwl[j];
                        let f = (t - t0) / (t1 - t0);
                        v0 * (1.0 - f) + v1 * f
                    }
                };
                C::from(v)
            }
            _ => C::from(s.dc),
        }
    }

    // For a capacitor, I = C dV/dt; for an inductor, V = L dI/dt.
    // Return the coefficient on the new state and the known history term.
    fn companion(self, k: f64, state: impl Fn(&[C]) -> C, conjugate: impl Fn(&[C]) -> C) -> (C, C) {
        match self {
            Self::Ac(f, _) => (C::new(0.0, TAU * f * k), C::ZERO),
            Self::Time(_, History::Euler { step, previous }) => {
                (C::from(k / step), -(k / step) * state(previous))
            }
            Self::Time(_, History::Trapezoid { step, previous }) => {
                let a = 2.0 * k / (GAMMA * step);
                (C::from(a), -a * state(previous) - conjugate(previous))
            }
            Self::Time(
                _,
                History::Bdf {
                    step,
                    previous,
                    stage,
                },
            ) => {
                let a = 2.0 * k / (GAMMA * step);
                let b = (1.0 - GAMMA) / GAMMA;
                let c = 1.0 / (GAMMA * (1.0 - GAMMA));
                (
                    C::from(a),
                    (k / step) * (b * state(previous) - c * state(stage)),
                )
            }
            _ => (C::ZERO, C::ZERO),
        }
    }
}

impl Element {
    fn voltage(&self, x: &[C]) -> C {
        x[self.p] - x[self.n]
    }
}

impl Diode {
    fn current_and_slope(self, voltage: f64) -> Result<(f64, f64), String> {
        let thermal = self.n * VT;
        let normalized = voltage / thermal;
        let current = self.is * normalized.exp_m1();
        let slope = self.is * normalized.exp() / thermal;
        if !current.is_finite() || !slope.is_finite() {
            return Err("diode exponential overflow; check the drive and model".into());
        }
        Ok((current, slope))
    }
}

impl<'a> Solver<'a> {
    pub fn new(circuit: &'a Circuit, backend: Backend) -> Result<Self, String> {
        let mut labels: Vec<_> = circuit.nodes.iter().map(|n| format!("V({n})")).collect();
        let mut nonlinear = Vec::new();
        let mut amps = Vec::new();
        let mut capacitors = Vec::new();
        let mut branches = Vec::with_capacity(circuit.elements.len());
        for e in &circuit.elements {
            branches.push(labels.len());
            match &e.kind {
                Kind::E { .. } | Kind::V(_) | Kind::C(_) | Kind::L(_) => {
                    if let Kind::C(farads) = e.kind {
                        capacitors.push(Capacitor {
                            p: e.p,
                            n: e.n,
                            farads,
                            branch: labels.len(),
                            drain_owner: None,
                        });
                    }
                    labels.push(format!("I({})", e.name))
                }
                Kind::D(_) | Kind::Q { .. } | Kind::M { .. } => nonlinear.push(e),
                Kind::A { .. } => {
                    amps.push((e, labels.len()));
                    labels.push(format!("I({})", e.name));
                    labels.push(format!("pole({})", e.name));
                    labels.push(format!("rate({})", e.name));
                }
                _ => {}
            }
        }
        // Append internal states after the public branches. The physical
        // drain stays pin 1 even when the conducting channel reverses direction.
        let mut charges = vec![];
        for (i, e) in circuit.elements.iter().enumerate() {
            charge::Charge::collect(e, i, &mut labels, &mut charges);
            if let Kind::M { gate, cgs, cgd, .. } = e.kind {
                for (p, farads, label, drain_owner) in
                    [(e.p, cgd, "dg", Some(i)), (e.n, cgs, "sg", None)]
                {
                    if farads > 0. && p != gate {
                        capacitors.push(Capacitor {
                            p,
                            n: gate,
                            farads,
                            branch: labels.len(),
                            drain_owner,
                        });
                        labels.push(format!("I{label}({})", e.name));
                    }
                }
            }
        }
        Ok(Self {
            circuit,
            matrix: MatrixInfo::resolve(labels.len(), backend)?,
            cache: Cache::default(),
            labels,
            branches,
            nonlinear,
            amps,
            capacitors,
            charges,
        })
    }

    pub fn needs_ac_bias(&self) -> bool {
        !self.nonlinear.is_empty() || !self.amps.is_empty()
    }

    pub fn check_returns(&self, ac: bool) -> Result<(), String> {
        returns::validate(self.circuit, ac && !self.needs_ac_bias())
    }

    pub fn initial(&self) -> Vec<C> {
        vec![C::ZERO; self.labels.len()]
    }

    fn linearize(
        &self,
        mode: Mode<'_>,
        guess: &[C],
        first: bool,
        seed_mos: bool,
    ) -> Result<Vec<C>, String> {
        let mut a = Matrix::new(self.matrix);
        self.stamp(&mut a, mode, guess, first, seed_mos)?;
        a.solve(&self.labels, &self.cache)
    }

    fn stamp(
        &self,
        a: &mut Matrix,
        mode: Mode<'_>,
        guess: &[C],
        first: bool,
        seed_mos: bool,
    ) -> Result<(), String> {
        for (e, &branch) in self.circuit.elements.iter().zip(&self.branches) {
            let (p, n) = (e.p, e.n);
            let (g, offset) = match &e.kind {
                Kind::R(r) => (1.0 / r, C::ZERO),
                Kind::I(s) => (0.0, mode.source(&e.name, s)),
                Kind::C(_) => continue, // Stamped with internal branches below.
                Kind::D(_) | Kind::Q { .. } | Kind::M { .. } => {
                    let (main, extra) = e
                        .flows(guess)
                        .map_err(|s| format!("line {} ({}): {s}", e.line, e.name))?;
                    let ac = matches!(mode, Mode::Ac(..));
                    main.stamp(a, guess, ac);
                    if let Some(flow) = extra {
                        flow.stamp(a, guess, ac);
                    }
                    // A floating, initially off MOS pair can prevent the first
                    // Newton step. A temporary D-S conductance only seeds it.
                    if seed_mos && matches!(e.kind, Kind::M { .. }) {
                        (1e-6, C::ZERO)
                    } else {
                        continue;
                    }
                }
                Kind::A {
                    plus,
                    minus,
                    high,
                    low,
                    model,
                } => {
                    let (k, pole, rate) = (branch, branch + 1, branch + 2);
                    // tau*dP/dt + P = AOL * (V+ - V-). Store the conjugate
                    // tau*dP/dt too, just like a capacitor's branch current.
                    let (coef, hist) = mode.companion(model.tau, |x| x[pole], |x| x[rate]);
                    a.add(rate, rate, 1.);
                    a.add(rate, pole, -coef);
                    a.rhs(rate, hist);
                    a.add(pole, pole, 1.);
                    a.add(pole, rate, 1.);
                    a.add(pole, *plus, -model.gain);
                    a.add(pole, *minus, model.gain);
                    // The output is a rail-limited Thevenin source. Try
                    // the linear region first even after a saturated step.
                    let target = if !first && guess[pole].re > guess[*high].re {
                        *high
                    } else if !first && guess[pole].re < guess[*low].re {
                        *low
                    } else {
                        pole
                    };
                    a.add(p, k, 1.);
                    a.add(k, p, 1.);
                    a.add(k, k, -model.rout);
                    a.add(k, target, -1.);
                    continue;
                }
                kind => {
                    // The branch equation is av * (Vp - Vn) + ai * I = rhs.
                    let k = branch;
                    let (av, ai, rhs) = match kind {
                        Kind::V(s) => (C::ONE, C::ZERO, mode.source(&e.name, s)),
                        Kind::E { plus, minus, gain } => {
                            a.add(k, *plus, -gain);
                            a.add(k, *minus, *gain);
                            (C::ONE, C::ZERO, C::ZERO)
                        }
                        Kind::L(l) => {
                            let (rate, history) = mode.companion(*l, |x| x[k], |x| e.voltage(x));
                            (C::ONE, -rate, history)
                        }
                        _ => unreachable!(),
                    };
                    a.add(p, k, 1.0);
                    a.add(n, k, -1.0);
                    a.add(k, p, av);
                    a.add(k, n, -av);
                    a.add(k, k, ai);
                    a.rhs(k, rhs);
                    continue;
                }
            };
            // Norton form I = g * (Vp - Vn) + offset.
            a.add(p, p, g);
            a.add(p, n, -g);
            a.add(n, p, -g);
            a.add(n, n, g);
            a.rhs(p, -offset);
            a.rhs(n, offset);
        }
        for cap in &self.capacitors {
            cap.stamp(a, mode);
        }
        for charge in &self.charges {
            charge.stamp(a, mode, guess)?;
        }
        Ok(())
    }

    pub fn solve(&self, mode: Mode<'_>, seed: &[C]) -> Result<Vec<C>, String> {
        if let Mode::Ac(_, bias) = mode {
            return self.linearize(mode, bias, false, false);
        }
        if !self.needs_ac_bias() {
            return self.linearize(mode, seed, false, false);
        }
        let mut x = seed.to_vec();
        let mut allow_seed = true;
        for step in 0..MAX_ITERATIONS {
            let (next, seeded) = match self.linearize(mode, &x, step == 0, false) {
                Ok(next) => (next, false),
                Err(_)
                    if allow_seed
                        && self
                            .nonlinear
                            .iter()
                            .any(|e| matches!(e.kind, Kind::M { .. })) =>
                {
                    // The temporary shunt may imply huge forward junction
                    // voltages. Apply the normal limiter to that guess too.
                    (self.linearize(mode, &x, true, true)?, true)
                }
                Err(e) => return Err(e),
            };
            let damping = self
                .nonlinear
                .iter()
                .map(|e| e.damping(&x, &next))
                .fold(1., f64::min);
            // A damped seed may not yet turn on an unrelated floating
            // channel. Only retry the shunt while the initial guess is
            // limited. Never accept a shunted solution as convergence.
            allow_seed = seeded && damping < 1.;
            if !seeded
                && damping == 1.0
                && next
                    .iter()
                    .zip(&x)
                    .all(|(b, a)| (b.re - a.re).abs() <= 1e-12 + 1e-9 * b.re.abs().max(a.re.abs()))
            {
                // Check the true nonlinear current against the tangent just solved.
                let mut converged = true;
                for &e in &self.nonlinear {
                    let (a, b) = e.flows(&x)?;
                    let (c, d) = e.flows(&next)?;
                    converged &= a.consistent(&c, &x, &next);
                    if let (Some(b), Some(d)) = (b, d) {
                        converged &= b.consistent(&d, &x, &next)
                    }
                }
                if let Mode::Time(_, history) = mode {
                    for charge in &self.charges {
                        converged &= charge.consistent(history, &x, &next)?;
                    }
                }
                for &(e, k) in &self.amps {
                    let Kind::A {
                        high, low, model, ..
                    } = e.kind
                    else {
                        unreachable!()
                    };
                    let (hi, lo) = (next[high].re, next[low].re);
                    if hi < lo {
                        return Err(format!(
                            "line {} ({}): reversed OPAMP supply rails",
                            e.line, e.name
                        ));
                    }
                    let expected = next[k + 1].re.clamp(lo, hi);
                    converged &= (next[e.p].re - model.rout * next[k].re - expected).abs()
                        <= 1e-12 + 1e-9 * expected.abs();
                }
                if converged {
                    return Ok(next);
                }
            }
            for (a, b) in x.iter_mut().zip(next) {
                *a = *a * (1.0 - damping) + b * damping;
            }
        }
        Err(format!(
            "Newton iteration did not converge in {MAX_ITERATIONS} steps"
        ))
    }

    pub fn currents(&self, mode: Mode<'_>, x: &[C]) -> Result<Vec<C>, String> {
        let mut currents = self
            .circuit
            .elements
            .iter()
            .zip(&self.branches)
            .map(|(e, &branch)| {
                let current = match &e.kind {
                    Kind::I(s) => mode.source(&e.name, s),
                    Kind::R(r) => e.voltage(x) / *r,
                    Kind::D(_) | Kind::M { .. } | Kind::Q { .. } => {
                        let (bias, ac) = match mode {
                            Mode::Ac(_, bias) => (bias, true),
                            _ => (x, false),
                        };
                        let (main, extra) = e.flows(bias)?;
                        let evaluate = |f: devices::Flow| {
                            if ac {
                                f.differential(x)
                            } else {
                                C::from(f.current())
                            }
                        };
                        // Both MOS flows enter the drain. The BJT base
                        // current, in contrast, is not a collector current.
                        let mut total = evaluate(main);
                        if let (Kind::M { .. }, Some(body)) = (&e.kind, extra) {
                            total += evaluate(body);
                        }
                        total
                    }
                    _ => x[branch],
                };
                if !current.is_finite() {
                    return Err(format!("invalid current in {}", e.name));
                }
                Ok(current)
            })
            .collect::<Result<Vec<_>, _>>()?;
        let fixed = self.capacitors.iter().map(|c| (c.drain_owner, c.branch));
        let nonlinear = self.charges.iter().map(|q| (q.report, q.branch));
        for (owner, branch) in fixed.chain(nonlinear) {
            if let Some(i) = owner {
                currents[i] += x[branch];
                if !currents[i].is_finite() {
                    return Err(format!(
                        "invalid current in {}",
                        self.circuit.elements[i].name
                    ));
                }
            }
        }
        Ok(currents)
    }
}
