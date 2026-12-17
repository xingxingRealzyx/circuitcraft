//! Modified nodal analysis. Unknowns are node voltages (including a fixed
//! ground) followed by currents through independent voltages, C and L.
//! All element currents flow from their first terminal to their second.
use crate::circuit::{Circuit, Diode, Element, Kind, Source};
use crate::matrix::Matrix;
use num_complex::Complex64 as C;
use std::f64::consts::TAU;

pub(crate) const TEMP_C: f64 = 27.0;
const VT: f64 = (TEMP_C + 273.15) * 1.380649e-23 / 1.602176634e-19;
const MAX_ITERATIONS: usize = 100;

pub(crate) struct Solver<'a> {
    pub circuit: &'a Circuit,
    labels: Vec<String>,
    nonlinear: Vec<(&'a Element, Diode)>,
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
    pub fn new(circuit: &'a Circuit) -> Result<Self, String> {
        let mut labels: Vec<_> = circuit.nodes.iter().map(|n| format!("V({n})")).collect();
        let mut nonlinear = Vec::new();
        for e in &circuit.elements {
            match &e.kind {
                Kind::V(_) | Kind::C(_) | Kind::L(_) => labels.push(format!("I({})", e.name)),
                Kind::D(model) => nonlinear.push((e, circuit.models[model])),
                _ => {}
            }
        }
        if labels.len() > 256 {
            return Err("dense solver supports up to 256 unknowns including ground".into());
        }
        Ok(Self {
            circuit,
            labels,
            nonlinear,
        })
    }

    pub fn needs_ac_bias(&self) -> bool {
        !self.nonlinear.is_empty()
    }

    pub fn initial(&self) -> Vec<C> {
        vec![C::ZERO; self.labels.len()]
    }

    fn linearize(&self, mode: Mode<'_>, guess: &[C]) -> Result<Vec<C>, String> {
        let mut a = Matrix::new(self.labels.len());
        let mut branch = self.circuit.nodes.len();
        for e in &self.circuit.elements {
            let (p, n) = (e.p, e.n);
            let (g, offset) = match &e.kind {
                Kind::R(r) => (1.0 / r, C::ZERO),
                Kind::I(s) => (0.0, mode.source(&e.name, s)),
                Kind::D(name) => {
                    let voltage = e.voltage(guess).re;
                    let (i, g) = self.circuit.models[name]
                        .current_and_slope(voltage)
                        .map_err(|s| format!("line {} ({}): {s}", e.line, e.name))?;
                    let dc = if matches!(mode, Mode::Ac(..)) {
                        0.0
                    } else {
                        i - g * voltage
                    };
                    (g, C::from(dc))
                }
                kind => {
                    // The branch equation is av * (Vp - Vn) + ai * I = rhs.
                    let k = branch;
                    branch += 1;
                    let (av, ai, rhs) = match kind {
                        Kind::V(s) => (C::ONE, C::ZERO, mode.source(&e.name, s)),
                        Kind::C(c) => {
                            let (rate, history) = mode.companion(*c, |x| e.voltage(x), |x| x[k]);
                            (-rate, C::ONE, history)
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
        a.solve(&self.labels)
    }

    pub fn solve(&self, mode: Mode<'_>, seed: &[C]) -> Result<Vec<C>, String> {
        if let Mode::Ac(_, bias) = mode {
            return self.linearize(mode, bias);
        }
        if self.nonlinear.is_empty() {
            return self.linearize(mode, seed);
        }
        let mut x = seed.to_vec();
        for _ in 0..MAX_ITERATIONS {
            let next = self.linearize(mode, &x)?;
            // Limit only the iteration step, never the final Shockley current.
            let mut damping = 1.0_f64;
            for &(e, model) in &self.nonlinear {
                let old = e.voltage(&x).re;
                let new = e.voltage(&next).re;
                let upper = old.max(0.0) + 4.0 * model.n * VT;
                if new > upper {
                    damping = damping.min((upper - old) / (new - old));
                }
            }
            if damping == 1.0
                && next
                    .iter()
                    .zip(&x)
                    .all(|(b, a)| (b.re - a.re).abs() <= 1e-12 + 1e-9 * b.re.abs().max(a.re.abs()))
            {
                // Check the true nonlinear current against the tangent just solved.
                let mut converged = true;
                for &(e, model) in &self.nonlinear {
                    let old = e.voltage(&x).re;
                    let new = e.voltage(&next).re;
                    let (i0, g) = model.current_and_slope(old)?;
                    let (i1, _) = model.current_and_slope(new)?;
                    if (i1 - i0 - g * (new - old)).abs() > 1e-12 + 1e-8 * i1.abs() {
                        converged = false;
                    }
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

    pub fn advance(&self, t0: f64, t: f64, previous: &[C]) -> Result<(Vec<C>, Vec<C>), String> {
        // The report grid already contains every PWL corner. Resolve each
        // active ramp with at least eight integration intervals, even when
        // the requested sampling period is longer than the entire ramp.
        let mid = t0 + 0.5 * (t - t0);
        let subdivisions = self
            .circuit
            .elements
            .iter()
            .filter_map(|e| {
                let (Kind::V(src) | Kind::I(src)) = &e.kind else {
                    return None;
                };
                let j = src.pwl.partition_point(|p| p.0 < mid);
                let &(a, va) = src.pwl.get(j.checked_sub(1)?)?;
                let &(b, vb) = src.pwl.get(j)?;
                (va != vb).then_some((8.0 * ((t - t0) / (b - a))).ceil() as usize)
            })
            .max()
            .unwrap_or(1)
            .clamp(1, 8);
        if subdivisions == 1 {
            return self.integrate(t0, t, previous);
        }
        let mut last = t0;
        let mut x = previous.to_vec();
        for i in 1..subdivisions {
            let next = t0 + (t - t0) * (i as f64 / subdivisions as f64);
            x = self.integrate(last, next, &x)?.0;
            last = next;
        }
        self.integrate(last, t, &x)
    }

    fn integrate(&self, t0: f64, t: f64, previous: &[C]) -> Result<(Vec<C>, Vec<C>), String> {
        let step = t - t0;
        let finish = |mode, seed: &[C]| {
            let next = self.solve(mode, seed)?;
            let currents = self.currents(mode, &next)?;
            Ok((next, currents))
        };
        // Explicit DC different from PWL(0) is an ideal step. Start it with
        // backward Euler so a fictitious half-rise is not introduced.
        if t0 == 0.0
            && self.circuit.elements.iter().any(|e| match &e.kind {
                Kind::V(s) | Kind::I(s) => s.pwl.first().is_some_and(|&(_, v)| v != s.dc),
                _ => false,
            })
        {
            return finish(Mode::Time(t, History::Euler { step, previous }), previous);
        }
        let mid = t0 + GAMMA * step;
        let stage = self.solve(
            Mode::Time(mid, History::Trapezoid { step, previous }),
            previous,
        )?;
        finish(
            Mode::Time(
                t,
                History::Bdf {
                    step,
                    previous,
                    stage: &stage,
                },
            ),
            &stage,
        )
    }

    pub fn currents(&self, mode: Mode<'_>, x: &[C]) -> Result<Vec<C>, String> {
        let mut branch = self.circuit.nodes.len();
        self.circuit
            .elements
            .iter()
            .map(|e| {
                let current = match &e.kind {
                    Kind::I(s) => mode.source(&e.name, s),
                    Kind::R(r) => e.voltage(x) / *r,
                    Kind::D(name) => {
                        let d = self.circuit.models[name];
                        if let Mode::Ac(_, bias) = mode {
                            e.voltage(x) * d.current_and_slope(e.voltage(bias).re)?.1
                        } else {
                            C::from(d.current_and_slope(e.voltage(x).re)?.0)
                        }
                    }
                    _ => {
                        let current = x[branch];
                        branch += 1;
                        current
                    }
                };
                if !current.is_finite() {
                    return Err(format!("invalid current in {}", e.name));
                }
                Ok(current)
            })
            .collect()
    }
}
