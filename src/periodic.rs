//! Forced periodic steady state by transient settling. Compare all MNA states
//! at successive equal-phase boundaries with repeated, verified forcing.
mod energy;
use crate::trace::{GearControl, GearDiagnostics, Integration};
use crate::{Analysis, Backend, C, Kind, MatrixInfo, Mode, Solver, StepControl};
pub use energy::Energy;
use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Request {
    netlist: String,
    #[serde(default)]
    integration: Integration,
    gear_control: Option<GearControl>,
    max_internal_step_s: Option<f64>,
    power: Option<energy::Ports>,
    period_s: f64,
    voltage: String,
    current: String,
    target_v: f64,
    voltage_tolerance_v: f64,
    current_tolerance_a: f64,
    max_ripple_v: Option<f64>,
    max_mean_error_v: Option<f64>,
    max_abs_current_a: Option<f64>,
    max_peak_v: Option<f64>,
    max_peak_current_a: Option<f64>,
}

#[derive(Serialize, Debug)]
pub struct Wave {
    pub time_s: Vec<f64>,
    pub voltage_v: Vec<f64>,
    pub current_a: Vec<f64>,
}
#[derive(Serialize, Debug)]
pub struct Metrics {
    pub mean_v: f64,
    pub ripple_v_pp: f64,
    pub mean_a: f64,
    pub rms_a: f64,
    pub peak_abs_a: f64,
    pub mean_error_v: f64,
}
#[derive(Serialize, Debug)]
pub struct Report {
    pub version: &'static str,
    pub format: &'static str,
    pub input_sha256: String,
    pub matrix: MatrixInfo,
    pub temperature_c: f64,
    pub voltage: String,
    pub current: String,
    pub period_s: f64,
    pub target_v: f64,
    pub status: &'static str,
    pub violations: Vec<&'static str>,
    pub cycles: usize,
    pub cycles_in_tolerance: usize,
    pub drift_detected: bool,
    pub sampling: &'static str,
    pub accepted_samples: usize,
    pub max_voltage_residual_v: f64,
    pub max_current_residual_a: f64,
    pub peak_v: f64,
    pub peak_current_a: f64,
    pub first_90_pct_s: Option<f64>,
    pub last_cycle: Wave,
    pub steady_state: Option<Metrics>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub power: Option<Energy>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub diagnostics: Option<GearDiagnostics>,
}

// The middle point of each accepted step is a solved half-step. Integrate
// at that point to avoid interpolating the incoming displacement current
// across a discontinuity at a source corner.
fn integral(x: &[f64], t: &[f64], square: bool, gear: bool) -> f64 {
    if gear {
        return x
            .windows(2)
            .zip(t.windows(2))
            .map(|(s, time)| {
                let mean = if square {
                    (s[0] * s[0] + s[1] * s[1]) * 0.5
                } else {
                    0.5 * (s[0] + s[1])
                };
                mean * (time[1] - time[0])
            })
            .sum::<f64>()
            / (t.last().unwrap() - t[0]);
    }
    (1..x.len())
        .step_by(2)
        .map(|k| {
            let sample = if square { x[k] * x[k] } else { x[k] };
            sample * (t[k + 1] - t[k - 1])
        })
        .sum::<f64>()
        / (t.last().unwrap() - t[0])
}

fn metrics(w: &Wave, target: f64, gear: bool) -> Result<Metrics, String> {
    let v = &w.voltage_v;
    let max = v.iter().copied().fold(f64::NEG_INFINITY, f64::max);
    let min = v.iter().copied().fold(f64::INFINITY, f64::min);
    let mean_v = integral(v, &w.time_s, false, gear);
    let mean_a = integral(&w.current_a, &w.time_s, false, gear);
    let rms_a = integral(&w.current_a, &w.time_s, true, gear).sqrt();
    let peak_abs_a = w.current_a.iter().map(|a| a.abs()).fold(0., f64::max);
    if ![
        mean_v,
        mean_a,
        rms_a,
        max - min,
        mean_v - target,
        peak_abs_a,
    ]
    .iter()
    .all(|v| v.is_finite())
    {
        return Err("periodic measurement overflow".into());
    }
    Ok(Metrics {
        mean_v,
        ripple_v_pp: max - min,
        mean_a,
        rms_a,
        peak_abs_a,
        mean_error_v: mean_v - target,
    })
}

