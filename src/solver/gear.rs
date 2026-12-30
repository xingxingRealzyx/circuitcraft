//! Adaptive BDF1/BDF2 for stiff switching transients.
use super::{C, History, Kind, Mode, Solver};
use crate::trace::GearDiagnostics;

// A divided-difference estimate of local truncation error. The units of
// the floor follow the state (V, C, A). Match the engineering transient
// profile with RELTOL 1e-3 and a truncation factor of seven.
const TRUNCATION_FACTOR: f64 = 7.;
const RELTOL: f64 = 1e-3;
const MAX_TRIALS: usize = 6_000_000;
impl Solver<'_> {
    fn crossing(&self, a: &[C], b: &[C]) -> Option<f64> {
        let expr = self.behaviors.iter().filter_map(|e| {
            let Kind::Behavior { expr, .. } = &e.kind else {
                return None;
            };
            expr.crossing(a, b)
        });
        let switches = self.nonlinear.iter().filter_map(|e| {
            let Kind::S { plus, minus, model } = e.kind else {
                return None;
            };
            if model.on != model.off {
                return None;
            }
            let x = a[plus].re - a[minus].re - model.on;
            let y = b[plus].re - b[minus].re - model.on;
            if x == y || (x != 0. && y != 0. && x.is_sign_positive() == y.is_sign_positive()) {
                return None;
            }
            Some(x / (x - y))
        });
        expr.chain(switches)
            .filter(|f| (0. ..=1.).contains(f))
            // A departure from the threshold still restarts the order.
            // Do not let it hide a later interior crossing.
            .min_by(|a, b| (*a == 0.).cmp(&(*b == 0.)).then(a.total_cmp(b)))
    }
    pub(crate) fn gear(
        &self,
        times: &[f64],
        max_step: Option<f64>,
        mut capture: impl FnMut(&[C], Vec<C>),
    ) -> Result<GearDiagnostics, String> {
        let mut stats = GearDiagnostics {
            smallest_step_s: f64::INFINITY,
            ..Default::default()
        };
        let mut x = self.solve(Mode::Bias, &self.initial())?;
        capture(&x, self.currents(Mode::Bias, &x)?);
        for line in &self.lines {
            line.start(&x)?;
        }
        let mut old = x.clone();
        let mut older = x.clone();
        let mut last = 0.;
        let mut prev = 0.;
        let mut t = 0.;
        if times.len() < 2 {
            return Err("empty Gear time axis".into());
        }
        let mut dt = times[1].min(1e-12).min(times[1] / 16.);
        if dt <= 0. {
            return Err("Gear requires a resolvable positive time axis".into());
        }

        let mut failed = 0;
        let mut restart = true;
        for &stop in &times[1..] {
            let (initial, limit) = self.step_limits(t, stop, &x)?;
            // A tiny junction derivative at a PWL corner can put the
            // heuristic LC seed below one ulp of the elapsed time. Round
            // that *guess* up to the next representable instant. Never
            // enlarge a user cap, a line delay, or a rejected step.
            let tick = t.next_up() - t;
            dt = dt.min(initial.max(tick));
            while t < stop {
                stats.trials += 1;
                if stats.trials > MAX_TRIALS {
                    return Err(format!("Gear integration budget exceeded at t={t:e}"));
                }
                let remaining = stop - t;
                let try_h = dt.min(limit).min(max_step.unwrap_or(f64::INFINITY));
                let end = if remaining <= try_h + 8. * f64::EPSILON * stop {
                    stop
                } else if remaining < 1.35 * try_h {
                    t + remaining * 0.5
                } else {
                    t + try_h
                };
                let h = end - t;
                if h <= 0. {
                    return Err(format!(
                        "Gear unresolved step at {t:e}, requested {try_h:e}, resolution {tick:e}"
                    ));
                }
                let ratio = if restart || last == 0. || h > 2.4 * last {
                    0.
                } else {
                    h / last
                };
                let mode = Mode::Time(
                    end,
                    History::Gear {
                        step: h,
                        previous: &x,
                        older: &old,
                        ratio,
                    },
                );
                let trial = || {
                    let next = self.solve(mode, &x)?;
                    // The first accepted state has no previous divided
                    // differences. Check it with two trial half steps from
                    // the same DC point before committing any line history.
                    if last == 0. {
                        let half = |end, previous| {
                            self.solve(
                                Mode::Time(
                                    end,
                                    History::Gear {
                                        step: h * 0.5,
                                        previous,
                                        older: previous,
                                        ratio: 0.,
                                    },
                                ),
                                previous,
                            )
                        };
                        let mid = half(t + h * 0.5, &x)?;
                        let fine = half(end, &mid)?;
                        // 1e4 times the strict TR tolerances gives 1e-6 V,
                        // 1e-9 A, and 1e-5 relative for the initial step.
                        if self.state_error(&next, &fine, h, false)?.0 > 1e4 {
                            return Ok(None);
                        }
                    }
                    Ok::<_, String>(Some(next))
                };
                let next = match trial() {
                    Ok(None) => {
                        stats.error_rejections += 1;
                        dt = h * 0.25;
                        continue;
                    }
                    Ok(Some(y)) => y,
                    Err(e)
                        if failed < 12
                            && h > 64. * f64::EPSILON * stop
                            && e.starts_with("Newton iteration did not converge") =>
                    {
                        stats.newton_retries += 1;
                        stats.last_newton_retry = Some(format!("t={t:e}, step={h:e}: {e}"));
                        dt = h * 0.25;
                        restart = true;
                        failed += 1;
                        continue;
                    }
                    Err(e) if e.starts_with("Newton iteration did not converge") => {
                        // The accepted states, source time and line buffers are
                        // still frozen. Replay only a terminal failure and keep
                        // model bodies and the full state out of the report.
                        let mut rows = Vec::new();
                        let outcome =
                            match self.iterate(mode, &x, super::BiasAssist::OFF, Some(&mut rows)) {
                                Ok(_) => "full step converged on replay".into(),
                                Err(reason) if reason == e => "failure reproduced".into(),
                                Err(reason) => format!("different failure: {reason}"),
                            };
                        return Err(format!(
                            "Gear t={t:e} step={h:e} ratio={ratio:e}: {e}; replay ({outcome}): {}",
                            rows.join(" | ")
                        ));
                    }
                    Err(e) => return Err(format!("Gear t={t:e} step={h:e}: {e}")),
                };
                // Only accepted states may change integration or line history.
                // Re-evaluate the MNA system at an interpolated crossing.
                let event = self.crossing(&x, &next);
                if let Some(f) = event
                    && h > 1e-12
                    && f > 0.005
                    && f < 0.995
                {
                    stats.event_splits += 1;
                    dt = h * f;
                    continue;
                }
                let mut error = 0f64;
                let mut worst = 0;
                if last > 0. {
                    let mut check = |_k: usize, v: f64, a: f64, b: f64, c: f64, tol: f64| {
                        let diff = v - a;
                        let slope = (a - b) / last;
                        let raw = if ratio == 0. || prev == 0. {
                            (diff - h * slope) * h / (h + last)
                        } else {
                            let div = (slope - (b - c) / prev) / (last + prev);
                            (diff - h * slope - h * (h + last) * div) * h * (h + last)
                                / ((2. * h + last) * (h + last + prev))
                        };
                        let test = raw.abs()
                            / (TRUNCATION_FACTOR
                                * (tol + RELTOL * v.abs().max(a.abs()).max((a - b).abs())));
                        if !test.is_finite() {
                            error = f64::INFINITY;
                            worst = _k;
                        } else if test > error {
                            error = test;
                            worst = _k;
                        }
                    };
                    for c in &self.capacitors {
                        check(
                            c.branch,
                            c.voltage(&next).re,
                            c.voltage(&x).re,
                            c.voltage(&old).re,
                            c.voltage(&older).re,
                            1e-6,
                        );
                    }
                    for c in &self.charges {
                        check(
                            c.branch,
                            c.tangent(&next)?[0],
                            c.tangent(&x)?[0],
                            c.tangent(&old)?[0],
                            c.tangent(&older)?[0],
                            1e-14,
                        );
                    }
                    for (e, &k) in self.circuit.elements.iter().zip(&self.branches) {
                        let (i, tol) = match e.kind {
                            Kind::L(_) | Kind::Saturable(_) => (k, 1e-9),
                            Kind::A { .. } => (k + 1, 1e-6),
                            _ => continue,
                        };
                        check(i, next[i].re, x[i].re, old[i].re, older[i].re, tol);
                    }
                }

                let factor = (0.9
                    / if ratio > 0. {
                        error.cbrt()
                    } else {
                        error.sqrt()
                    })
                .clamp(0.15, 2.);
                dt = h * factor;
                if error > 1. {
                    if t + dt <= t {
                        return Err(format!(
                            "Gear time resolution at {t:e}, state {}, normalized error {error:e}",
                            self.labels[worst]
                        ));
                    }
                    stats.error_rejections += 1;
                    continue;
                }
                stats.accepted += 1;
                stats.first_order_steps += usize::from(ratio == 0.);
                stats.smallest_step_s = stats.smallest_step_s.min(h);
                stats.largest_step_s = stats.largest_step_s.max(h);
                stats.max_scaled_error = stats.max_scaled_error.max(error);
                failed = 0;
                for line in &self.lines {
                    line.push(end, &next, self.lines.len())?;
                }
                if end == stop {
                    capture(&next, self.currents(mode, &next)?);
                }
                older = old;
                old = x;
                x = next;
                t = end;
                prev = last;
                last = h;
                restart = event.is_some();
            }
        }
        stats.symbolic_reuses = self.reuse.1.get();
        Ok(stats)
    }
}
