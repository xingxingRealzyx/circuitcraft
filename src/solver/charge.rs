//! A nonlinear storage branch carries dQ/dt into p, and out of n. MOS
//! inversion uses two such branches with the same source return. The charge
//! on a terminal may depend on another voltage, so a reciprocal two-node
//! capacitor cannot generally represent the small-signal Jacobian.
use super::{C, Diode, Element, History, Kind, Matrix, Mode, TAU};
use crate::circuit::{Bipolar, Mos};

enum Law<'a> {
    Junction(&'a Diode, f64),
    Base(&'a Bipolar),
    Gate(&'a Mos),
    Drain(&'a Mos),
}

pub(super) struct Charge<'a> {
    owner: &'a Element,
    law: Law<'a>,
    p: usize,
    n: usize,
    control: usize,
    pub(super) branch: usize,
    pub(super) report: Option<usize>,
}

impl<'a> Charge<'a> {
    pub(super) fn collect(
        e: &'a Element,
        index: usize,
        labels: &mut Vec<String>,
        branches: &mut Vec<Self>,
    ) {
        let (p, n) = (e.p, e.n);
        let mut add = |name, p, n, control, law, report: bool| {
            // With D and S externally shorted the drain still has a measurable
            // terminal current. Keep it even though its node stamps cancel.
            if p == n && (control == n || !report) {
                return;
            }
            branches.push(Self {
                owner: e,
                law,
                p,
                n,
                control,
                branch: labels.len(),
                report: report.then_some(index),
            });
            labels.push(format!("I{name}({})", e.name));
        };
        match &e.kind {
            Kind::D(d) if d.junction.enabled() => {
                add("j", p, n, n, Law::Junction(d, 1.), true);
            }
            Kind::Q { base, model } => {
                if model.forward.junction.transit > 0. && model.variable_base_charge() {
                    add("be", *base, n, p, Law::Base(model), false);
                } else if model.forward.junction.enabled() {
                    add(
                        "be",
                        *base,
                        n,
                        n,
                        Law::Junction(&model.forward, model.sign),
                        false,
                    );
                }
                if model.reverse.junction.enabled() {
                    // The public current enters the collector, not the base.
                    add(
                        "cb",
                        p,
                        *base,
                        *base,
                        Law::Junction(&model.reverse, -model.sign),
                        true,
                    );
                }
            }
            Kind::M { gate, model, .. } => {
                if model.body.junction.enabled() {
                    add("db", p, n, n, Law::Junction(&model.body, -model.sign), true);
                }
                if model.cox_wl > 0. {
                    add("g", *gate, n, p, Law::Gate(model), false);
                    add("d", p, n, *gate, Law::Drain(model), true);
                }
            }
            _ => {}
        }
    }

    pub(super) fn voltages(&self, x: &[C]) -> (f64, f64) {
        (
            x[self.p].re - x[self.n].re,
            x[self.control].re - x[self.n].re,
        )
    }

    // The hard threshold has a discontinuous small-signal capacitance.
    // A charge-conserving step can span it, but instantaneous dQ/dt need
    // not converge from the two sides even for an arbitrarily small step.
    pub(super) fn switched(&self, start: &[C], end: &[C], tolerance: f64) -> bool {
        let Law::Drain(m) = self.law else {
            return false;
        };
        if m.nfactor > 0. {
            return false;
        }
        let overdrive = |x| {
            let (ds, gs) = self.voltages(x);
            m.sign * gs - m.threshold - (m.sign * ds).min(0.)
        };
        let last = overdrive(end);
        last.abs() > tolerance && (overdrive(start) > 0.) != (last > 0.)
    }

    // [Q, dQ/dVport, dQ/dVcontrol] in physical polarity. Both the applied
    // voltage and Q change sign for a complementary device, hence dQ/dV does not.
    fn evaluate(&self, x: &[C]) -> Result<[f64; 3], String> {
        let (v, u) = self.voltages(x);
        let result = match self.law {
            Law::Junction(d, sign) => {
                let (q, c) = d.junction.charge_and_slope(sign * v, Some(*d))?;
                [sign * q, c, 0.]
            }
            Law::Base(m) => {
                let be = m.sign * v;
                let bc = m.sign * (x[self.p].re - x[self.control].re);
                let (f, gf) = m.forward.current_and_slope(be)?;
                let (r, gr) = m.reverse.current_and_slope(bc)?;
                let [qb, qf, qr] = m.base_factor(be, bc, (f, gf), (r, gr))?;
                let mut depletion = m.forward.junction;
                let tf = depletion.transit;
                depletion.transit = 0.;
                let (q, c) = depletion.charge_and_slope(be, None)?;
                let diffusion = tf * (f / qb);
                let dbe = (tf * gf - diffusion * qf) / qb;
                let dbc = -diffusion * qr / qb;
                // The branch coordinates are Vbe and Vce, Vbc=Vbe-Vce.
                [m.sign * (q + diffusion), c + dbe + dbc, -dbc]
            }
            Law::Gate(m) | Law::Drain(m) => {
                let gate = matches!(self.law, Law::Gate(_));
                let (gs, ds) = if gate { (v, u) } else { (u, v) };
                let [g, d] = m.charges(m.sign * gs - m.threshold, m.sign * ds);
                if gate {
                    [m.sign * g[0], g[1], g[2]]
                } else {
                    [m.sign * d[0], d[2], d[1]]
                }
            }
        };
        if !result.iter().all(|x| x.is_finite()) {
            return Err("non-finite terminal charge or derivative".into());
        }
        Ok(result)
    }

    /// Seed an LC trial only from stored charge that can change at the
    /// current bias. A reverse-saturated diffusion law can yield dQ/dV
    /// near 1e-200 even though Q has already rounded to -TT*IS. Such a
    /// derivative would force an unrelated inductor to start at ~1e-100 s.
    /// A deep-cutoff continuous channel likewise has an exponentially
    /// small tail, below machine precision relative to its oxide capacitance.
    /// The actual Jacobian, charge integration and error tests are unchanged.
    pub(super) fn seed_capacitance(&self, x: &[C]) -> Result<f64, String> {
        let [q, dv, du] = self.tangent(x)?;
        let cap = dv.abs().max(du.abs());
        let d = match self.law {
            Law::Junction(d, _) => d,
            Law::Base(model) => &model.forward,
            Law::Gate(m) | Law::Drain(m) => {
                return Ok(if m.nfactor > 0. && cap <= f64::EPSILON * m.cox_wl {
                    0.
                } else {
                    cap
                });
            }
        };
        if d.junction.c0 == 0. && cap * d.n * d.vt <= f64::EPSILON * q.abs() {
            return Ok(0.);
        }
        Ok(cap)
    }

    pub(super) fn tangent(&self, x: &[C]) -> Result<[f64; 3], String> {
        self.evaluate(x)
            .map_err(|msg| format!("line {} ({}): {msg}", self.owner.line, self.owner.name))
    }

    // Return the rate multiplying Q and the actual current at the iterate.
    // Use charge differences before scaling by 1/h. In particular, a settled
    // bias must not inject an artificial current when the time step is tiny.
    fn companion(&self, h: History<'_>, q: f64) -> Result<(f64, f64), String> {
        let k = self.branch;
        let (a, i) = match h {
            History::Gear {
                step,
                previous,
                older,
                ratio: r,
            } => {
                let a = (1. + 2. * r) / (1. + r) / step;
                let b = r * r / (1. + r) / step;
                let last = self.tangent(previous)?[0];
                (a, a * (q - last) + b * (self.tangent(older)?[0] - last))
            }
            History::Euler { step, previous } => {
                (1. / step, (q - self.tangent(previous)?[0]) / step)
            }
            History::Trapezoid { step, previous } => {
                let a = 2. / (super::GAMMA * step);
                (a, a * (q - self.tangent(previous)?[0]) - previous[k].re)
            }
            History::Bdf {
                step,
                previous,
                stage,
            } => {
                let a = 2. / (super::GAMMA * step);
                let b = (1. - super::GAMMA) / (super::GAMMA * step);
                let mid = self.tangent(stage)?[0];
                (a, a * (q - mid) + b * (self.tangent(previous)?[0] - mid))
            }
        };
        Ok((a, i))
    }

    pub(super) fn stamp(&self, a: &mut Matrix, mode: Mode<'_>, guess: &[C]) -> Result<(), String> {
        let k = self.branch;
        a.add(k, k, 1.);
        if matches!(mode, Mode::Bias | Mode::Dc(..)) {
            return Ok(());
        }
        let [q, dv, du] = self.tangent(guess)?;
        let rate = match mode {
            Mode::Ac(f, _) => C::new(0., TAU * f),
            Mode::Time(_, h) => {
                let (rate, current) = self.companion(h, q)?;
                let (v, u) = self.voltages(guess);
                // I(guess) already contains charge *differences*. In
                // increment coordinates do not first translate the RHS
                // to absolute voltages, losing that small current.
                if !a.origin.is_empty() {
                    a.add(self.p, k, 1.);
                    a.add(self.n, k, -1.);
                    a.rhs(k, current);
                    a.increment(k, self.p, -rate * dv);
                    a.increment(k, self.control, -rate * du);
                    a.increment(k, self.n, rate * (dv + du));
                    return Ok(());
                }
                a.rhs(k, current - rate * (dv * v + du * u));
                C::from(rate)
            }
            _ => unreachable!(),
        };
        a.add(self.p, k, 1.);
        a.add(self.n, k, -1.);
        a.add(k, self.p, -rate * dv);
        a.add(k, self.control, -rate * du);
        a.add(k, self.n, rate * (dv + du));
        Ok(())
    }

    pub(super) fn consistent(&self, h: History<'_>, x: &[C], next: &[C]) -> Result<bool, String> {
        let [q, dv, du] = self.tangent(x)?;
        let [new, _, _] = self.tangent(next)?;
        let (v, u) = self.voltages(x);
        let (vn, un) = self.voltages(next);
        let (rate, i) = self.companion(h, new)?;
        let error = (new - q) - dv * (vn - v) - du * (un - u);
        // Q has finite precision even at a stationary nonzero bias.
        let roundoff = 16. * f64::EPSILON * (q.abs() + new.abs());
        Ok(rate * (error.abs() - roundoff) <= 1e-12 + 1e-8 * i.abs())
    }
}