fn integer(x: f64) -> bool {
    x.is_finite() && x.round() >= 1. && (x - x.round()).abs() <= 64. * f64::EPSILON * x
}

fn residual(solver: &Solver<'_>, a: &[C], b: &[C]) -> Result<(f64, f64), String> {
    let (mut v, mut i) = (0_f64, 0_f64);
    for (k, (x, y)) in a.iter().zip(b).enumerate() {
        let d = (x.re - y.re).abs();
        if !d.is_finite() {
            return Err("periodic state residual overflow".into());
        }
        if solver.current_unknown(k) {
            i = i.max(d)
        } else {
            v = v.max(d)
        }
    }
    Ok((v, i))
}

// A nearly constant slew can be tiny per cycle while many volts from
// equilibrium. For a local geometric tail, d[n] * r / (1-r) is the
// remaining excursion. Reject non-decaying monotone tails as well.
fn drifting(
    solver: &Solver<'_>,
    boundaries: &std::collections::VecDeque<Vec<C>>,
    r: &Request,
) -> bool {
    if boundaries.len() < 4 {
        return true;
    }
    (0..boundaries[0].len()).any(|k| {
        let current = solver.current_unknown(k);
        let tol = if current {
            r.current_tolerance_a
        } else {
            r.voltage_tolerance_v
        };
        let floor = if current { 1e-13 } else { 1e-10 };
        let end = boundaries.len() - 1;
        let last = boundaries[end][k].re;
        let delta = last - boundaries[end - 1][k].re;
        if delta.abs() <= floor + 64. * f64::EPSILON * last.abs() {
            return false;
        }
        let mut ratio = f64::INFINITY;
        let mut previous = delta;
        for j in (1..end).rev() {
            let slope = boundaries[j][k].re - boundaries[j - 1][k].re;
            if slope == 0. || slope.signum() != delta.signum() {
                return false;
            }
            ratio = ratio.min(previous / slope);
            previous = slope;
        }
        ratio >= 1. || delta.abs() * ratio > tol * (1. - ratio)
    })
}

pub fn solve(input: &str) -> Result<Report, String> {
    solve_with_backend(input, Backend::Auto)
}

