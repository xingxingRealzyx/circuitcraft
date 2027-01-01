//! Bounded single-parameter fitting with a disjoint holdout. Data is provided
//! inline; provenance is declared by the caller and is not authenticated.
use crate::{Analysis, AnalysisResult, Backend, Circuit, Kind, MatrixInfo, StepControl, Traces};
use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};

mod search;

pub const MAX_REQUEST_BYTES: usize = 6 * 1024 * 1024;
const MAX_POINTS: usize = 2048;
const MAX_SAMPLES: usize = 2_000_000;
const MAX_TRACE_VALUES: usize = 32_000_000;

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Request {
    netlist: String,
    parameter: Parameter,
    probe: Probe,
    tolerance: Tolerance,
    fit: Dataset,
    validation: Dataset,
}

#[derive(Debug, Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub struct Parameter {
    pub reference: String,
    pub unit: String,
    pub min: f64,
    pub max: f64,
}

#[derive(Debug, Serialize)]
pub struct Estimate {
    #[serde(flatten)]
    pub bounds: Parameter,
    pub nominal: f64,
    pub fitted: f64,
}

#[derive(Debug, Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub struct Probe {
    pub kind: crate::study::Probe,
    pub target: String,
    pub unit: String,
    pub axis_unit: String,
}

#[derive(Debug, Copy, Clone, Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub struct Tolerance {
    pub absolute: f64,
    pub relative: f64,
}

#[derive(Debug, Clone, Copy, Eq, PartialEq, Deserialize, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum SourceKind {
    Synthetic,
    Measured,
}

#[derive(Debug, Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub struct Source {
    pub kind: SourceKind,
    pub id: String,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub instrument: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub artifact_sha256: Option<String>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Dataset {
    source: Source,
    points: Vec<Point>,
}

#[derive(Debug, Clone, Copy, Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub struct Point {
    pub at: f64,
    pub value: f64,
    pub uncertainty: f64,
}

#[derive(Debug, Clone, Copy, Eq, PartialEq, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum Status {
    Pass,
    OutOfSpec,
    Uncertain,
    Unidentifiable,
    AtLimit,
    ValidationRegression,
}

#[derive(Debug, Serialize)]
pub struct Report {
    pub format: &'static str,
    pub version: &'static str,
    pub input_sha256: String,
    pub netlist_sha256: String,
    pub matrix: MatrixInfo,
    pub temperature_c: f64,
    pub analysis: &'static str,
    pub source_kind: SourceKind,
    pub hardware_verified: bool,
    pub status: Status,
    pub parameter: Estimate,
    pub probe: Probe,
    pub tolerance: Tolerance,
    pub fit: Comparison,
    pub validation: Comparison,
    pub validation_degraded: bool,
    pub identifiable: bool,
    pub at_bound: bool,
    pub search: search::Diagnostics,
    pub budget: Budget,
}

#[derive(Debug, Serialize)]
pub struct Budget {
    pub evaluations: usize,
    pub max_evaluations: usize,
    pub samples_per_evaluation: usize,
    pub sample_limit: usize,
    pub trace_value_limit: usize,
}

#[derive(Debug, Serialize)]
pub struct Comparison {
    pub source: Source,
    pub baseline: Metrics,
    pub calibrated: Metrics,
    pub residuals: Vec<Residual>,
}

#[derive(Debug, Serialize)]
pub struct Residual {
    #[serde(flatten)]
    pub observation: Point,
    pub baseline: f64,
    pub prediction: f64,
    pub residual: f64,
    pub allowed: f64,
    pub status: Status,
    pub interpolated: bool,
}

#[derive(Debug, Default, Serialize)]
pub struct Metrics {
    pub points: usize,
    pub rmse: f64,
    pub mae: f64,
    pub max_abs_error: f64,
    pub normalized_rms: f64,
    pub passed: usize,
    pub uncertain: usize,
    pub failed: usize,
}

fn label(s: &str) -> bool {
    !s.is_empty() && s.len() <= 256 && s.trim() == s && !s.chars().any(char::is_control)
}

impl Source {
    fn check(&self) -> Result<(), String> {
        if !label(&self.id)
            || self.artifact_sha256.as_ref().is_some_and(|hash| {
                hash.len() != 64
                    || !hash
                        .bytes()
                        .all(|b| b.is_ascii_hexdigit() && !b.is_ascii_uppercase())
            })
        {
            return Err("invalid calibration source ID or SHA-256".into());
        }
        match self.kind {
            SourceKind::Synthetic if self.instrument.is_some() => {
                Err("a synthetic source cannot claim a measuring instrument".into())
            }
            SourceKind::Measured
                if self.artifact_sha256.is_none()
                    || !self.instrument.as_deref().is_some_and(label) =>
            {
                Err("measured data requires an instrument and artifact_sha256".into())
            }
            _ => Ok(()),
        }
    }
}

