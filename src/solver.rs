//! Modified nodal analysis. Unknowns are node voltages (including a fixed
//! ground), branch currents and op amp states. Report current entering pin 1.
mod channel;
mod charge;
mod continuation;
mod devices;
mod gear;
use continuation::BiasAssist;
mod junction;
mod lines;
pub(crate) mod noise;
mod returns;
mod transient;
pub(crate) use transient::StepControl;

use crate::circuit::{Circuit, Diode, Element, Kind, Source};
use crate::matrix::{Backend, Cache, Matrix, MatrixInfo};
use num_complex::Complex64 as C;
use std::f64::consts::TAU;

pub(crate) const TEMP_C: f64 = 27.0;
pub(crate) const VT: f64 = (TEMP_C + 273.15) * 1.380649e-23 / 1.602176634e-19;
const MAX_ITERATIONS: usize = 100;

pub(crate) struct Solver<'a> {
    pub circuit: &'a Circuit,
    pub matrix: MatrixInfo,
    cache: Cache,
    reuse: crate::matrix::Reuse,
    labels: Vec<String>,
    // First public branch unknown per element. Used for devices with a
    // branch equation in stamping, terminal currents and noise injections.
    branches: Vec<usize>,
    series_anodes: Vec<usize>,
    has_sine: bool,
    lines: Vec<lines::Line>,
    cores: Vec<(crate::circuit::Core, usize)>,
    behaviors: Vec<&'a Element>,
    nonlinear: Vec<&'a Element>,
    amps: Vec<(&'a Element, usize)>,
    capacitors: Vec<Capacitor<'a>>,
    charges: Vec<charge::Charge<'a>>,
}

// Both explicit capacitors and MOS overlaps use one branch unknown per
// distinct capacitance so TR-BDF2 can recover its previous displacement current.
struct Capacitor<'a> {
    linear_drive: Option<(&'a Source, f64)>,
    parallel: Option<(usize, f64)>,
    p: usize,
    n: usize,
    farads: f64,
    branch: usize,
    drain_owner: Option<usize>,
}