pub fn solve_with_backend(input: &str, backend: Backend) -> Result<Report, String> {
    if input.len() > crate::study::MAX_REQUEST_BYTES {
        return Err("periodic request exceeds 6 MiB".into());
    }
    let r: Request =
        serde_json::from_str(input).map_err(|e| format!("invalid periodic request: {e}"))?;
    if !(r.period_s > 0.
        && r.voltage_tolerance_v > 0.
        && r.current_tolerance_a > 0.
        && r.target_v > 0.)
        || [
            r.max_ripple_v,
            r.max_mean_error_v,
            r.max_abs_current_a,
            r.max_peak_v,
            r.max_peak_current_a,
        ]
        .into_iter()
        .flatten()
        .any(|x| x < 0.)
    {
        return Err(
            "expected positive target, period and residual tolerances, nonnegative limits".into(),
        );
    }
    let c = crate::parse_deck(&r.netlist)?;
    let [Analysis::Tran { step, stop }] = c.analyses.as_slice() else {
        return Err("periodic requires exactly one .tran".into());
    };
    let (step, stop, p) = (*step, *stop, r.period_s);
    let n = stop / p;
    if !integer(n) || n.round() < 4. || step > p / 32. * (1. + 1e-12) || !integer(p / step) {
        return Err(
            "need at least 4 complete periods with an integer >=32 output steps per period".into(),
        );
    }
    let cycles = n.round() as usize;
    let solver = Solver::new(&c, backend)?;
    solver.check_returns(false)?;
    let time = crate::axis::times(&c, step, stop)?;
    if time.len() > crate::budget(&c) {
        return Err("periodic exceeds sample budget".into());
    }
    let v = c
        .nodes
        .iter()
        .position(|s| s.eq_ignore_ascii_case(&r.voltage) && !s.starts_with('@') && s != "0")
        .ok_or("unknown periodic voltage node")?;
    let i = c
        .elements
        .iter()
        .position(|e| e.name.eq_ignore_ascii_case(&r.current) && !e.name.starts_with('@'))
        .ok_or("unknown periodic current branch")?;
    let mut periodic_drive = false;
    let mut settled_after: f64 = 0.;
    for e in &c.elements {
        if matches!(e.kind, Kind::T { .. }) {
            return Err("periodic state comparison excludes delayed transmission lines".into());
        }
        let (Kind::V(s) | Kind::I(s)) = &e.kind else {
            continue;
        };
        if let Some(&last) = s.pwl.last() {
            settled_after = settled_after.max(last.0);
        }
        let drive = if let Some(w) = s.sine {
            if w.damping != 0. || !integer(p * w.hz) {
                return Err(format!(
                    "{} is not periodic at the specified period",
                    e.name
                ));
            }
            Some((w.delay, 1. / w.hz, w.amplitude != 0.))
        } else if let Some(w) = s.pulse {
            if !integer(p / w.period) {
                return Err(format!("{} has an incompatible PULSE period", e.name));
            }
            Some((w.delay, w.period, w.low != w.high))
        } else {
            None
        };
        if let Some((delay, source_period, active)) = drive {
            if step > source_period / 32. * (1. + 1e-12) {
                return Err("need at least 32 output steps per driven cycle".into());
            }
            settled_after = settled_after.max(delay);
            periodic_drive |= active;
        }
    }
    if !periodic_drive || settled_after > (cycles - 3) as f64 * p + 32. * f64::EPSILON * stop {
        return Err("periodic needs a repeating drive and three full periods after the last startup or load edge".into());
    }
    let gear = r.integration == Integration::Gear;
    if !gear && (r.gear_control.is_some() || r.max_internal_step_s.is_some()) {
        return Err("gear_control and max_internal_step_s require Gear".into());
    }
    if r.max_internal_step_s
        .is_some_and(|x| x <= 0. || !x.is_finite())
    {
        return Err("max_internal_step_s requires a positive finite step".into());
    }
    r.gear_control
        .as_ref()
        .unwrap_or(&GearControl::default())
        .validate(stop, r.max_internal_step_s)?;
    let mut meter = r
        .power
        .as_ref()
        .map(|ports| energy::Meter::new(&c, ports))
        .transpose()?;
    let mut control = StepControl::new();
    let mut state = solver.solve(Mode::Bias, &solver.initial())?;
    let mut boundaries = std::collections::VecDeque::from([state.clone()]);
    let (mut cycle, mut stable) = (0, 0);
    let (mut dv, mut di) = (0., 0.);
    let mut peak = state[v].re;
    let mut peak_current_a = solver.currents(Mode::Bias, &state)?[i].re.abs();
    let threshold = 0.9 * r.target_v;
    let mut first = (peak >= threshold).then_some(0.);
    let mut accepted_samples = 1;
    let (mut previous_t, mut previous_v) = (0., peak);
    let mut wave = Wave {
        time_s: vec![],
        voltage_v: vec![],
        current_a: vec![],
    };
    let mut observe = |t: f64, next: &[C], a: &[C], boundary: bool| -> Result<(), String> {
        if t == 0. {
            return Ok(());
        }
        {
            let time = t;
            let x = next;
            let u = x[v].re;
            if first.is_none() && u >= threshold {
                first = Some(
                    previous_t
                        + (time - previous_t) * ((threshold - previous_v) / (u - previous_v)),
                );
            }
            (previous_t, previous_v) = (time, u);
            accepted_samples += 1;
            peak = peak.max(u);
            peak_current_a = peak_current_a.max(a[i].re.abs());
            if cycle == cycles - 1 {
                if wave.time_s.len() >= crate::axis::MAX_POINTS {
                    return Err("periodic last cycle exceeds sample budget".into());
                }
                if let Some(m) = &mut meter {
                    m.add(t, next, a, gear, !gear && wave.time_s.len() % 2 == 1);
                }
                wave.time_s.push(time);
                wave.voltage_v.push(u);
                wave.current_a.push(a[i].re);
            }
        }
        if boundary && (t - (cycle + 1) as f64 * p).abs() <= 32. * f64::EPSILON * stop {
            (dv, di) = residual(&solver, boundaries.back().unwrap(), next)?;
            stable = if (cycle as f64) * p + 32. * f64::EPSILON * stop >= settled_after
                && dv <= r.voltage_tolerance_v
                && di <= r.current_tolerance_a
            {
                stable + 1
            } else {
                0
            };
            cycle += 1;
            if cycle == cycles - 1 {
                if let Some(m) = &mut meter {
                    m.add(t, next, a, gear, false);
                }
                wave.time_s.push(t);
                wave.voltage_v.push(next[v].re);
                wave.current_a.push(a[i].re);
            }
            if cycle as f64 * p <= settled_after {
                boundaries.clear();
            } else if boundaries.len() == 10 {
                boundaries.pop_front();
            }
            boundaries.push_back(next.to_vec());
        }
        Ok(())
    };
    let diagnostics = if gear {
        Some(solver.gear(
            &time,
            r.max_internal_step_s,
            r.gear_control.as_ref(),
            true,
            |t, x, a, end| observe(t, x, &a, end),
        )?)
    } else {
        for pair in time.windows(2) {
            let (t0, t) = (pair[0], pair[1]);
            let (next, _) = solver
                .advance_observed(t0, t, &state, &mut control, |time, x, a| {
                    observe(time, x, a, time == t)
                })
                .map_err(|e| format!("t={t} s: {e}"))?;
            state = next;
        }
        None
    };
    if boundaries.len() < 4
        || cycle != cycles
        || wave.time_s.len() < if gear { 33 } else { 65 }
        || (!gear && wave.time_s.len().is_multiple_of(2))
    {
        return Err("period boundary not resolved on the transient grid".into());
    }
    let drift_detected = drifting(&solver, &boundaries, &r);
    let (span_v, span_i) = residual(
        &solver,
        &boundaries[boundaries.len() - 4],
        boundaries.back().unwrap(),
    )?;
    let steady_state = (stable >= 3
        && !drift_detected
        && span_v <= r.voltage_tolerance_v
        && span_i <= r.current_tolerance_a)
        .then(|| metrics(&wave, r.target_v, gear))
        .transpose()?;
    let power = if steady_state.is_some() {
        meter.map(|m| m.finish(p)).transpose()?
    } else {
        None
    };
    let mut violations = Vec::new();
    if let Some(measurement) = &power {
        if measurement.efficiency.is_none() {
            violations.push("power_balance");
        } else if let Some(limit) = r.power.as_ref().and_then(|x| x.min_efficiency)
            && measurement.efficiency.is_some_and(|v| v < limit)
        {
            violations.push("efficiency");
        }
    }
    if r.max_peak_v.is_some_and(|limit| peak > limit) {
        violations.push("peak_voltage")
    }
    if r.max_peak_current_a
        .is_some_and(|limit| peak_current_a > limit)
    {
        violations.push("peak_current")
    }
    let status = if let Some(m) = &steady_state {
        if r.max_mean_error_v
            .is_some_and(|limit| m.mean_error_v.abs() > limit)
        {
            violations.push("mean_voltage")
        }
        if r.max_ripple_v.is_some_and(|limit| m.ripple_v_pp > limit) {
            violations.push("ripple")
        }
        if r.max_abs_current_a
            .is_some_and(|limit| m.peak_abs_a > limit)
        {
            violations.push("current")
        }
        if !violations.is_empty() {
            "out_of_spec"
        } else if r.max_mean_error_v.is_none()
            && r.max_abs_current_a.is_none()
            && r.max_ripple_v.is_none()
            && r.max_peak_v.is_none()
            && r.max_peak_current_a.is_none()
            && r.power.is_none()
        {
            "settled"
        } else {
            "within_limits"
        }
    } else if !violations.is_empty() {
        "out_of_spec"
    } else {
        "unsettled"
    };
    Ok(Report {
        version: env!("CARGO_PKG_VERSION"),
        format: "circuitcraft.periodic/1",
        input_sha256: format!("{:x}", Sha256::digest(input.as_bytes())),
        matrix: solver.matrix,
        temperature_c: c.temperature_c,
        voltage: c.nodes[v].clone(),
        current: c.elements[i].name.clone(),
        period_s: p,
        target_v: r.target_v,
        drift_detected,
        sampling: if gear {
            "accepted_gear_steps"
        } else {
            "accepted_half_steps"
        },
        power,
        diagnostics,
        accepted_samples,
        status,
        violations,
        cycles,
        cycles_in_tolerance: stable,
        max_voltage_residual_v: dv,
        max_current_residual_a: di,
        peak_v: peak,
        peak_current_a,
        first_90_pct_s: first,
        last_cycle: wave,
        steady_state,
    })
}