fn same_axis(a: f64, b: f64) -> bool {
    (a - b).abs() <= 32. * f64::EPSILON * a.abs().max(b.abs())
}

impl Point {
    fn band(self, t: Tolerance) -> f64 {
        t.absolute + t.relative * self.value.abs()
    }
}

impl Dataset {
    fn check(&self, ac: bool, tolerance: Tolerance) -> Result<(), String> {
        self.source.check()?;
        if !(3..=MAX_POINTS).contains(&self.points.len()) {
            return Err("fit and validation each require 3..2048 points".into());
        }
        let ascending = self.points[0].at < self.points[1].at;
        for pair in self.points.windows(2) {
            let (a, b) = (pair[0].at, pair[1].at);
            if same_axis(a, b) || (a < b) != ascending {
                return Err("measurement axis must be strictly monotone".into());
            }
        }
        for &p in &self.points {
            if !p.at.is_finite()
                || !p.value.is_finite()
                || (ac && p.value < 0.)
                || p.uncertainty < 0.
                || (self.source.kind == SourceKind::Measured && p.uncertainty == 0.)
                || !(p.band(tolerance) + p.uncertainty).is_finite()
            {
                return Err("invalid sample, AC magnitude, uncertainty or tolerance".into());
            }
        }
        Ok(())
    }
}

impl Request {
    fn check(&self, ac: bool) -> Result<(), String> {
        if !self.tolerance.absolute.is_normal()
            || self.tolerance.absolute <= 0.
            || !(0. ..=1.).contains(&self.tolerance.relative)
        {
            return Err("tolerance.absolute must be positive, relative must be in 0..1".into());
        }
        self.fit.check(ac, self.tolerance)?;
        self.validation.check(ac, self.tolerance)?;
        let (a, b) = (&self.fit.source, &self.validation.source);
        if a.kind != b.kind
            || a.id.eq_ignore_ascii_case(&b.id)
            || (a.artifact_sha256.is_some() && a.artifact_sha256 == b.artifact_sha256)
        {
            return Err("use distinct fit and validation sources of the same kind".into());
        }
        let mut axis: Vec<_> = self
            .fit
            .points
            .iter()
            .chain(&self.validation.points)
            .map(|p| p.at)
            .collect();
        axis.sort_by(f64::total_cmp);
        if axis.windows(2).any(|x| same_axis(x[0], x[1])) {
            return Err("fit and validation observations overlap".into());
        }
        Ok(())
    }
}

fn binding(c: &Circuit, parameter: &mut Parameter) -> Result<(usize, f64), String> {
    let (index, e) = c
        .elements
        .iter()
        .enumerate()
        .find(|(_, e)| {
            !e.name.starts_with('@') && e.name.eq_ignore_ascii_case(&parameter.reference)
        })
        .ok_or("unknown calibration reference")?;
    let (nominal, unit) = match e.kind {
        Kind::R(v) => (v, "ohm"),
        Kind::L(v) => (v, "H"),
        Kind::C(v) => (v, "F"),
        _ => return Err("calibrate only a linear R, L or C".into()),
    };
    parameter.reference.clone_from(&e.name);
    let (lo, hi) = (parameter.min, parameter.max);
    if parameter.unit != unit
        || !lo.is_normal()
        || !hi.is_normal()
        || lo <= 0.
        || hi / lo < 1.000001
        || hi / lo > 1e9
        || !(lo..=hi).contains(&nominal)
    {
        return Err(format!(
            "expected positive {unit} bounds containing nominal; ratio 1.000001..1e9"
        ));
    }
    Ok((index, nominal))
}

fn select<T>(data: Traces<T>, probe: &mut Probe) -> Result<Vec<T>, String> {
    let (traces, unit) = match probe.kind {
        crate::study::Probe::Voltage => (data.voltages_v, "V"),
        crate::study::Probe::Current => (data.currents_a, "A"),
    };
    if unit != probe.unit {
        return Err(format!("expected probe unit {unit}"));
    }
    let (name, trace) = traces
        .into_iter()
        .find(|(k, _)| k.eq_ignore_ascii_case(&probe.target))
        .ok_or("unknown calibration probe")?;
    probe.target = name;
    Ok(trace)
}

struct Engine {
    circuit: Circuit,
    index: usize,
    control: StepControl,
    backend: Backend,
    evaluations: usize,
    probe: Probe,
}

