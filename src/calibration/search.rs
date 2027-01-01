//! Search a bounded log interval, then refine one bracket. A coarse scan
//! cannot certify a global optimum; keep the profile and resolution checks.
use super::{Engine, Parameter, Sample, metrics};
use serde::Serialize;

const INTERVALS: usize = 32;
const REFINEMENTS: usize = 46;
// Nominal, profile, golden pair and iterations, two resolution checks, final.
pub(super) const MAX_EVALUATIONS: usize = 1 + INTERVALS + 1 + 2 + REFINEMENTS + 2 + 1;

#[derive(Debug, Serialize, Clone, Copy)]
pub struct Trial {
    pub value: f64,
    pub normalized_rms: f64,
}

#[derive(Debug, Serialize)]
pub struct Diagnostics {
    pub method: &'static str,
    pub best: f64,
    pub at_bound: bool,
    pub identifiable: bool,
    pub weak_response: bool,
    pub competing_minimum: bool,
    pub resolution_factor: f64,
    pub resolution_trials: Vec<Trial>,
    pub profile: Vec<Trial>,
}

pub(super) fn optimize(
    engine: &mut Engine,
    bounds: &Parameter,
    nominal: f64,
    axis: &[f64],
    baseline: &[f64],
    samples: &[Sample],
) -> Result<Diagnostics, String> {
    let lo = bounds.min.ln();
    let hi = bounds.max.ln();
    let step = (hi - lo) / INTERVALS as f64;
    let mut best = Trial {
        value: nominal,
        normalized_rms: metrics(samples, baseline, |_, _| {})?.normalized_rms,
    };
    let mut trial = |log_value: f64| -> Result<Trial, String> {
        let value = if log_value <= lo {
            bounds.min
        } else if log_value >= hi {
            bounds.max
        } else {
            log_value.exp().clamp(bounds.min, bounds.max)
        };
        let (times, values) = engine.predict(value)?;
        if times != axis {
            return Err("calibration changed the sampling grid".into());
        }
        let score = metrics(samples, &values, |_, _| {})?.normalized_rms;
        Ok(Trial {
            value,
            normalized_rms: score,
        })
    };
    let mut profile = Vec::with_capacity(INTERVALS + 1);
    for i in 0..=INTERVALS {
        let row = trial(if i == INTERVALS {
            hi
        } else {
            lo + step * i as f64
        })?;
        if row.normalized_rms < best.normalized_rms {
            best = row;
        }
        profile.push(row);
    }
    let mut left = (best.value.ln() - step).max(lo);
    let mut right = (best.value.ln() + step).min(hi);
    let golden = (5_f64.sqrt() - 1.) * 0.5;
    let mut a = trial(right - golden * (right - left))?;
    let mut b = trial(left + golden * (right - left))?;
    // Retain the best actual trial even if round-off disrupts the
    // ordering of two points in a nearly collapsed bracket.
    for iteration in 0..=REFINEMENTS {
        for row in [a, b] {
            if row.normalized_rms < best.normalized_rms {
                best = row;
            }
        }
        if iteration == REFINEMENTS {
            break;
        }
        if a.normalized_rms <= b.normalized_rms {
            right = b.value.ln();
            b = a;
            a = trial(right - golden * (right - left))?;
        } else {
            left = a.value.ln();
            a = b;
            b = trial(left + golden * (right - left))?;
        }
    }

    // A 5% change should be distinguishable from the tolerance/uncertainty
    // scale. Near a bound only evaluate feasible directions; never extrapolate.
    let at_bound = best.value <= bounds.min * (1. + 1e-7) || best.value >= bounds.max * (1. - 1e-7);
    let shift = 1.05_f64.ln().min((hi - lo) * 0.5);
    let mut resolution_trials = Vec::new();
    for x in [best.value.ln() - shift, best.value.ln() + shift] {
        if x >= lo - 1e-12 && x <= hi + 1e-12 {
            resolution_trials.push(trial(x)?);
        }
    }
    let weak_response = resolution_trials.is_empty()
        || resolution_trials
            .iter()
            .any(|other| other.normalized_rms <= best.normalized_rms.hypot(1.));
    let competing_minimum = profile.iter().enumerate().any(|(i, row)| {
        (row.value.ln() - best.value.ln()).abs() > step * 1.01
            && row.normalized_rms <= best.normalized_rms.hypot(1.)
            && (i == 0 || row.normalized_rms < profile[i - 1].normalized_rms)
            && (i == INTERVALS || row.normalized_rms < profile[i + 1].normalized_rms)
    });
    Ok(Diagnostics {
        method: "log_grid_golden_section",
        best: best.value,
        at_bound,
        identifiable: !weak_response && !competing_minimum,
        weak_response,
        competing_minimum,
        resolution_factor: shift.exp(),
        resolution_trials,
        profile,
    })
}
