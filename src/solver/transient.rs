//! Independent internal time steps for each transient analysis.
//! The requested output times and the PWL corners remain hard boundaries.
use super::{C, GAMMA, History, Kind, Mode, Solver};
use std::sync::{
    Arc,
    atomic::{AtomicUsize, Ordering},
};

const REL_TOL: f64 = 1e-9;
const VOLT_TOL: f64 = 1e-10;
const AMP_TOL: f64 = 1e-13;
const MAX_TRIALS: usize = 2_000_000;
const STUDY_TRIALS: usize = 4_000_000;
// Feedback integrates tiny per-edge state errors across many cycles.
// Spend the tighter local tolerance only within continuous switch bands.
const SWITCH_ERROR_MULTIPLIER: f64 = 32.;

pub(crate) struct StepControl {
    suggested: f64,
    error_multiplier: f64,
    remaining: usize,
    shared: Option<Arc<AtomicUsize>>,
}

impl StepControl {
    pub fn restart(&mut self) {
        self.suggested = f64::INFINITY;
    }

    // The controller restarts at each analysis, but the remaining trial
    // budget is shared by nominal and all variants, including rejected steps.
    pub fn for_study(parallel: bool) -> Self {
        Self {
            remaining: STUDY_TRIALS,
            shared: parallel.then(|| Arc::new(AtomicUsize::new(STUDY_TRIALS))),
            ..Self::new()
        }
    }

    // Only the trial quota is shared. Each worker starts a new step history.
    pub fn worker(&self) -> Self {
        Self {
            suggested: f64::INFINITY,
            remaining: self.remaining,
            error_multiplier: self.error_multiplier,
            shared: self.shared.clone(),
        }
    }

    fn reserve(&mut self) -> Result<(), &'static str> {
        const ERROR: &str = "transient integration exceeded the internal step budget";
        if let Some(counter) = &self.shared {
            counter
                .fetch_update(Ordering::Relaxed, Ordering::Relaxed, |n| n.checked_sub(1))
                .map_err(|_| ERROR)?;
        } else {
            self.remaining = self.remaining.checked_sub(1).ok_or(ERROR)?;
        }
        Ok(())
    }

    pub(crate) fn verification() -> Self {
        Self {
            // Every output interval is bisected before adaptive subdivision.
            // Preserve the normal trial allowance per half, including retries.
            remaining: 2 * MAX_TRIALS,
            error_multiplier: 8.,
            ..Self::new()
        }
    }

    pub fn new() -> Self {
        Self {
            suggested: f64::INFINITY,
            remaining: MAX_TRIALS,
            error_multiplier: 1.,
            shared: None,
        }
    }
}