impl Capacitor<'_> {
    // Parallel linear capacitors see the same voltage history, up to
    // polarity. Use the largest branch as the reference to keep |ratio| <= 1.
    fn link_parallel(caps: &mut [Self]) {
        let terminals = |c: &Self| (c.p.min(c.n), c.p.max(c.n));
        let mut largest = std::collections::HashMap::new();
        for c in caps.iter() {
            let entry = (c.branch, c.p, c.farads);
            let best = largest.entry(terminals(c)).or_insert(entry);
            if c.farads > best.2 {
                *best = entry;
            }
        }
        for c in caps {
            let (k, positive, farads) = largest[&terminals(c)];
            let ratio = c.farads / farads;
            if k != c.branch && ratio > 0. {
                c.parallel = Some((k, if c.p == positive { ratio } else { -ratio }));
            }
        }
    }

    fn voltage(&self, x: &[C]) -> C {
        x[self.p] - x[self.n]
    }

    fn stamp(&self, a: &mut Matrix, mode: Mode<'_>) {
        let k = self.branch;
        let (rate, history) = mode.companion(self.farads, |x| self.voltage(x), |x| x[k]);
        a.add(self.p, k, 1.);
        a.add(self.n, k, -1.);
        // An independent PWL source in parallel prescribes the voltage
        // exactly. Use the incoming segment slope at an edge. This avoids
        // forming and subtracting large C/h terms at a tiny internal step.
        if let (Mode::Time(t, _), Some((source, sign))) = (mode, self.linear_drive) {
            let j = source.pwl.partition_point(|&(time, _)| time < t);
            let current = if j > 0 && j < source.pwl.len() {
                let (t0, v0) = source.pwl[j - 1];
                let (t1, v1) = source.pwl[j];
                sign * self.farads * ((v1 - v0) / (t1 - t0))
            } else {
                0.
            };
            a.add(k, k, 1.);
            a.rhs(k, current);
            return;
        }
        // For tiny Gear steps, parallel C/h rows can become numerically
        // identical after scaling. Keep one charge equation and express
        // the others as signed current ratios. All branch probes and KCL
        // stamps are retained. No step or pivot tolerance is changed.
        if let (Mode::Time(_, History::Gear { .. }), Some((reference, ratio))) =
            (mode, self.parallel)
        {
            a.add(k, k, 1.);
            a.add(k, reference, -ratio);
            return;
        }
        // In the increment system, apply C/h to voltage differences.
        // Subtracting absolute companion currents first can inject a
        // spurious current larger than the entire device current.
        if let Mode::Time(
            _,
            History::Gear {
                step,
                previous,
                older,
                ratio: r,
            },
        ) = mode
            && !a.origin.is_empty()
        {
            let history = rate * (self.voltage(&a.origin) - self.voltage(previous))
                + (self.farads / step * r * r / (1. + r))
                    * (self.voltage(older) - self.voltage(previous))
                - a.origin[k];
            a.increment(k, self.p, -rate);
            a.increment(k, self.n, rate);
            a.increment(k, k, 1.);
            a.rhs(k, history);
            return;
        }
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
    Gear {
        step: f64,
        previous: &'a [C],
        older: &'a [C],
        ratio: f64,
    },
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
            Self::Time(t, _) if s.sine.is_some() => C::from(s.sine.unwrap().value(t)),
            Self::Time(t, _) if s.pulse.is_some() => C::from(s.pulse.unwrap().value(t)),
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
            Self::Time(
                _,
                History::Gear {
                    step,
                    previous,
                    older,
                    ratio: r,
                },
            ) => {
                let a = (1. + 2. * r) / (1. + r);
                let b = r * r / (1. + r);
                (
                    C::from(k / step * a),
                    (k / step) * (b * (state(older) - state(previous)) - a * state(previous)),
                )
            }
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
        let thermal = self.n * self.vt;
        let normalized = voltage / thermal;
        let mut current = self.is * normalized.exp_m1();
        let mut slope = self.is * normalized.exp() / thermal;
        if self.isr > 0. {
            // Match the SPICE reverse continuation for extended diodes:
            // freeze recombination at -3 n Vt and continue diffusion
            // with a cubic tail having the same value and first derivative.
            let boundary = -3. * thermal;
            let vr = voltage.max(boundary);
            let vj = self.junction.potential;
            let m = self.junction.grading;
            let x = 1. - vr / vj;
            let square = x * x + 0.005;
            let factor = square.powf(m * 0.5);
            let scale = self.nr * self.vt;
            let rec = self.isr * (vr / scale).exp_m1() * factor;
            if voltage < boundary {
                let tail = (boundary / (std::f64::consts::E * voltage)).powi(3);
                current = self.is * (tail - 1.);
                slope = -3. * self.is * tail / voltage;
            } else {
                // Differentiate both the exponential and the voltage-
                // dependent generation factor, including d(1 - V/VJ)/dV.
                slope +=
                    self.isr * (vr / scale).exp() * factor / scale - rec * m * x / (vj * square);
            }
            current += rec;
        }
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
        let mut lines = Vec::new();
        let mut cores = Vec::new();
        let mut behaviors = Vec::new();
        let mut amps = Vec::new();
        let mut capacitors = Vec::new();
        let mut drives = std::collections::HashMap::new();
        for e in &circuit.elements {
            if let Kind::V(s) = &e.kind
                && !s.pwl.is_empty()
                && s.initial_value() == s.dc
            {
                drives.insert((e.p, e.n), (s, 1.));
                drives.insert((e.n, e.p), (s, -1.));
            }
        }
        let mut branches = Vec::with_capacity(circuit.elements.len());
        let mut series_anodes: Vec<_> = (0..circuit.nodes.len()).collect();
        for e in &circuit.elements {
            if e.name.starts_with("@Rs:") {
                series_anodes[e.n] = e.p;
            }
            branches.push(labels.len());
            match &e.kind {
                Kind::T { p2, n2, z, delay } => {
                    lines.push(lines::Line::new(
                        (e.p, e.n),
                        (*p2, *n2),
                        labels.len(),
                        *z,
                        *delay,
                    ));
                    labels.push(format!("I({})", e.name));
                    labels.push(format!("I2({})", e.name));
                }
                Kind::Behavior { voltage, .. } => {
                    behaviors.push(e);
                    if *voltage {
                        labels.push(format!("I({})", e.name))
                    }
                }
                Kind::CurrentControlled { voltage: true, .. }
                | Kind::Initial(_)
                | Kind::E { .. }
                | Kind::V(_)
                | Kind::C(_)
                | Kind::Saturable(_)
                | Kind::L(_) => {
                    if let Kind::Saturable(core) = e.kind {
                        cores.push((core, labels.len()));
                    }
                    if let Kind::C(farads) = e.kind {
                        capacitors.push(Capacitor {
                            linear_drive: drives.get(&(e.p, e.n)).copied(),
                            parallel: None,
                            p: e.p,
                            n: e.n,
                            farads,
                            branch: labels.len(),
                            drain_owner: None,
                        });
                    }
                    labels.push(format!("I({})", e.name))
                }
                Kind::S { .. } | Kind::D(_) | Kind::Q { .. } | Kind::M { .. } => nonlinear.push(e),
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
                            linear_drive: drives.get(&(p, gate)).copied(),
                            parallel: None,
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
        Capacitor::link_parallel(&mut capacitors);
        Ok(Self {
            circuit,
            matrix: MatrixInfo::resolve(labels.len(), backend)?,
            cache: Cache::default(),
            reuse: Default::default(),
            labels,
            branches,
            series_anodes,
            has_sine: circuit
                .elements
                .iter()
                .any(|e| matches!(&e.kind, Kind::V(s)|Kind::I(s) if s.sine.is_some())),
            lines,
            cores,
            behaviors,
            nonlinear,
            amps,
            capacitors,
            charges,
        })
    }

    pub(crate) fn current_unknown(&self, index: usize) -> bool {
        index >= self.circuit.nodes.len()
            && !self
                .amps
                .iter()
                .any(|(_, k)| index == k + 1 || index == k + 2)
    }

    pub fn needs_ac_bias(&self) -> bool {
        !self.cores.is_empty()
            || !self.nonlinear.is_empty()
            || !self.amps.is_empty()
            || !self.behaviors.is_empty()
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
        seed_conductance: bool,
        assist: BiasAssist,
    ) -> Result<Vec<C>, String> {
        let mut a = if matches!(mode, Mode::Time(_, History::Gear { .. })) {
            Matrix::transient(self.matrix)
        } else {
            Matrix::new(self.matrix)
        };
        // Below 0.1 ps even ~100 nF at a 1 V bias loses more than
        // 0.1 nA when evaluating two C/h terms separately. Shift the
        // unknowns and integrate the changes instead. The same pivot,
        // linear residual and nonlinear convergence tests still apply.
        let shifted = matches!(mode, Mode::Time(_, History::Gear { step, .. }) if step < 1e-13);
        if shifted {
            a.origin = guess.to_vec();
        }
        self.stamp(&mut a, mode, guess, first, seed_conductance, assist)?;
        let mut next = a.refactor(&self.labels, &self.cache, &self.reuse)?;
        if shifted {
            for (v, g) in next.iter_mut().zip(guess) {
                *v += g;
            }
        }
        Ok(next)
    }

    fn stamp(
        &self,
        a: &mut Matrix,
        mode: Mode<'_>,
        guess: &[C],
        first: bool,
        seed_conductance: bool,
        assist: BiasAssist,
    ) -> Result<(), String> {
        if assist.gmin > 0. {
            for k in 1..self.circuit.nodes.len() {
                a.add(k, k, assist.gmin);
            }
        }
        for line in &self.lines {
            line.stamp(a, mode)?;
        }
        // In DC the only currents at the private junction are the diode
        // and its series resistor. Sum that KCL row into the external one
        // analytically: adding a tiny junction slope to 1/RS and cancelling
        // 1/RS during elimination can destroy the sole DC path of a capacitor.
        let combine_series =
            matches!(mode, Mode::Bias | Mode::Dc(..)) && !seed_conductance && assist.gmin == 0.;
        for (e, &branch) in self.circuit.elements.iter().zip(&self.branches) {
            let (p, n) = (e.p, e.n);
            let (g, offset) = match &e.kind {
                Kind::T { .. } => continue,
                Kind::Behavior { voltage, expr } => {
                    let (value, gradient) = expr
                        .bind(&self.branches)
                        .eval(guess)
                        .map_err(|s| format!("line {} ({}): {s}", e.line, e.name))?;
                    let bias = if matches!(mode, Mode::Ac(..)) {
                        0.
                    } else {
                        value - gradient.iter().map(|&(i, g)| guess[i].re * g).sum::<f64>()
                    };
                    if *voltage {
                        // A selected IF arm may make the output voltage
                        // identical to its own control. Its entire branch
                        // row then vanishes, irrespective of any KCL shunt.
                        // Describe the local linearization, never choose a
                        // voltage or assume a global root exists.
                        if p != n
                            && gradient.len() == usize::from(p != 0) + usize::from(n != 0)
                            && gradient
                                .iter()
                                .all(|&(k, g)| (k == p && g == 1.) || (k == n && g == -1.))
                        {
                            let issue = if bias == 0. {
                                "unconstrained"
                            } else {
                                "inconsistent"
                            };
                            return Err(format!(
                                "line {} ({}): {issue} behavioral voltage feedback, zero Jacobian row for {} (offset {bias:e})",
                                e.line, e.name, self.labels[branch]
                            ));
                        }
                        a.add(p, branch, 1.);
                        a.add(n, branch, -1.);
                        a.add(branch, p, 1.);
                        a.add(branch, n, -1.);
                        for (i, g) in gradient {
                            a.add(branch, i, -g);
                        }
                        a.rhs(branch, bias);
                    } else {
                        for (i, g) in gradient {
                            a.add(p, i, g);
                            a.add(n, i, -g);
                        }
                        a.rhs(p, -bias);
                        a.rhs(n, bias);
                    }
                    continue;
                }
                Kind::R(r) if combine_series && e.name.starts_with("@Rs:") => {
                    a.add(n, n, 1. / r);
                    a.add(n, p, -1. / r);
                    continue;
                }
                Kind::D(_) if assist.cold => (1e-9, C::ZERO),
                Kind::R(r) => (1.0 / r, C::ZERO),
                Kind::CurrentControlled {
                    voltage: false,
                    index,
                    gain,
                    ..
                } => {
                    a.add(p, self.branches[*index], *gain);
                    a.add(n, self.branches[*index], -*gain);
                    continue;
                }
                Kind::G { plus, minus, gain } => {
                    a.add(p, *plus, *gain);
                    a.add(p, *minus, -*gain);
                    a.add(n, *plus, -*gain);
                    a.add(n, *minus, *gain);
                    continue;
                }
                Kind::I(s) => (0.0, mode.source(&e.name, s) * assist.scale),
                Kind::C(_) => continue, // Stamped with internal branches below.
                Kind::S { .. } | Kind::D(_) | Kind::Q { .. } | Kind::M { .. } => {
                    let (main, extra) = e
                        .flows(guess)
                        .map_err(|s| format!("line {} ({}): {s}", e.line, e.name))?;
                    let ac = matches!(mode, Mode::Ac(..));
                    main.stamp(a, guess, ac);
                    if combine_series && self.series_anodes[p] != p {
                        main.stamp_at_anode(a, guess, self.series_anodes[p]);
                    }
                    if let Some(flow) = extra {
                        flow.stamp(a, guess, ac);
                    }
                    // An off MOS or cold junction can be nearly singular at zero bias.
                    // Only seed Newton. Convergence requires the unmodified circuit.
                    if seed_conductance && matches!(e.kind, Kind::M { .. } | Kind::D(_)) {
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
                        Kind::Initial(value) => {
                            if matches!(mode, Mode::Bias) {
                                (C::ONE, C::ZERO, C::from(*value))
                            } else {
                                a.add(k, k, 1.);
                                continue;
                            }
                        }
                        Kind::CurrentControlled {
                            voltage: true,
                            index,
                            gain,
                            ..
                        } => {
                            a.add(k, self.branches[*index], -*gain);
                            (C::ONE, C::ZERO, C::ZERO)
                        }
                        Kind::V(s) => (C::ONE, C::ZERO, mode.source(&e.name, s) * assist.scale),
                        Kind::E { plus, minus, gain } => {
                            a.add(k, *plus, -gain);
                            a.add(k, *minus, *gain);
                            (C::ONE, C::ZERO, C::ZERO)
                        }
                        Kind::Saturable(core) => {
                            // V = d Phi(I) / dt. History uses the actual flux,
                            // including its nonlinear offset, at every stage.
                            let (rate, history) = mode.companion(
                                1.,
                                |x| C::from(core.flux(x[k].re)),
                                |x| e.voltage(x),
                            );
                            let i = guess[k].re;
                            let l = core.incremental(i);
                            let rhs = if matches!(mode, Mode::Ac(..)) {
                                C::ZERO
                            } else {
                                history + rate * (core.flux(i) - l * i)
                            };
                            (C::ONE, -rate * l, rhs)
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
            return self.linearize(mode, bias, false, false, BiasAssist::OFF);
        }
        if !self.needs_ac_bias() {
            return self.linearize(mode, seed, false, false, BiasAssist::OFF);
        }
        match self.newton(mode, seed, BiasAssist::OFF) {
            Err(e)
                if matches!(mode, Mode::Bias | Mode::Dc(..))
                    && (e.starts_with("Newton iteration")
                        || e.contains("singular or ill-conditioned")
                        || e.contains("exponential overflow")) =>
            {
                self.continue_bias(mode, seed)
                    .map_err(|why| format!("{e}; continuation failed: {why}"))
            }
            answer => answer,
        }
    }

    fn newton(&self, mode: Mode<'_>, seed: &[C], assist: BiasAssist) -> Result<Vec<C>, String> {
        self.iterate(mode, seed, assist, None)
    }

    fn iterate(
        &self,
        mode: Mode<'_>,
        seed: &[C],
        assist: BiasAssist,
        mut log: Option<&mut Vec<String>>,
    ) -> Result<Vec<C>, String> {
        let mut x = seed.to_vec();
        let mut allow_seed = true;
        let gear = matches!(mode, Mode::Time(_, History::Gear { .. }));
        let tolerance = |k: usize, a: f64, b: f64| {
            let scale = a.abs().max(b.abs());
            if gear {
                (if k < self.circuit.nodes.len() {
                    1e-7
                } else {
                    1e-10
                }) + 1e-5 * scale
            } else {
                1e-12 + 1e-9 * scale
            }
        };
        let mut worst = String::new();
        // Several controls may switch sequentially before a junction
        // starts converging. Bound the work without loosening tolerances.
        let limit = if gear { 48 } else { MAX_ITERATIONS };
        for step in 0..limit {
            let (next, seeded) = match self.linearize(mode, &x, step == 0, false, assist) {
                Ok(next) => (next, false),
                Err(_)
                    if allow_seed
                        && self
                            .nonlinear
                            .iter()
                            .any(|e| matches!(e.kind, Kind::M { .. } | Kind::D(_))) =>
                {
                    // The temporary shunt may imply huge forward junction
                    // voltages. Apply the normal limiter to that guess too.
                    (self.linearize(mode, &x, true, true, assist)?, true)
                }
                Err(e) => return Err(e),
            };
            let mut damping = self
                .nonlinear
                .iter()
                .map(|e| e.damping(&x, &next))
                .fold(1., f64::min);
            if matches!(mode, Mode::Bias | Mode::Dc(..)) {
                damping = damping.min(self.table_damping(&x, &next));
            }
            // A Gear trial may turn off the sole conducting junction
            // partway through Newton. Allow a fresh seed at that point.
            // Acceptance always requires a full, unshunted solve.
            allow_seed = gear || (seeded && damping < 1.);
            if !seeded
                && damping == 1.0
                && next
                    .iter()
                    .zip(&x)
                    .enumerate()
                    .all(|(k, (b, a))| (b.re - a.re).abs() <= tolerance(k, a.re, b.re))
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
                    for &(core, k) in &self.cores {
                        let (a, b) = (x[k].re, next[k].re);
                        let error = core.flux(b) - core.flux(a) - core.incremental(a) * (b - a);
                        let (rate, _) = mode.companion(1., |_| C::ZERO, |_| C::ZERO);
                        let roundoff =
                            16. * f64::EPSILON * (core.flux(b).abs() + core.flux(a).abs());
                        converged &= (error.abs() - roundoff) * rate.re <= 1e-10;
                    }
                    for charge in &self.charges {
                        converged &= charge.consistent(history, &x, &next)?;
                    }
                }
                for e in &self.behaviors {
                    let Kind::Behavior { expr, voltage } = &e.kind else {
                        unreachable!()
                    };
                    let expr = expr.bind(&self.branches);
                    let (value, grad) = expr.eval(&x)?;
                    let actual = expr.eval(&next)?.0;
                    let estimated = value
                        + grad
                            .iter()
                            .map(|&(i, g)| g * (next[i] - x[i]).re)
                            .sum::<f64>();
                    let floor = if *voltage { 1e-10 } else { 1e-12 };
                    converged &= (actual - estimated).abs() <= floor + 1e-9 * actual.abs();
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
            if step + 1 == limit || log.is_some() {
                let (index, ratio) = next
                    .iter()
                    .zip(&x)
                    .enumerate()
                    .map(|(i, (a, b))| (i, (a.re - b.re).abs() / tolerance(i, a.re, b.re)))
                    .max_by(|a, b| a.1.total_cmp(&b.1))
                    .unwrap();
                worst = format!(
                    "{} from {:.7e} to {:.7e}, scaled update {ratio:.2e}, damping {damping:.3e}",
                    self.labels[index], x[index].re, next[index].re
                );
                if let Some((error, name)) = self
                    .behaviors
                    .iter()
                    .filter_map(|e| {
                        let Kind::Behavior { expr, .. } = &e.kind else {
                            return None;
                        };
                        let expr = expr.bind(&self.branches);
                        let (v, g) = expr.eval(&x).ok()?;
                        let diff = expr.eval(&next).ok()?.0
                            - v
                            - g.iter().map(|&(i, g)| g * (next[i] - x[i]).re).sum::<f64>();
                        Some((diff.abs(), &e.name))
                    })
                    .max_by(|a, b| a.0.total_cmp(&b.0))
                    && error > 1e-12
                {
                    worst.push_str(&format!(", behavior {name} residual {error:.3e}"));
                }
                if let Some(rows) = log.as_mut() {
                    rows.push(format!("#{} {worst}", step + 1));
                }
            }
            // Only backtrack stalled iterations. Recheck the original
            // equations on the next Newton pass, including hard IF arms.
            if !seeded && step >= 6 && step + 1 < limit && !gear {
                damping = self.backtrack(mode, &x, &next, assist, damping);
            }
            // Interpolate the increment so an already exact voltage stays
            // bit-identical during damping of an unrelated junction. A
            // one-ulp drift can select the opposite arm of a hard IF.
            for (a, b) in x.iter_mut().zip(next) {
                *a = if damping == 1. {
                    b
                } else {
                    *a + (b - *a) * damping
                };
            }
        }
        Err(format!(
            "Newton iteration did not converge in {limit} steps, {worst}"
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
                    Kind::Behavior {
                        voltage: false,
                        expr,
                    } => {
                        let expr = expr.bind(&self.branches);
                        match mode {
                            Mode::Ac(_, bias) => {
                                expr.eval(bias)?.1.into_iter().map(|(i, g)| x[i] * g).sum()
                            }
                            _ => C::from(expr.eval(x)?.0),
                        }
                    }
                    Kind::I(s) => mode.source(&e.name, s),
                    Kind::CurrentControlled {
                        voltage: false,
                        index,
                        gain,
                        ..
                    } => x[self.branches[*index]] * *gain,
                    Kind::G { plus, minus, gain } => (x[*plus] - x[*minus]) * *gain,
                    Kind::R(r) => e.voltage(x) / *r,
                    Kind::S { .. } | Kind::D(_) | Kind::M { .. } | Kind::Q { .. } => {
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
