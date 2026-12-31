//! Independent diagnostics on the same decoded netlist. A pass applies only
//! to these numerical checks. It says nothing about hardware calibration.
use crate::{AnalysisResult, Backend, MatrixInfo, NoiseSpectrum, Traces, circuit::Circuit};
use serde::Serialize;
use sha2::{Digest, Sha256};
use std::collections::BTreeMap;

mod compare;
mod physics;
mod storage;

#[derive(Debug, Serialize, Clone, Copy, Eq, PartialEq)]
#[serde(rename_all = "snake_case")]
pub enum Status {
    Pass,
    Partial,
    Fail,
    NotChecked,
}

fn combine(items: impl Iterator<Item = Status>) -> Status {
    let (mut covered, mut incomplete) = (false, false);
    for item in items {
        match item {
            Status::Fail => return Status::Fail,
            Status::Partial => {
                covered = true;
                incomplete = true;
            }
            Status::NotChecked => incomplete = true,
            Status::Pass => covered = true,
        }
    }
    match (covered, incomplete) {
        (false, _) => Status::NotChecked,
        (true, true) => Status::Partial,
        (true, false) => Status::Pass,
    }
}

#[derive(Debug, Serialize)]
pub struct Deviation {
    pub probe: String,
    pub sample: usize,
    pub at: Option<f64>,
    pub absolute_error: Option<f64>,
    pub allowed_error: Option<f64>,
    pub ratio: Option<f64>,
}

#[derive(Debug, Serialize)]
pub struct Check {
    pub id: &'static str,
    pub unit: &'static str,
    pub status: Status,
    pub absolute_tolerance: f64,
    pub relative_tolerance: f64,
    pub checked: usize,
    pub skipped: usize,
    pub violations: usize,
    pub max_absolute_error: f64,
    pub worst: Option<Deviation>,
    #[serde(skip_serializing_if = "BTreeMap::is_empty")]
    pub reasons: BTreeMap<&'static str, usize>,
}
impl Check {
    fn new(id: &'static str, unit: &'static str, atol: f64, rtol: f64) -> Self {
        Self {
            id,
            unit,
            status: Status::NotChecked,
            absolute_tolerance: atol,
            relative_tolerance: rtol,
            checked: 0,
            skipped: 0,
            violations: 0,
            max_absolute_error: 0.,
            worst: None,
            reasons: BTreeMap::new(),
        }
    }
    fn observe(&mut self, probe: &str, sample: usize, error: f64, scale: f64) {
        let allowed = self.absolute_tolerance + self.relative_tolerance * scale;
        let valid = error.is_finite()
            && error >= 0.
            && scale.is_finite()
            && scale >= 0.
            && allowed.is_finite()
            && allowed > 0.;
        let ratio = if valid {
            error / allowed
        } else {
            f64::INFINITY
        };
        self.checked += 1;
        if !valid || error > allowed {
            self.violations += 1;
        }
        if error.is_finite() {
            self.max_absolute_error = self.max_absolute_error.max(error);
        }
        if self
            .worst
            .as_ref()
            .is_none_or(|w| w.ratio.is_some_and(|v| ratio > v))
        {
            self.worst = Some(Deviation {
                probe: probe.to_owned(),
                sample,
                at: None,
                absolute_error: error.is_finite().then_some(error),
                allowed_error: allowed.is_finite().then_some(allowed),
                ratio: ratio.is_finite().then_some(ratio),
            });
        }
        self.update();
    }
    fn skip(&mut self, count: usize, reason: &'static str) {
        if count == 0 {
            return;
        }
        self.skipped += count;
        *self.reasons.entry(reason).or_default() += count;
        self.update();
    }
    fn update(&mut self) {
        self.status = if self.violations != 0 {
            Status::Fail
        } else if self.checked == 0 {
            Status::NotChecked
        } else if self.skipped != 0 {
            Status::Partial
        } else {
            Status::Pass
        };
    }
}

#[derive(Debug, Serialize)]
pub struct AnalysisAudit {
    pub index: usize,
    pub kind: &'static str,
    pub axis_unit: &'static str,
    pub samples: usize,
    pub status: Status,
    pub checks: Vec<Check>,
    pub diagnostics: Vec<String>,
}

