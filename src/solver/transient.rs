//! Independent internal time steps for each transient analysis.
//! The requested output times and the PWL corners remain hard boundaries.
use super::{C, GAMMA, History, Kind, Mode, Solver};

const REL_TOL: f64 = 1e-9;
const VOLT_TOL: f64 = 1e-10;
const AMP_TOL: f64 = 1e-13;
const MAX_TRIALS: usize = 1_000_000;

pub(crate) struct StepControl {
    suggested: f64,
    remaining: usize,
}

impl StepControl {
    pub fn restart(&mut self) {
        self.suggested = f64::INFINITY;
    }

    // The controller restarts at each analysis, but the remaining trial
    // budget is shared by nominal and all variants, including rejected steps.
    pub fn for_study() -> Self {
        Self {
            remaining: 4 * MAX_TRIALS,
            ..Self::new()
        }
    }

    pub fn new() -> Self {
        Self {
            suggested: f64::INFINITY,
            remaining: MAX_TRIALS,
        }
    }
}

impl Solver<'_> {
    // At startup and at slope changes a very long implicit step can damp a
    // fast LC mode in *both* trial solutions before we even observe it.
    // Seed the controller using the smallest LC time scale. This is only
    // a starting guess: settled modes must not constrain the whole run.
    fn step_limits(&self, t0: f64, t: f64) -> (f64, f64) {
        let mut min_l = f64::INFINITY;
        let mut min_c = f64::INFINITY;
        let mut limit = t - t0;
        let mut restart = t0 == 0.;
        for e in &self.circuit.elements {
            match &e.kind {
                Kind::C(c) => min_c = min_c.min(*c),
                Kind::L(l) => min_l = min_l.min(*l),
                Kind::V(src) | Kind::I(src) => {
                    let j = src.pwl.partition_point(|p| p.0 <= t0);
                    if j == 0 {
                        continue;
                    }
                    let (start, a) = src.pwl[j - 1];
                    restart |= start == t0;
                    // PWL corners are always part of the report axis.
                    if let Some(&(end, b)) = src.pwl.get(j)
                        && a != b
                    {
                        limit = limit.min((end - start) / 8.);
                    }
                }
                _ => {}
            }
        }
        if restart && min_l.is_finite() && min_c.is_finite() {
            (limit.min(min_l.sqrt() * min_c.sqrt()), limit)
        } else {
            (limit, limit)
        }
    }

    // Compare stored energy variables only. Algebraic branch currents (e.g.
    // the current in a voltage-driven capacitor) can jump at PWL corners.
    fn state_error(&self, coarse: &[C], fine: &[C]) -> f64 {
        let mut branch = self.circuit.nodes.len();
        let mut worst = 0.0_f64;
        for element in &self.circuit.elements {
            let (a, b, floor) = match element.kind {
                Kind::R(_) | Kind::I(_) | Kind::D(_) | Kind::Q { .. } | Kind::M { .. } => continue,
                Kind::A { .. } => {
                    branch += 2;
                    (coarse[branch - 1].re, fine[branch - 1].re, VOLT_TOL)
                }
                Kind::V(_) | Kind::E { .. } => {
                    branch += 1;
                    continue;
                }
                Kind::C(_) => (
                    element.voltage(coarse).re,
                    element.voltage(fine).re,
                    VOLT_TOL,
                ),
                Kind::L(_) => (coarse[branch].re, fine[branch].re, AMP_TOL),
            };
            branch += 1;
            let ratio = (a - b).abs() / (floor + REL_TOL * a.abs().max(b.abs()));
            if !ratio.is_finite() {
                return f64::INFINITY;
            }
            worst = worst.max(ratio);
        }
        worst
    }

    pub fn advance(
        &self,
        t0: f64,
        t: f64,
        previous: &[C],
        control: &mut StepControl,
    ) -> Result<(Vec<C>, Vec<C>), String> {
        let (first, limit) = self.step_limits(t0, t);
        control.suggested = control.suggested.min(first);
        let mut now = t0;
        let mut state = previous.to_vec();
        loop {
            control.remaining = control
                .remaining
                .checked_sub(1)
                .ok_or("transient integration exceeded the internal step budget")?;
            let h = control.suggested.min(limit);
            // Snap roundoff-sized remainders to the requested boundary.
            let end = if (t - now) - h <= 8.0 * f64::EPSILON * t {
                t
            } else {
                now + h
            };
            let dt = end - now;
            let half = now + 0.5 * dt;
            if !(now < half && half < end) {
                return Err(format!(
                    "transient integration reached time resolution at {now} s"
                ));
            }

            // Step doubling. Never feed rejected trials back into the history.
            // Keep the two-half-step state without extrapolating nonlinear values.
            let (coarse, _) = self.integrate(now, end, &state)?;
            let (mid, _) = self.integrate(now, half, &state)?;
            let (fine, currents) = self.integrate(half, end, &mid)?;
            let error = self.state_error(&coarse, &fine);
            let factor = (0.9 / error.cbrt()).clamp(0.1, 4.0);
            control.suggested = dt * factor;
            if error > 1.0 {
                continue;
            }
            if end == t {
                return Ok((fine, currents));
            }
            now = end;
            state = fine;
        }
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
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn sparse_fast_lc_must_not_silently_settle() {
        // 200001 half cycles. The true endpoint is 2 mV. Both coarse and
        // refined L-stable steps used to erase the oscillation and report 1 mV.
        let deck = "LC\nVs x 0 DC 0 PWL(0 1m 40m 1m)\nL1 x y 1m\nC1 y 0 1p\n.tran 0.01986927587747486 0.01986927587747486\n.end";
        let circuit = crate::parser::parse(deck).unwrap();
        let solver = Solver::new(&circuit).unwrap();
        let bias = solver.solve(Mode::Bias, &solver.initial()).unwrap();
        let mut control = StepControl::new();
        control.remaining = 100;
        let err = solver
            .advance(0., 0.01986927587747486, &bias, &mut control)
            .unwrap_err();
        assert!(err.contains("step budget"), "{err}");
        control.restart();
        assert_eq!(control.remaining, 0);
    }
}