impl Solver<'_> {
    // At startup and at slope changes a very long implicit step can damp a
    // fast LC mode in *both* trial solutions before we even observe it.
    // Seed the controller using the smallest LC time scale. This is only
    // a starting guess: settled modes must not constrain the whole run.
    pub(super) fn step_limits(
        &self,
        t0: f64,
        t: f64,
        previous: &[C],
    ) -> Result<(f64, f64), String> {
        let mut min_l = f64::INFINITY;
        let mut min_c = self
            .capacitors
            .iter()
            .map(|cap| cap.farads)
            .fold(f64::INFINITY, f64::min);
        let mut limit = self
            .lines
            .iter()
            .map(|line| line.delay)
            .fold(t - t0, f64::min);
        let mut restart = t0 == 0.;
        for e in &self.circuit.elements {
            match &e.kind {
                Kind::Saturable(core) => min_l = min_l.min(core.l0 * core.floor),
                Kind::L(l) => min_l = min_l.min(*l),
                Kind::V(src) | Kind::I(src) => {
                    if let Some(s) = src.sine
                        && t > s.delay
                    {
                        limit = limit.min(1. / (32. * s.hz)).min(1. / (8. * s.damping));
                        restart |= t0 == s.delay;
                    }
                    if let Some(p) = src.pulse
                        && p.value(t0) != p.value(t)
                    {
                        limit = limit.min((t - t0) / 8.);
                        // Pulse corners are in the report axis. Preserve
                        // the edge sampling cap but reseed the LC estimate
                        // only when leaving a plateau, not at each sample
                        // along the same linear segment.
                        restart |= p.value(t0) == p.low || p.value(t0) == p.high;
                    }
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
        if restart && min_l.is_finite() {
            for charge in &self.charges {
                let c = charge.seed_capacitance(previous)?;
                if c > 0. {
                    min_c = min_c.min(c);
                }
            }
            Ok((limit.min(min_l.sqrt() * min_c.sqrt()), limit))
        } else {
            Ok((limit, limit))
        }
    }

    // Only the initial DC/PWL discontinuity produces an ideal current
    // impulse. Ordinary PWL corners are hard boundaries of both trials.
    fn initial_jump(&self, t: f64) -> bool {
        t == 0.
            && self.circuit.elements.iter().any(|e| match &e.kind {
                Kind::Initial(_) => true,
                Kind::V(s) | Kind::I(s) => s.has_waveform() && s.initial_value() != s.dc,
                _ => false,
            })
    }

    pub(super) fn state_error(
        &self,
        coarse: &[C],
        fine: &[C],
        dt: f64,
        check_current: bool,
    ) -> Result<(f64, usize, f64, f64), String> {
        let mut worst = (0.0_f64, 0, 0., 0.);
        let mut compare = |index: usize, a: f64, b: f64, floor: f64, relative: f64| {
            let ratio = (a - b).abs() / (floor + relative * a.abs().max(b.abs()));
            let error = if ratio.is_finite() {
                ratio
            } else {
                f64::INFINITY
            };
            if error > worst.0 {
                worst = (error, index, a, b)
            }
        };
        for cap in &self.capacitors {
            compare(
                cap.branch,
                cap.voltage(coarse).re,
                cap.voltage(fine).re,
                VOLT_TOL,
                REL_TOL,
            );
            if check_current && self.has_sine {
                // A directly driven capacitor can match voltage exactly even
                // if its differentiated current is not yet resolved.
                let scale = cap.farads * (fine[cap.p].re.abs() + fine[cap.n].re.abs());
                let roundoff = 128. * f64::EPSILON * scale / dt;
                compare(
                    cap.branch,
                    coarse[cap.branch].re,
                    fine[cap.branch].re,
                    1e-10 + roundoff,
                    1e-5,
                );
            }
        }
        for charge in &self.charges {
            let (v, u) = charge.voltages(coarse);
            let (vf, uf) = charge.voltages(fine);
            compare(charge.branch, v, vf, VOLT_TOL, REL_TOL);
            compare(charge.branch, u, uf, VOLT_TOL, REL_TOL);
            // An ideal voltage source pins both trials to the same V even
            // when dQ/dt is poorly resolved. Compare the two endpoint rates.
            // Differencing Q amplifies roundoff by 1/h for tiny final steps.
            if check_current {
                let k = charge.branch;
                let [q, dv, du] = charge.tangent(fine)?;
                let scale = q.abs() + (dv * vf).abs() + (du * uf).abs();
                let roundoff = 128. * f64::EPSILON * scale / dt;
                compare(k, coarse[k].re, fine[k].re, 1e-10 + roundoff, 1e-5);
            }
        }
        for (element, &branch) in self.circuit.elements.iter().zip(&self.branches) {
            let (a, b, floor) = match element.kind {
                Kind::A { .. } => (coarse[branch + 1].re, fine[branch + 1].re, VOLT_TOL),
                Kind::L(_) | Kind::Saturable(_) => (coarse[branch].re, fine[branch].re, AMP_TOL),
                _ => continue,
            };
            compare(branch, a, b, floor, REL_TOL);
        }
        Ok(worst)
    }

    // Both implicit trials can sample only the plateaus of a smooth switch.
    // A small state error then says nothing about the area under the edge.
    // Bound motion through each transition on *both* accepted half-steps.
    fn switch_step(&self, start: &[C], mid: &[C], end: &[C]) -> (bool, bool) {
        let mut unresolved = false;
        let mut transitioning = false;
        for e in &self.nonlinear {
            let Kind::S { plus, minus, model } = e.kind else {
                continue;
            };
            let lo = model.on.min(model.off);
            let hi = model.on.max(model.off);
            if hi == lo || model.ron == model.roff {
                continue;
            }
            let gate = |x: &[C]| x[plus].re - x[minus].re;
            let crosses =
                |a: f64, b: f64| a.min(b) < hi && a.max(b) > lo && (a - b).abs() > (hi - lo) / 8.;
            let (a, b, c) = (gate(start), gate(mid), gate(end));
            unresolved |= crosses(a, b) || crosses(b, c);
            // Extra accuracy for continuously varying control in the band.
            // A discontinuous jump across the entire band is not smooth.
            let (low, high) = (a.min(b).min(c), a.max(b).max(c));
            transitioning |= low < hi && high > lo && high - low <= hi - lo;
        }
        (unresolved, transitioning)
    }

    /// Shared trajectory for full reports, probe captures and spectra.
    pub(crate) fn transient(
        &self,
        times: &[f64],
        control: &mut StepControl,
        mut capture: impl FnMut(&[C], Vec<C>),
    ) -> Result<(), String> {
        let mut x = self
            .solve(Mode::Bias, &self.initial())
            .map_err(|e| format!("operating point: {e}"))?;
        capture(&x, self.currents(Mode::Bias, &x)?);
        control.restart();
        for pair in times.windows(2) {
            let (next, currents) = self
                .advance(pair[0], pair[1], &x, control)
                .map_err(|e| format!("t={} s: {e}", pair[1]))?;
            capture(&next, currents);
            x = next;
        }
        Ok(())
    }

    pub fn advance(
        &self,
        t0: f64,
        t: f64,
        previous: &[C],
        control: &mut StepControl,
    ) -> Result<(Vec<C>, Vec<C>), String> {
        self.advance_observed(t0, t, previous, control, |_, _, _| Ok(()))
    }

    /// Observers see both accepted half-steps, never a rejected trial or a
    /// Newton iterate. This avoids measuring peaks only on the output grid.
    pub fn advance_observed(
        &self,
        t0: f64,
        t: f64,
        previous: &[C],
        control: &mut StepControl,
        mut observe: impl FnMut(f64, &[C], &[C]) -> Result<(), String>,
    ) -> Result<(Vec<C>, Vec<C>), String> {
        if t0 == 0. {
            for line in &self.lines {
                line.start(previous)?;
            }
        }
        let (first, limit) = self.step_limits(t0, t, previous)?;
        control.suggested = control.suggested.min(first);
        let mut retries = 0;
        let mut diagnostic = None;
        let mut last_retry = String::new();
        let mut euler = false;
        let mut now = t0;
        let mut state = previous.to_vec();
        loop {
            control.reserve()?;
            let h = control.suggested.min(limit);
            // Snap roundoff-sized remainders to the requested boundary.
            let remaining = t - now;
            let end = if remaining - h <= 8.0 * f64::EPSILON * t {
                t
            } else if remaining < 1.5 * h {
                // Do not strand a tiny step at the output boundary. Taking
                // dQ/dt over a sliver of the prior step can lose all useful
                // current precision even though the voltage is resolved.
                now + 0.5 * remaining
            } else {
                now + h
            };
            let dt = end - now;
            let half = now + 0.5 * dt;
            if !(now < half && half < end) {
                let detail = if retries > 0 {
                    format!(
                        ", Newton iteration failed after {retries} step reductions: {last_retry}"
                    )
                } else if let Some((err, k, a, b)) = diagnostic {
                    format!(
                        ", last rejected state at {} (coarse {a:e}, refined {b:e}, normalized error {err:e})",
                        self.labels[k]
                    )
                } else {
                    String::new()
                };
                return Err(format!(
                    "transient integration reached time resolution at {now} s{detail}"
                ));
            }

            // Step doubling. Never feed rejected trials back into the history.
            // Keep the two-half-step state without extrapolating nonlinear values.
            let trial = || -> Result<_, String> {
                let (coarse, _) = self.integrate(now, end, &state, euler)?;
                let (mid, mid_currents) = self.integrate(now, half, &state, euler)?;
                let (fine, currents) = self.integrate(half, end, &mid, euler)?;
                Ok((coarse, mid, mid_currents, fine, currents))
            };
            let (coarse, mid, mid_currents, fine, currents) = match trial() {
                Ok(result) => result,
                Err(err) if err.starts_with("Newton iteration did not converge") && retries < 8 => {
                    // At a hard switch, the trapezoidal stage may have no
                    // consistent solution on its extrapolated branch. Retry
                    // with an L-stable first-order pair at the same step
                    // before reducing h. Both trials must still converge
                    // and satisfy the full local error test.
                    last_retry = err;
                    if euler {
                        control.suggested = dt * 0.25;
                        retries += 1;
                    } else {
                        euler = true;
                    }
                    continue;
                }
                Err(err) => return Err(format!("{err} at internal t={now} s, step={dt} s")),
            };
            // The connected network can redistribute current abruptly at a
            // threshold. Still check all state voltages and inductor currents.
            let initial_jump = self.initial_jump(now);
            // A reported endpoint needs a full, smooth final half-step:
            // averaging dQ/dt across a late switch would miss most of it.
            // At the threshold itself retain the incoming derivative.
            if end == t
                && !initial_jump
                && self
                    .charges
                    .iter()
                    .any(|q| q.switched(&mid, &fine, VOLT_TOL))
            {
                control.suggested = dt / 2.;
                continue;
            }
            let smooth = !initial_jump
                && !self
                    .charges
                    .iter()
                    .any(|q| q.switched(&state, &mid, 0.) || q.switched(&mid, &fine, 0.));
            let estimate = self.state_error(&coarse, &fine, dt, smooth)?;
            let (unresolved, transitioning) = self.switch_step(&state, &mid, &fine);
            let error = estimate.0
                * control.error_multiplier
                * if transitioning {
                    SWITCH_ERROR_MULTIPLIER
                } else {
                    1.
                };
            diagnostic = (error > 1.).then_some((error, estimate.1, estimate.2, estimate.3));
            let factor = (0.9 / if euler { error.sqrt() } else { error.cbrt() }).clamp(0.1, 4.0);
            control.suggested = dt * factor;
            if error > 1.0 {
                continue;
            }
            // An ideal jump (e.g. IF) cannot be resolved by subdividing
            // indefinitely. Bound only this additional edge search. The
            // ordinary error, Newton and charge tests above remain mandatory.
            let edge_floor = (limit / 4096.).max(128. * f64::EPSILON * t);
            if dt > edge_floor && unresolved {
                control.suggested = dt / 2.;
                continue;
            }
            observe(half, &mid, &mid_currents)?;
            observe(end, &fine, &currents)?;
            for line in &self.lines {
                line.push(half, &mid, self.lines.len())?;
                line.push(end, &fine, self.lines.len())?;
            }
            if end == t {
                return Ok((fine, currents));
            }
            euler = false;
            retries = 0;
            now = end;
            state = fine;
        }
    }

    fn integrate(
        &self,
        t0: f64,
        t: f64,
        previous: &[C],
        euler: bool,
    ) -> Result<(Vec<C>, Vec<C>), String> {
        let step = t - t0;
        let finish = |mode, seed: &[C]| {
            let stage = if matches!(mode, Mode::Time(_, History::Euler { .. })) {
                "Euler"
            } else {
                "BDF2"
            };
            let next = self
                .solve(mode, seed)
                .map_err(|e| format!("{e} [{stage} t={t:e}]"))?;
            let currents = self.currents(mode, &next)?;
            Ok((next, currents))
        };
        // Explicit DC different from PWL(0) is an ideal step. Start it with
        // backward Euler so a fictitious half-rise is not introduced.
        if euler || self.initial_jump(t0) {
            return finish(Mode::Time(t, History::Euler { step, previous }), previous);
        }
        let mid = t0 + GAMMA * step;
        let stage = self
            .solve(
                Mode::Time(mid, History::Trapezoid { step, previous }),
                previous,
            )
            .map_err(|e| format!("{e} [TR t={mid:e}]"))?;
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
    fn verification_bisects_intervals_without_resetting_the_trial_budget() {
        let mut refined = StepControl::verification();
        let primary = StepControl::new();
        assert_eq!(refined.remaining, 2 * primary.remaining);
        assert_eq!(refined.error_multiplier, 8.);
        refined.reserve().unwrap();
        refined.restart();
        assert_eq!(refined.remaining, 2 * MAX_TRIALS - 1);
        refined.remaining = 0;
        refined.restart();
        assert!(refined.reserve().is_err());
    }

    #[test]
    fn parallel_variants_share_the_nominal_trial_budget() {
        let mut control = StepControl::for_study(true);
        control.shared.as_ref().unwrap().store(3, Ordering::Relaxed);
        control.reserve().unwrap();
        let (mut a, mut b) = (control.worker(), control.worker());
        a.reserve().unwrap();
        b.reserve().unwrap();
        b.restart();
        assert!(a.reserve().is_err() && b.reserve().is_err() && control.reserve().is_err());
    }

    #[test]
    fn sparse_fast_lc_must_not_silently_settle() {
        // 200001 half cycles. The true endpoint is 2 mV. Both coarse and
        // refined L-stable steps used to erase the oscillation and report 1 mV.
        let deck = "LC\nVs x 0 DC 0 PWL(0 1m 40m 1m)\nL1 x y 1m\nC1 y 0 1p\n.tran 0.01986927587747486 0.01986927587747486\n.end";
        let circuit = crate::parser::parse(deck).unwrap();
        let solver = Solver::new(&circuit, crate::Backend::Auto).unwrap();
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
