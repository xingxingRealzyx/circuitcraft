//! Adaptive BDF1/BDF2 for stiff switching transients.
use super::{C, History, Kind, Mode, Solver};
use crate::trace::{GearControl, GearDiagnostics};

// A divided-difference estimate of local truncation error. The units of
// the floor follow the state (V, C, A). Match the engineering transient
// profile with RELTOL 1e-3 and a truncation factor of seven.
const TRUNCATION_FACTOR: f64 = 7.;
const MAX_TRIALS: usize = 6_000_000;
impl Solver<'_> {
    fn crossing(&self, a: &[C], b: &[C], affine: bool) -> Option<f64> {
        let expr = self.behaviors.iter().filter_map(|e| {
            let Kind::Behavior { expr, .. } = &e.kind else {
                return None;
            };
            expr.bind(&self.branches).crossing(a, b, affine)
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
        control: Option<&GearControl>,
        internal: bool,
        mut capture: impl FnMut(f64, &[C], Vec<C>, bool) -> Result<(), String>,
    ) -> Result<GearDiagnostics, String> {
        let default_control = GearControl::default();
        let cfg = control.unwrap_or(&default_control);
        let mut window = 0;
        let mut stats = GearDiagnostics {
            window_steps: vec![0; cfg.windows.len()],
            smallest_step_s: f64::INFINITY,
            ..Default::default()
        };
        let mut x = self.solve(Mode::Bias, &self.initial())?;
        capture(0., &x, self.currents(Mode::Bias, &x)?, true)?;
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

        // Line delay histories and per-step exports require strictly
        // increasing absolute f64 times. Keep their exact failure mode.
        let allow_local = !internal && self.lines.is_empty();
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
            let mut tail = 0.;
            let mut micro_count = 0;
            while t < stop {
                stats.trials += 1;
                if stats.trials > MAX_TRIALS {
                    return Err(format!("Gear integration budget exceeded at t={t:e}"));
                }
                while cfg.windows.get(window).is_some_and(|w| t >= w.end_s) {
                    window += 1;
                }
                // Keep a continuous history on both sides of an internal
                // refinement boundary. Capture only on the requested grid.
                let mut boundary = stop;
                let mut local = f64::INFINITY;
                if let Some(w) = cfg.windows.get(window) {
                    if t < w.start_s {
                        boundary = boundary.min(w.start_s);
                    } else {
                        boundary = boundary.min(w.end_s);
                        local = w.max_step_s;
                    }
                }
                let try_h = dt
                    .min(limit)
                    .min(local)
                    .min(max_step.unwrap_or(f64::INFINITY));
                let (end, h, new_tail) = local_step(t, tail, boundary, try_h, allow_local)?;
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
                    // A sharp decrease in h near a switching edge can
                    // leave a huge previous slope in the BDF2 history.
                    // Retry *at the same step* with BDF1 and recompute
                    // the LTE. No accepted history or sample is changed.
                    Err(e)
                        if allow_local
                            && ratio > 0.
                            && h < 128. * (t.next_up() - t)
                            && e.starts_with("Newton iteration did not converge") =>
                    {
                        stats.newton_retries += 1;
                        stats.last_newton_retry = Some(format!("t={t:e}, step={h:e}: {e}"));
                        dt = h;
                        restart = true;
                        continue;
                    }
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
                let event = self.crossing(&x, &next, cfg.affine_events);
                if let Some(f) = event
                    && h > cfg.event_tolerance_s
                    && (if cfg.event_tolerance_s < 1e-12 || cfg.affine_events {
                        h * f > cfg.event_tolerance_s && h * (1. - f) > cfg.event_tolerance_s
                    } else {
                        f > 0.005 && f < 0.995
                    })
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
                                * (tol
                                    + cfg.relative_tolerance
                                        * v.abs().max(a.abs()).max((a - b).abs())));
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
                    if !allow_local && t + dt <= t {
                        return Err(format!(
                            "Gear time resolution at {t:e}, state {}, normalized error {error:e}",
                            self.labels[worst]
                        ));
                    }
                    stats.error_rejections += 1;
                    continue;
                }
                if local.is_finite() {
                    stats.window_steps[window] += 1;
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
                if internal || end == stop {
                    capture(end, &next, self.currents(mode, &next)?, end == stop)?;
                }
                older = old;
                old = x;
                x = next;
                if end == t {
                    micro_count += 1;
                    if micro_count > 256 {
                        return Err(format!("Gear local time resolution at {t:e} h={h:e}."));
                    }
                } else {
                    micro_count = 0;
                }
                t = end;
                tail = new_tail;
                prev = last;
                last = h;
                restart = event.is_some();
            }
        }
        stats.symbolic_reuses = self.reuse.1.get();
        Ok(stats)
    }
}

// Track the sub-ulp remainder of accepted steps during a fast edge at
// a late absolute time. t remains the representable lower bound used by
// independent sources. The integrator uses the full elapsed h. Never
// round up into the next source, window or output boundary early.
// Rejected trials leave both pieces of the clock untouched.
fn local_step(
    t: f64,
    tail: f64,
    boundary: f64,
    try_h: f64,
    enabled: bool,
) -> Result<(f64, f64, f64), String> {
    let remaining = (boundary - t) - tail;
    let ulp = t.next_up() - t;
    let micro = (try_h < 128. * ulp || tail != 0.) && enabled;
    let (end, h, new_tail) = if micro {
        let h = if remaining <= try_h {
            remaining
        } else if remaining < 1.35 * try_h {
            remaining * 0.5
        } else {
            try_h
        };
        let total = tail + h;
        if tail >= total {
            return Err(format!("Gear time resolution exhausted at {t:e}"));
        }
        if h == remaining {
            (boundary, h, 0.)
        } else {
            let round = t + total;
            let end = if round >= boundary || round - t > total {
                round.next_down()
            } else {
                round
            };
            (end, h, total - (end - t))
        }
    } else {
        let end = if remaining <= try_h + 8. * f64::EPSILON * boundary {
            boundary
        } else if remaining < 1.35 * try_h {
            t + remaining * 0.5
        } else {
            t + try_h
        };
        (end, end - t, 0.)
    };
    Ok((end, h, new_tail))
}

#[cfg(test)]
mod tests {
    use super::local_step;

    #[test]
    fn fractional_steps_land_on_the_boundary_once_and_respect_the_cap() {
        let start = 1_f64;
        let boundary = start.next_up();
        let quarter = (boundary - start) * 0.25;
        let mut now = start;
        let mut tail = 0.;
        for i in 1..=4 {
            let (end, h, next_tail) = local_step(now, tail, boundary, quarter, true).unwrap();
            assert_eq!(h, quarter);
            assert_eq!(end, if i == 4 { boundary } else { start });
            assert_eq!(end - start + next_tail, quarter * i as f64);
            now = end;
            tail = next_tail;
        }
        assert_eq!(tail, 0.);
        // Saturating even the local time representation is a hard error.
        assert!(local_step(start, quarter, boundary, 1e-40, true).is_err());
    }
}