impl Engine {
    fn predict(&mut self, parameter: f64) -> Result<(Vec<f64>, Vec<f64>), String> {
        if self.evaluations >= search::MAX_EVALUATIONS {
            return Err("calibration evaluation budget exceeded".into());
        }
        self.evaluations += 1;
        match &mut self.circuit.elements[self.index].kind {
            Kind::R(v) | Kind::L(v) | Kind::C(v) => *v = parameter,
            _ => unreachable!("validated RLC binding"),
        }
        let (mut reports, _) = crate::analyze(&self.circuit, &mut self.control, self.backend)
            .map_err(|err| format!("calibration at {parameter:e}: {err}"))?;
        let (axis, values, unit) = match reports.pop().unwrap() {
            AnalysisResult::Tran { time_s, data } => (time_s, select(data, &mut self.probe)?, "s"),
            AnalysisResult::Dc {
                values, data, unit, ..
            } => (values, select(data, &mut self.probe)?, unit),
            AnalysisResult::Ac { frequency_hz, data } => (
                frequency_hz,
                select(data, &mut self.probe)?
                    .into_iter()
                    .map(|[x, y]| x.hypot(y))
                    .collect(),
                "Hz",
            ),
            _ => unreachable!("validated analysis"),
        };
        if self.probe.axis_unit != unit {
            return Err(format!("expected axis unit {unit}"));
        }
        if values.iter().any(|x| !x.is_finite()) {
            return Err("non-finite probe prediction".into());
        }
        Ok((axis, values))
    }
}

#[derive(Clone, Copy)]
struct Sample {
    point: Point,
    left: usize,
    right: usize,
    fraction: f64,
    band: f64,
    weight_scale: f64,
}

impl Sample {
    fn predict(self, values: &[f64]) -> f64 {
        values[self.left] * (1. - self.fraction) + values[self.right] * self.fraction
    }

    fn residual(self, values: &[f64]) -> f64 {
        self.predict(values) - self.point.value
    }
}

fn locate(dataset: &Dataset, axis: &[f64], tolerance: Tolerance) -> Result<Vec<Sample>, String> {
    let increasing = axis[0] < axis[axis.len() - 1];
    dataset
        .points
        .iter()
        .map(|&point| {
            let at = point.at;
            let pos = axis.partition_point(|&x| if increasing { x < at } else { x > at });
            let (left, right, fraction) = if pos < axis.len() && at == axis[pos] {
                (pos, pos, 0.)
            } else if pos == 0 || pos == axis.len() {
                return Err(format!(
                    "measurement {at} outside simulated range; extrapolation forbidden"
                ));
            } else if same_axis(at, axis[pos - 1]) {
                (pos - 1, pos - 1, 0.)
            } else if same_axis(at, axis[pos]) {
                (pos, pos, 0.)
            } else {
                let span = axis[pos] - axis[pos - 1];
                let k = (at - axis[pos - 1]) / span;
                if !span.is_finite() || !(0. ..=1.).contains(&k) {
                    return Err("unrepresentable interpolation interval".into());
                }
                (pos - 1, pos, k)
            };
            let band = point.band(tolerance);
            Ok(Sample {
                point,
                left,
                right,
                fraction,
                band,
                weight_scale: band.hypot(point.uncertainty),
            })
        })
        .collect()
}

fn metrics(
    samples: &[Sample],
    values: &[f64],
    mut record: impl FnMut(Sample, Status),
) -> Result<Metrics, String> {
    let mut m = Metrics {
        points: samples.len(),
        ..Metrics::default()
    };
    for &s in samples {
        let err = s.residual(values).abs();
        m.rmse = m.rmse.hypot(err);
        m.normalized_rms = m.normalized_rms.hypot(err / s.weight_scale);
        m.mae += err;
        m.max_abs_error = m.max_abs_error.max(err);
        let status = if err + s.point.uncertainty <= s.band {
            m.passed += 1;
            Status::Pass
        } else if err > s.band + s.point.uncertainty {
            m.failed += 1;
            Status::OutOfSpec
        } else {
            m.uncertain += 1;
            Status::Uncertain
        };
        record(s, status);
    }
    let n = samples.len() as f64;
    m.mae /= n;
    m.rmse /= n.sqrt();
    m.normalized_rms /= n.sqrt();
    if ![m.mae, m.rmse, m.normalized_rms]
        .into_iter()
        .all(f64::is_finite)
    {
        return Err("calibration metric overflow".into());
    }
    Ok(m)
}

