use crate::{Circuit, axis};

pub(super) struct Schedule {
    pub times: Vec<f64>,
    pub ticks: Vec<usize>,
    pub ends: Vec<f64>,
}

fn same(a: f64, b: f64) -> bool {
    (a - b).abs() <= 16. * f64::EPSILON * a.abs().max(b.abs())
}

impl Schedule {
    pub fn new(
        c: &Circuit,
        step: f64,
        stop: f64,
        period: f64,
        transition: f64,
    ) -> Result<Self, String> {
        if !(transition > 0. && transition <= period) {
            return Err("mixed needs 0 < transition_s <= period_s".into());
        }
        let mut times = axis::times(c, step, stop)?;
        let mut clock = axis::sweep(0., stop, period)?;
        let mut ends = Vec::with_capacity(clock.len());
        // Edges are on the analog grid even if that particular DAC command
        // ends up staying put. Preflight and solve then agree exactly.
        for t in &mut clock {
            if same(*t, stop) {
                *t = stop;
            }
            if *t == stop {
                break;
            }
            let end = *t + transition;
            if !end.is_finite() || same(*t, end) {
                return Err(format!("DAC transition below time resolution at t={t} s"));
            }
            times.push(*t);
            if end < stop {
                times.push(end);
            }
            ends.push(end);
        }
        times.sort_unstable_by(f64::total_cmp);
        times.dedup_by(|a, b| same(*a, *b));
        *times.last_mut().unwrap() = stop;
        if times.len() > axis::MAX_POINTS {
            return Err("mixed time axis exceeds sample budget".into());
        }
        let lookup = |t: f64| {
            let i = times.partition_point(|&x| x < t && !same(t, x));
            if i >= times.len() || !same(t, times[i]) {
                return Err(format!("cannot represent clock boundary at t={t} s"));
            }
            Ok(i)
        };
        let ticks = clock
            .into_iter()
            .map(lookup)
            .collect::<Result<Vec<_>, _>>()?;
        for (index, end) in ends.iter_mut().enumerate() {
            if *end < stop || same(*end, stop) {
                *end = times[lookup(*end)?];
            }
            if *end <= times[ticks[index]]
                || ticks.get(index + 1).is_some_and(|&next| *end > times[next])
            {
                return Err("digital clock and DAC edges cannot be resolved".into());
            }
        }
        Ok(Self { times, ticks, ends })
    }
}