#[derive(Debug, Serialize)]
pub struct Report {
    pub format: &'static str,
    pub version: &'static str,
    pub input_sha256: String,
    /// SHA-256 of the primary solve JSON (compact UTF-8, no trailing newline).
    pub result_sha256: String,
    pub matrix: MatrixInfo,
    pub comparison_backend: Option<Backend>,
    pub status: Status,
    pub checked: usize,
    pub skipped: usize,
    pub violations: usize,
    pub analyses: Vec<AnalysisAudit>,
}

fn samples(result: &AnalysisResult) -> (&'static str, &'static str, &[f64]) {
    match result {
        AnalysisResult::Op { .. } => ("op", "", &[0.]),
        AnalysisResult::Dc { values, unit, .. } => ("dc", unit, values),
        AnalysisResult::Ac { frequency_hz, .. } => ("ac", "Hz", frequency_hz),
        AnalysisResult::Tran { time_s, .. } => ("tran", "s", time_s),
        AnalysisResult::Noise(n) => ("noise", "Hz", &n.frequency_hz),
    }
}

fn omitted(id: &'static str, count: usize, reason: &'static str) -> Check {
    let mut c = Check::new(id, "samples", 0., 0.);
    c.skip(count, reason);
    c
}

fn audit(
    c: &Circuit,
    i: usize,
    result: &AnalysisResult,
    second: Option<&AnalysisResult>,
    error: Option<&str>,
    control: &mut crate::StepControl,
    backend: Backend,
) -> AnalysisAudit {
    let (kind, axis_unit, axis) = samples(result);
    let mut checks = match result {
        AnalysisResult::Noise(n) => compare::noise(n),
        _ => physics::audit(c, result),
    };
    let mut diagnostics = Vec::new();
    if let AnalysisResult::Noise(n) = result {
        diagnostics.extend(n.warnings.iter().map(|s| s.to_string()));
        let mut models = Check::new("noise_model", "warnings", 0., 0.);
        for &reason in &n.warnings {
            if !matches!(reason, "single_point" | "zero_gain") {
                models.skip(1, reason);
            }
        }
        checks.push(models);
    }
    match second {
        Some(other) => checks.extend(compare::backend(result, other)),
        None => {
            if let Some(msg) = error {
                diagnostics.push(msg.to_owned());
            }
            checks.push(omitted(
                "matrix_comparison",
                axis.len(),
                if error.is_some() {
                    "comparison_solver_error"
                } else {
                    "dense_limit"
                },
            ));
        }
    }
    if let AnalysisResult::Tran { time_s, data } = result {
        // Agreement at identical output times cannot rule out aliasing.
        // The integrator may resolve a sine that the exported trace misses.
        let mut sampling = Check::new("sine_sampling", "intervals", 0., 0.);
        for e in &c.elements {
            let (crate::Kind::V(src) | crate::Kind::I(src)) = &e.kind else {
                continue;
            };
            let Some(sine) = src.sine.filter(|s| s.amplitude != 0.) else {
                continue;
            };
            let mut count = 0;
            for (k, t) in time_s.windows(2).enumerate() {
                if (t[1] - t[0].max(sine.delay)) * sine.hz >= 0.5 - 8. * f64::EPSILON {
                    if count == 0 {
                        diagnostics.push(format!(
                            "{} at {} Hz: output samples {} and {} span at least half a cycle",
                            e.name,
                            sine.hz,
                            k,
                            k + 1
                        ));
                    }
                    count += 1;
                }
            }
            sampling.skip(count, "possible_aliasing");
        }
        checks.push(sampling);
        match refinement(c, backend, time_s, data, control) {
            Ok(extra) => checks.extend(extra),
            Err(e) => {
                diagnostics.push(e);
                checks.push(omitted("refinement", axis.len(), "refinement_unavailable"));
            }
        }
    }
    checks.retain(|c| c.checked + c.skipped != 0);
    for check in &mut checks {
        if let Some(w) = &mut check.worst
            && kind != "op"
        {
            w.at = axis.get(w.sample).copied();
        }
    }
    let status = combine(checks.iter().map(|c| c.status));
    AnalysisAudit {
        index: i,
        kind,
        axis_unit,
        samples: axis.len(),
        status,
        checks,
        diagnostics,
    }
}

