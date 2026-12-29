use crate::circuit::{Circuit, Kind, Scale};

pub(crate) const MAX_POINTS: usize = 100_000;

fn check_count(count: f64) -> Result<(), String> {
    if !count.is_finite() || count > MAX_POINTS as f64 {
        return Err(format!("analysis exceeds {MAX_POINTS} points"));
    }
    Ok(())
}

pub(crate) fn sweep(start: f64, stop: f64, step: f64) -> Result<Vec<f64>, String> {
    let intervals = (stop - start) / step;
    if step == 0.0 || intervals < 0.0 || (start != stop && start + step == start) {
        return Err("invalid sweep step or direction".into());
    }
    check_count(intervals + 1.0)?;
    let tol = 16.0 * f64::EPSILON * intervals.max(1.0);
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
    if step <= 0.0 || stop <= 0.0 {
        return Err("transient step and stop must be positive".into());
    }
    let mut axis = sweep(0.0, stop, step)?;
    axis.push(stop);
    let base = axis.len();
    // Always land on source breakpoints, including ramps shorter than a time step.
    for e in &circuit.elements {
        if let Kind::V(s) | Kind::I(s) = &e.kind {
            s.corners(stop, &mut axis)?;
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
    let corners = axis.len();
    for delay in delays {
        if stop / delay > 1_000_000. {
            return Err("transmission line exceeds integration budget".into());
        }
        if delay >= stop {
            continue;
        }
        if axis.len() + corners - base + 1 > 4 * MAX_POINTS {
            return Err("too many delayed breakpoints".into());
        }
        axis.push(delay);
        for k in base..corners {
            let t = axis[k] + delay;
            if t < stop {
                axis.push(t)
            }
        }
    }
    axis.sort_unstable_by(f64::total_cmp);
    axis.dedup_by(|a, b| (*a - *b).abs() <= 16.0 * f64::EPSILON * a.abs().max(b.abs()));
    *axis.last_mut().unwrap() = stop;
    check_count(axis.len() as f64)?;
    Ok(axis)
}