fn compare(
    source: Source,
    samples: &[Sample],
    before: &[f64],
    after: &[f64],
) -> Result<Comparison, String> {
    let mut residuals = Vec::with_capacity(samples.len());
    let baseline = metrics(samples, before, |_, _| {})?;
    let calibrated = metrics(samples, after, |s, status| {
        residuals.push(Residual {
            observation: s.point,
            baseline: s.predict(before),
            prediction: s.predict(after),
            residual: s.residual(after),
            allowed: s.band,
            status,
            interpolated: s.left != s.right,
        })
    })?;
    Ok(Comparison {
        source,
        baseline,
        calibrated,
        residuals,
    })
}

pub fn solve(input: &str) -> Result<Report, String> {
    solve_with_backend(input, Backend::Auto)
}

/// All trials share the transient budget. Never use a failed trial or the
/// validation residuals to choose a different component value.
pub fn solve_with_backend(input: &str, backend: Backend) -> Result<Report, String> {
    if input.len() > MAX_REQUEST_BYTES {
        return Err("calibration request exceeds 6 MiB".into());
    }
    let mut req: Request =
        serde_json::from_str(input).map_err(|e| format!("calibration request: {e}"))?;
    let circuit = crate::parse_deck(&req.netlist)?;
    let analysis = match circuit.analyses.as_slice() {
        [Analysis::Tran { .. }] => "tran",
        [Analysis::Dc { .. }] => "dc",
        [Analysis::Ac { .. }] => "ac",
        _ => return Err("calibration requires one .dc, .tran or .ac analysis".into()),
    };
    req.check(analysis == "ac")?;
    let (index, nominal) = binding(&circuit, &mut req.parameter)?;
    let (samples, matrix) = crate::check_circuit(&circuit, backend)?;
    let total = samples.saturating_mul(search::MAX_EVALUATIONS);
    if total > MAX_SAMPLES
        || total > MAX_TRACE_VALUES / (circuit.nodes.len() + circuit.elements.len())
    {
        return Err("calibration sample budget exceeded; reduce sweep or model size".into());
    }
    let mut engine = Engine {
        circuit,
        index,
        control: StepControl::for_study(false),
        backend,
        evaluations: 0,
        probe: req.probe,
    };
    let (axis, baseline) = engine.predict(nominal)?;
    let fit_samples = locate(&req.fit, &axis, req.tolerance)?;
    let holdout = locate(&req.validation, &axis, req.tolerance)?;
    let search = search::optimize(
        &mut engine,
        &req.parameter,
        nominal,
        &axis,
        &baseline,
        &fit_samples,
    )?;
    let fitted = search.best;
    let (final_axis, calibrated) = engine.predict(fitted)?;
    if final_axis != axis {
        return Err("calibration changed the sampling grid".into());
    }
    let source_kind = req.fit.source.kind;
    let fit = compare(req.fit.source, &fit_samples, &baseline, &calibrated)?;
    let validation = compare(req.validation.source, &holdout, &baseline, &calibrated)?;
    let validation_degraded = validation.calibrated.normalized_rms
        > validation.baseline.normalized_rms * (1. + 1e-6) + 1e-6
        || validation.calibrated.failed > validation.baseline.failed;
    let identifiable = search.identifiable;
    let at_bound = search.at_bound;
    let status = if !identifiable {
        Status::Unidentifiable
    } else if validation_degraded {
        Status::ValidationRegression
    } else if fit.calibrated.failed + validation.calibrated.failed > 0 {
        Status::OutOfSpec
    } else if at_bound {
        Status::AtLimit
    } else if fit.calibrated.uncertain + validation.calibrated.uncertain > 0 {
        Status::Uncertain
    } else {
        Status::Pass
    };
    Ok(Report {
        format: "circuitcraft.calibration/1",
        version: env!("CARGO_PKG_VERSION"),
        input_sha256: format!("{:x}", Sha256::digest(input.as_bytes())),
        netlist_sha256: format!("{:x}", Sha256::digest(req.netlist.as_bytes())),
        matrix,
        temperature_c: engine.circuit.temperature_c,
        analysis,
        source_kind,
        hardware_verified: false,
        status,
        parameter: Estimate {
            bounds: req.parameter,
            nominal,
            fitted,
        },
        probe: engine.probe,
        tolerance: req.tolerance,
        fit,
        validation,
        validation_degraded,
        identifiable,
        at_bound,
        search,
        budget: Budget {
            evaluations: engine.evaluations,
            max_evaluations: search::MAX_EVALUATIONS,
            samples_per_evaluation: samples,
            sample_limit: MAX_SAMPLES,
            trace_value_limit: MAX_TRACE_VALUES,
        },
    })
}