/// Enforce an extra boundary at the midpoint of every reported interval and
/// tighten the integrator's error estimate. Compare the original endpoints
/// only, without resampling, interpolating or changing the netlist.
fn refinement(
    c: &Circuit,
    backend: Backend,
    times: &[f64],
    data: &Traces<f64>,
    control: &mut crate::StepControl,
) -> Result<Vec<Check>, String> {
    use crate::{Mode, Solver};
    let solver = Solver::new(c, backend)?;
    let mut x = solver.solve(Mode::Bias, &solver.initial())?;
    let mut refined = Traces::default();
    let initial = solver.currents(Mode::Bias, &x)?;
    let mut storage = storage::Storage::new(c, &x, &initial);
    refined.push(c, &x, initial, crate::real);
    control.restart();
    for (index, pair) in times.windows(2).enumerate() {
        let (a, b) = (pair[0], pair[1]);
        let mid = a + (b - a) / 2.;
        if !(a < mid && mid < b) {
            return Err(format!("cannot bisect output interval at {a} s"));
        }
        let mut observe = |t, state: &[crate::C], flow: &[crate::C]| {
            storage.observe(t, state, flow);
            Ok(())
        };
        let (half, _) = solver.advance_observed(a, mid, &x, control, &mut observe)?;
        let (next, currents) = solver.advance_observed(mid, b, &half, control, observe)?;
        storage.close_interval(index + 1);
        refined.push(c, &next, currents, crate::real);
        x = next;
    }
    let mut checks = compare::refined(data, &refined);
    checks.extend(storage.finish());
    Ok(checks)
}

/// Run a netlist and verify its results. Solver failures on the primary run
/// return an error. Unavailable cross-checks are explicit gaps in the report.
pub fn verify(netlist: &str, backend: Backend) -> Result<Report, String> {
    let c = crate::parse_deck(netlist)?;
    let (_, matrix) = crate::check_circuit(&c, backend)?;
    let (primary, _) = crate::analyze(&c, &mut crate::StepControl::new(), backend)?;
    let other =
        (matrix.unknowns <= crate::DENSE_LIMIT).then_some(if matrix.backend == Backend::Dense {
            Backend::Sparse
        } else {
            Backend::Dense
        });
    let mut tightened = crate::StepControl::verification();
    let mut analyses = Vec::new();
    let mut run_control = crate::StepControl::new();
    let mut alternate = other
        .map(|b| {
            crate::Solver::new(&c, b).map(|solver| crate::Run {
                solver,
                op: None,
                control: &mut run_control,
                remaining: crate::budget(&c),
            })
        })
        .transpose()?;
    for (i, (directive, result)) in c.analyses.iter().zip(&primary).enumerate() {
        let comparison = alternate
            .as_mut()
            .map(|run| run.analyze(directive))
            .transpose();
        let (second, error) = match &comparison {
            Ok(v) => (v.as_ref(), None),
            Err(e) => (None, Some(e.as_str())),
        };
        analyses.push(audit(
            &c,
            i,
            result,
            second,
            error,
            &mut tightened,
            matrix.backend,
        ));
    }
    // Hash the exact result wire representation without another waveform buffer.
    let primary = crate::report(&c, netlist, primary, matrix);
    let mut digest = Sha256::new();
    serde_json::to_writer(&mut digest, &primary).map_err(|e| e.to_string())?;
    let status = combine(analyses.iter().map(|a| a.status));
    let checks = || analyses.iter().flat_map(|a| &a.checks);
    Ok(Report {
        checked: checks().map(|c| c.checked).sum(),
        skipped: checks().map(|c| c.skipped).sum(),
        violations: checks().map(|c| c.violations).sum(),
        format: "circuitcraft.verification/1",
        version: env!("CARGO_PKG_VERSION"),
        input_sha256: primary.input_sha256,
        result_sha256: format!("{:x}", digest.finalize()),
        matrix,
        comparison_backend: other,
        status,
        analyses,
    })
}
