use crate::circuit::{Circuit, Kind, Scale};

pub(crate) const MAX_POINTS: usize = 100_000;

fn check_count(count: f64) -> Result<(), String> {
    if !count.is_finite() || count > MAX_POINTS as f64 {
        return Err(format!("analysis exceeds {MAX_POINTS} points"));
    }
    Ok(())
}

pub(crate) fn sweep(start: f64, stop: f64, step: f64) -> Result<Vec<f64>, String> {
    sweep_bounded(start, stop, step, MAX_POINTS)
}

fn sweep_bounded(start: f64, stop: f64, step: f64, limit: usize) -> Result<Vec<f64>, String> {
    let intervals = (stop - start) / step;
    if step == 0.0 || intervals < 0.0 || (start != stop && start + step == start) {
        return Err("invalid sweep step or direction".into());
    }
    // Count the end point with the same tolerance used to snap it below.
    // For example, 0.0999999 / 1e-7 rounds just above 999_999.
    let tol = 16.0 * f64::EPSILON * intervals.max(1.0);
    if !intervals.is_finite() || intervals > limit as f64 - 1.0 + tol {
        return Err(format!("analysis exceeds {limit} points"));
    }
    let last = (intervals + tol).floor() as usize;
    Ok((0..=last)
        .map(|i| {
            if i != 0 && (i as f64 - intervals).abs() <= tol {
                stop
            } else {
                start + step * i as f64
            }
        })
        .collect())
}

pub(crate) fn frequencies(
    scale: Scale,
    count: usize,
    start: f64,
    stop: f64,
) -> Result<Vec<f64>, String> {
    if start <= 0.0 || stop < start || count == 0 {
        return Err("AC requires a positive count and 0 < start <= stop".into());
    }
    check_count(count as f64)?;
    if count == 1 && matches!(scale, Scale::Lin) || start == stop {
        return Ok(vec![start]);
    }
    match scale {
        Scale::Lin => {
            let step = (stop - start) / (count - 1) as f64;
            let mut axis: Vec<_> = (0..count).map(|i| start + step * i as f64).collect();
            axis[count - 1] = stop;
            Ok(axis)
        }
        Scale::Dec => {
            let n = count as f64;
            let span = (stop.log10() - start.log10()) * n;
            check_count(span + 1.0)?;
            let mut axis = Vec::new();
            for i in 0..=(span + 1e-9).floor() as usize {
                let f = if i == 0 {
                    start
                } else if (i as f64 - span).abs() < 1e-9 {
                    stop
                } else {
                    10f64.powf(start.log10() + i as f64 / n)
                };
                axis.push(f);
            }
            Ok(axis)
        }
    }
}

/// Noise integration must include the specified upper limit, even for a
/// fractional decade. Reject intervals too small to represent distinctly.
pub(crate) fn noise_frequencies(
    scale: Scale,
    count: usize,
    start: f64,
    stop: f64,
) -> Result<Vec<f64>, String> {
    let mut axis = frequencies(scale, count, start, stop)?;
    if axis.last() != Some(&stop) {
        if matches!(scale, Scale::Lin) {
            return Err(
                "noise integration with distinct limits needs at least two linear points".into(),
            );
        }
        check_count((axis.len() + 1) as f64)?;
        axis.push(stop);
    }
    if axis.windows(2).any(|f| f[1] <= f[0] || !f[1].is_finite()) {
        return Err("noise frequency points must be finite and strictly increasing".into());
    }
    Ok(axis)
}

pub(crate) fn times(circuit: &Circuit, step: f64, stop: f64) -> Result<Vec<f64>, String> {
    bounded_times(circuit, step, stop, MAX_POINTS)
}

pub(crate) fn bounded_times(
    circuit: &Circuit,
    step: f64,
    stop: f64,
    limit: usize,
) -> Result<Vec<f64>, String> {
    if step <= 0.0 || stop <= 0.0 {
        return Err("transient step and stop must be positive".into());
    }
    let mut axis = sweep_bounded(0.0, stop, step, limit)?;
    let mut edges = Vec::new();
    // Always land on source breakpoints, including ramps shorter than a time step.
    for e in &circuit.elements {
        if let Kind::V(s) | Kind::I(s) = &e.kind {
            s.corners(stop, &mut edges)?;
        }
    }
    // Resolve incident edges at the far port of each distinct line.
    // Reflections thereafter use the accepted dense history.
    let mut delays: Vec<_> = circuit
        .elements
        .iter()
        .filter_map(|e| match e.kind {
            Kind::T { delay, .. } => Some(delay),
            _ => None,
        })
        .collect();
    delays.sort_unstable_by(f64::total_cmp);
    delays.dedup();
    let corners = edges.len();
    for delay in delays {
        if stop / delay > 1_000_000. {
            return Err("transmission line exceeds integration budget".into());
        }
        if delay >= stop {
            continue;
        }
        if edges.len() + corners + 1 > 4 * MAX_POINTS {
            return Err("too many delayed breakpoints".into());
        }
        edges.push(delay);
        for k in 0..corners {
            let t = edges[k] + delay;
            if t < stop {
                edges.push(t)
            }
        }
    }
    axis.push(stop);
    if !edges.is_empty() {
        axis.extend(edges);
        axis.sort_unstable_by(f64::total_cmp);
    }
    axis.dedup_by(|a, b| (*a - *b).abs() <= 16.0 * f64::EPSILON * a.abs().max(b.abs()));
    *axis.last_mut().unwrap() = stop;
    if axis.len() > limit {
        return Err(format!("analysis exceeds {limit} points"));
    }
    Ok(axis)
}
