use crate::circuit::{Circuit, Kind, Scale};

pub(crate) const MAX_POINTS: usize = 100_000;

fn check_count(count: f64) -> Result<(), String> {
    if !count.is_finite() || count > MAX_POINTS as f64 {
        return Err(format!("analysis exceeds {MAX_POINTS} points"));
    }
    Ok(())
}

// Validate generated coordinates, including singleton axes. The first
// increment can be representable even when rounding later samples collides.
fn monotone(axis: &[f64], descending: bool, name: &str) -> Result<(), String> {
    if axis.iter().any(|v| !v.is_finite())
        || axis.windows(2).any(|w| {
            if descending {
                w[0] <= w[1]
            } else {
                w[0] >= w[1]
            }
        })
    {
        let order = if descending {
            "decreasing"
        } else {
            "increasing"
        };
        return Err(format!("{name} points must be finite and strictly {order}"));
    }
    Ok(())
}

pub(crate) fn sweep(start: f64, stop: f64, step: f64) -> Result<Vec<f64>, String> {
    sweep_bounded(start, stop, step, MAX_POINTS)
}

fn sweep_bounded(start: f64, stop: f64, step: f64, limit: usize) -> Result<Vec<f64>, String> {
    let intervals = (stop - start) / step;
    if !step.is_finite()
        || step == 0.0
        || (start != stop && ((step < 0.) != (stop < start) || start + step == start))
    {
        return Err("invalid sweep step or direction".into());
    }
    // Count the end point with the same tolerance used to snap it below.
    // For example, 0.0999999 / 1e-7 rounds just above 999_999.
    let tol = 16.0 * f64::EPSILON * intervals.max(1.0);
    if !intervals.is_finite() || intervals > limit as f64 - 1.0 + tol {
        return Err(format!("analysis exceeds {limit} points"));
    }
    let last = (intervals + tol).floor() as usize;
    let axis: Vec<_> = (0..=last)
        .map(|i| {
            if i != 0 && (i as f64 - intervals).abs() <= tol {
                stop
            } else {
                start + step * i as f64
            }
        })
        .collect();
    monotone(&axis, step < 0., "sweep")?;
    Ok(axis)
}

pub(crate) fn frequencies(
    scale: Scale,
    count: usize,
    start: f64,
    stop: f64,
) -> Result<Vec<f64>, String> {
    if !start.is_finite() || !stop.is_finite() || start <= 0.0 || stop < start || count == 0 {
        return Err("AC requires a positive count and 0 < start <= stop".into());
    }
    check_count(count as f64)?;
    if count == 1 && matches!(scale, Scale::Lin) || start == stop {
        return Ok(vec![start]);
    }
    let axis = match scale {
        Scale::Lin => {
            let step = (stop - start) / (count - 1) as f64;
            let mut axis: Vec<_> = (0..count).map(|i| start + step * i as f64).collect();
            axis[count - 1] = stop;
            axis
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
            axis
        }
    };
    monotone(&axis, false, "AC frequency")?;
    Ok(axis)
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
    monotone(&axis, false, "noise frequency")?;
    Ok(axis)
}

fn same_time(a: f64, b: f64) -> bool {
    (a - b).abs() <= 16. * f64::EPSILON * a.abs().max(b.abs())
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
            // Coincident grid and source breakpoints may be merged, but
            // merging two corners of one PWL can erase a physical pulse.
            if s.pwl
                .windows(2)
                .any(|pair| pair[1].0 <= stop && same_time(pair[0].0, pair[1].0))
            {
                return Err("PWL edges below transient time resolution".into());
            }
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
    axis.dedup_by(|a, b| same_time(*a, *b));
    *axis.last_mut().unwrap() = stop;
    if axis.len() > limit {
        return Err(format!("analysis exceeds {limit} points"));
    }
    monotone(&axis, false, "transient time")?;
    // Adaptive step doubling needs an actual intermediate coordinate,
    // including on subnormal intervals close to zero.
    if axis.windows(2).any(|w| {
        let mid = w[0] + 0.5 * (w[1] - w[0]);
        !(w[0] < mid && mid < w[1])
    }) {
        return Err("transient interval below time resolution".into());
    }
    Ok(axis)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn rounded_frequency_and_sweep_collisions_fail_before_solving() {
        for directive in [
            ".ac lin 3 1 1.0000000000000002",
            ".ac dec 10 5e-324 5e-323",
            ".dc V1 1 1.0000000000000004 1.5e-16",
            ".dc V1 -1 -1.0000000000000004 -1.5e-16",
        ] {
            let deck = format!("rounded\nV1 a 0 1 AC 1\nR1 a 0 1k\n{directive}\n.end");
            for err in [
                crate::check(&deck).unwrap_err(),
                crate::solve(&deck).unwrap_err(),
            ] {
                assert!(err.contains("strictly"), "{directive}: {err}");
            }
        }
    }

    #[test]
    fn legitimate_singletons_descents_and_adjacent_floats_survive() {
        assert_eq!(sweep(2., -1., -1.).unwrap(), [2., 1., 0., -1.]);
        assert_eq!(sweep(2., 2., -1.).unwrap(), [2.]);
        assert_eq!(sweep(2., 2.5, 1.).unwrap(), [2.]);
        let other = 1. + f64::EPSILON;
        assert_eq!(frequencies(Scale::Lin, 2, 1., other).unwrap(), [1., other]);
        assert_eq!(frequencies(Scale::Lin, 1, 1., 2.).unwrap(), [1.]);
        assert_eq!(frequencies(Scale::Dec, 7, 3., 3.).unwrap(), [3.]);
        assert_eq!(
            noise_frequencies(Scale::Dec, 1, 1., other).unwrap(),
            [1., other]
        );
        assert!(noise_frequencies(Scale::Lin, 3, 1., other).is_err());
        for v in [f64::INFINITY, f64::NAN] {
            assert!(frequencies(Scale::Lin, 1, v, v).is_err());
            assert!(sweep(1., 1., v).is_err());
        }
    }

    #[test]
    fn transient_keeps_grid_coincidences_and_rejects_unresolved_edges() {
        let deck = "time\nV1 a 0 PWL(0 0 .3 1 .4 0 .55 1)\nI1 b 0 PWL(0 0 .3 1m)\nR1 b 0 1k\n.tran .1 .6\n.end";
        let c = crate::parse_deck(deck).unwrap();
        let times = times(&c, 0.1, 0.6).unwrap();
        assert_eq!(times, [0., 0.1, 0.2, 0.3, 0.4, 0.5, 0.55, 0.6]);
        assert_eq!(crate::check(deck).unwrap().samples, times.len());
        assert!(crate::solve(deck).is_ok());
        for bad in [
            deck.replace(".3 1 .4 0", ".3 1 .30000000000000004 0"),
            deck.replace(".tran .1 .6", ".tran 5e-324 5e-324"),
        ] {
            assert!(crate::check(&bad).unwrap_err().contains("time resolution"));
        }
        // A future, unresolved edge outside this simulation cannot affect it.
        let after = deck.replace(".55 1)", ".55 1 1 1 1.0000000000000002 0)");
        assert_eq!(crate::check(&after).unwrap().samples, times.len());
    }
}
