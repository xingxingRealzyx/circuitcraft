//! Parameter studies on a parsed circuit. A study varies independent R/L/C
//! values, never text. Only the nominal waveform and one scalar per run survive.
use crate::{
    AnalysisResult, Backend, Circuit, Kind, MatrixInfo, Report, Sha256, StepControl, Traces,
};
use serde::{Deserialize, Serialize};
use sha2::Digest;

pub const MAX_REQUEST_BYTES: usize = 3 * crate::MAX_INPUT_BYTES;
const MAX_SAMPLES: usize = 2_000_000;
const MAX_TRACE_VALUES: usize = 32_000_000;

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct Request {
    netlist: String,
    target: String,
    study: Settings,
}

#[derive(Debug, Serialize, Deserialize, Clone, Copy)]
#[serde(rename_all = "snake_case")]
pub enum Mode {
    Sweep,
    Corners,
    MonteCarlo,
}

#[derive(Debug, Serialize, Deserialize, Clone, Copy)]
#[serde(rename_all = "lowercase")]
pub enum Probe {
    Voltage,
    Current,
}

#[derive(Debug, Serialize, Deserialize, Clone, Copy)]
#[serde(rename_all = "lowercase")]
pub enum Measure {
    Last,
    Min,
    Max,
}

#[derive(Debug, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Part {
    pub reference: String,
    pub tolerance_pct: f64,
}

#[derive(Debug, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Settings {
    pub kind: Mode,
    pub parts: Vec<Part>,
    pub points: Option<usize>,
    pub samples: Option<usize>,
    pub seed: Option<u32>,
    pub probe: Probe,
    pub measure: Measure,
    pub lower: Option<f64>,
    pub upper: Option<f64>,
}

#[derive(Debug, Serialize)]
pub struct Check {
    pub format: &'static str,
    pub input_sha256: String,
    pub matrix: MatrixInfo,
    pub version: &'static str,
    pub runs: usize,
    pub samples: usize,
}

#[derive(Debug, Serialize)]
pub struct StudyReport {
    pub format: &'static str,
    pub input_sha256: String,
    pub matrix: MatrixInfo,
    pub target: String,
    pub study: Settings,
    pub nominal: Report,
    pub study_result: Results,
}

#[derive(Debug, Serialize)]
pub struct Results {
    pub unit: &'static str,
    pub nominal: f64,
    pub rows: Vec<Row>,
    pub summary: Summary,
}

#[derive(Debug, Serialize)]
pub struct Row {
    pub values_si: Vec<f64>,
    pub value: f64,
    pub pass: Option<bool>,
}

#[derive(Debug, Serialize)]
pub struct Summary {
    pub min: f64,
    pub max: f64,
    pub mean: f64,
    pub stddev: f64,
    pub p05: f64,
    pub p50: f64,
    pub p95: f64,
    pub passed: Option<usize>,
}

impl Settings {
    fn count(&self) -> Result<usize, String> {
        if self.lower.zip(self.upper).is_some_and(|(a, b)| a > b) {
            return Err("lower limit exceeds upper limit".into());
        }
        match (
            self.kind,
            self.parts.len(),
            self.points,
            self.samples,
            self.seed,
        ) {
            (Mode::Sweep, 1, Some(n @ 2..=1001), None, None) => Ok(n),
            (Mode::Corners, k @ 1..=8, None, None, None) => Ok(1 << k),
            (Mode::MonteCarlo, 1..=32, None, Some(n @ 2..=4096), Some(_)) => Ok(n),
            (Mode::Sweep, ..) => {
                Err("sweep needs one part, 2..1001 points and no samples or seed".into())
            }
            (Mode::Corners, ..) => {
                Err("corners needs 1..8 parts and no points, samples or seed".into())
            }
            (Mode::MonteCarlo, ..) => Err(
                "monte_carlo needs 1..32 parts, 2..4096 samples, a u32 seed and no points".into(),
            ),
        }
    }

    fn read(&self, target: &str, analysis: &AnalysisResult) -> Result<f64, String> {
        match analysis {
            AnalysisResult::Noise(_) => Err("noise studies are unsupported".into()),
            AnalysisResult::Op { data }
            | AnalysisResult::Dc { data, .. }
            | AnalysisResult::Tran { data, .. } => self.reduce(data, target, |v| *v),
            AnalysisResult::Ac { data, .. } => self.reduce(data, target, |[re, im]| re.hypot(*im)),
        }
    }

    fn reduce<T>(
        &self,
        data: &Traces<T>,
        target: &str,
        scalar: impl Fn(&T) -> f64,
    ) -> Result<f64, String> {
        let trace = match self.probe {
            Probe::Voltage if target == "0" => return Ok(0.),
            Probe::Voltage => data.voltages_v.get(target),
            Probe::Current => data.currents_a.get(target),
        }
        .ok_or("missing probe")?;
        let samples = trace.iter().map(scalar);
        let mut value = None;
        for sample in samples {
            if !sample.is_finite() {
                return Err("non-finite measurement".into());
            }
            let previous = value.unwrap_or(sample);
            value = Some(match self.measure {
                Measure::Last => sample,
                Measure::Min => sample.min(previous),
                Measure::Max => sample.max(previous),
            });
        }
        value.ok_or_else(|| "empty probe".into())
    }

    fn pass(&self, value: f64) -> Option<bool> {
        (self.lower.is_some() || self.upper.is_some()).then(|| {
            self.lower.is_none_or(|lo| value >= lo) && self.upper.is_none_or(|hi| value <= hi)
        })
    }
}

fn linear(row: usize, runs: usize) -> f64 {
    2. * row as f64 / (runs - 1) as f64 - 1.
}

struct Parameter {
    index: usize,
    nominal: f64,
    fraction: f64,
}

impl Parameter {
    fn at(&self, offset: f64) -> f64 {
        self.nominal * (1. + self.fraction * offset)
    }

    fn resolve(c: &Circuit, part: &Part, runs: usize) -> Result<Self, String> {
        let name = &part.reference;
        let (index, e) = c
            .elements
            .iter()
            .enumerate()
            .find(|(_, e)| e.name.eq_ignore_ascii_case(name))
            .ok_or_else(|| format!("unknown element {name}"))?;
        let nominal = match e.kind {
            Kind::R(x) | Kind::C(x) | Kind::L(x) => x,
            _ => return Err(format!("{name} is not a passive R, L or C")),
        };
        let p = Self {
            index,
            nominal,
            fraction: part.tolerance_pct / 100.,
        };
        if !(p.fraction > 0. && p.fraction < 1. && p.at(-1.) > 0. && p.at(1.).is_finite()) {
            return Err(format!(
                "{name}: tolerance_pct must be in (0,100) and yield finite positive values"
            ));
        }
        // Reject grids finer than the representable spacing at this value.
        let mut last = p.at(-1.);
        let collapsed = (1..runs).any(|i| {
            let current = p.at(linear(i, runs));
            let collapsed = current <= last;
            last = current;
            collapsed
        });
        if collapsed || p.at(-1.) >= nominal || p.at(1.) <= nominal {
            return Err(format!(
                "{name}: tolerance range below numerical resolution"
            ));
        }
        Ok(p)
    }
}

struct Plan {
    circuit: Circuit,
    request: Request,
    parts: Vec<Parameter>,
    check: Check,
}

fn plan(input: &str, backend: Backend) -> Result<Plan, String> {
    if input.len() > MAX_REQUEST_BYTES {
        return Err("study request exceeds 6 MiB".into());
    }
    let mut request: Request =
        serde_json::from_str(input).map_err(|e| format!("invalid study: {e}"))?;
    let settings = &request.study;
    let runs = settings.count()?;
    let circuit = crate::parse_deck(&request.netlist)?;
    if circuit.analyses.len() != 1 {
        return Err("study requires exactly one analysis".into());
    }
    if matches!(circuit.analyses[0], crate::Analysis::Noise { .. }) {
        return Err("noise studies are unsupported; use solve for .noise".into());
    }
    let (samples, matrix) = crate::check_circuit(&circuit, backend)?;
    let total = samples * (runs + 1);
    if total > MAX_SAMPLES
        || total > MAX_TRACE_VALUES / (circuit.nodes.len() + circuit.elements.len())
    {
        return Err(
            "study exceeds sample budget including nominal; reduce runs, grid or circuit size"
                .into(),
        );
    }
    let target = &request.target;
    let matches = |s: &&String| s.eq_ignore_ascii_case(target);
    request.target = match settings.probe {
        Probe::Voltage => circuit.nodes.iter().find(matches),
        Probe::Current => circuit.elements.iter().map(|e| &e.name).find(matches),
    }
    .ok_or_else(|| format!("unknown probe target {target}"))?
    .clone();
    let mut parts = Vec::<Parameter>::new();
    for part in &settings.parts {
        let param = Parameter::resolve(
            &circuit,
            part,
            if matches!(settings.kind, Mode::Sweep) {
                runs
            } else {
                2
            },
        )?;
        if parts.iter().any(|p| p.index == param.index) {
            return Err(format!("duplicate element {}", part.reference));
        }
        parts.push(param);
    }
    let check = Check {
        format: "circuitcraft.study-check/1",
        input_sha256: format!("{:x}", Sha256::digest(input.as_bytes())),
        version: env!("CARGO_PKG_VERSION"),
        runs,
        matrix,
        samples,
    };
    Ok(Plan {
        circuit,
        request,
        parts,
        check,
    })
}

/// Validate the full JSON request, including element bindings and sample budgets.
pub fn check(input: &str) -> Result<Check, String> {
    check_with_backend(input, Backend::Auto)
}

pub fn check_with_backend(input: &str, backend: Backend) -> Result<Check, String> {
    Ok(plan(input, backend)?.check)
}

// Counter-based stream. Each (row, column) is independent of traversal order.
// Keep the high 53 bits so conversion to a binary64 fraction is exact.
fn uniform(seed: u32, row: usize, col: usize) -> f64 {
    let hash = Sha256::new()
        .chain_update(b"circuitcraft.uniform/1")
        .chain_update(seed.to_be_bytes())
        .chain_update((row as u32).to_be_bytes())
        .chain_update((col as u32).to_be_bytes())
        .finalize();
    let bits = u64::from_be_bytes(hash[..8].try_into().unwrap()) >> 11;
    bits as f64 / (1_u64 << 52) as f64 - 1.
}

fn summarize(rows: &[Row]) -> Result<Summary, String> {
    let n = rows.len();
    let mut values: Vec<_> = rows.iter().map(|r| r.value).collect();
    values.sort_by(f64::total_cmp);
    let percentile = |q: f64| {
        let rank = (n - 1) as f64 * q;
        let a = values[rank.floor() as usize];
        let b = values[rank.ceil() as usize];
        a * (1. - rank.fract()) + b * rank.fract()
    };
    // Center on the first value to preserve small spreads on a large bias.
    let mean = values[0]
        + values
            .iter()
            .map(|v| (v - values[0]) / n as f64)
            .sum::<f64>();
    let stddev = values.iter().fold(0_f64, |norm, v| norm.hypot(v - mean)) / (n as f64).sqrt();
    if !mean.is_finite() || !stddev.is_finite() {
        return Err("measurement statistics overflow".into());
    }
    Ok(Summary {
        min: values[0],
        max: values[n - 1],
        mean,
        stddev,
        p05: percentile(0.05),
        p50: percentile(0.5),
        p95: percentile(0.95),
        passed: rows[0]
            .pass
            .map(|_| rows.iter().filter(|r| r.pass == Some(true)).count()),
    })
}

/// Return all rows or an error, never statistics over a silently reduced set.
pub fn solve(input: &str) -> Result<StudyReport, String> {
    solve_with_backend(input, Backend::Auto)
}

pub fn solve_with_backend(input: &str, backend: Backend) -> Result<StudyReport, String> {
    let Plan {
        mut circuit,
        request,
        parts,
        check,
    } = plan(input, backend)?;
    let Settings {
        kind, seed, probe, ..
    } = request.study;
    let mut control = StepControl::for_study();
    let (analyses, matrix) = crate::analyze(&circuit, &mut control, check.matrix.backend)
        .map_err(|e| format!("nominal: {e}"))?;
    let metric = request.study.read(&request.target, &analyses[0])?;
    let nominal = crate::report(&circuit, &request.netlist, analyses, matrix);
    let mut rows = Vec::with_capacity(check.runs);
    for i in 0..check.runs {
        let mut values_si = Vec::with_capacity(parts.len());
        for (j, param) in parts.iter().enumerate() {
            let offset = match kind {
                Mode::Sweep => linear(i, check.runs),
                Mode::Corners => {
                    if i & (1 << j) == 0 {
                        -1.
                    } else {
                        1.
                    }
                }
                Mode::MonteCarlo => uniform(seed.unwrap(), i, j),
            };
            let x = param.at(offset);
            match &mut circuit.elements[param.index].kind {
                Kind::R(v) | Kind::L(v) | Kind::C(v) => *v = x,
                _ => unreachable!("validated passive"),
            }
            values_si.push(x);
        }
        let value = crate::analyze(&circuit, &mut control, matrix.backend)
            .and_then(|(a, _)| request.study.read(&request.target, &a[0]))
            .map_err(|e| format!("study run {} {values_si:?}: {e}", i + 1))?;
        rows.push(Row {
            values_si,
            value,
            pass: request.study.pass(value),
        });
    }
    let unit = match probe {
        Probe::Voltage => "V",
        Probe::Current => "A",
    };
    Ok(StudyReport {
        format: "circuitcraft.study/1",
        input_sha256: check.input_sha256,
        matrix,
        target: request.target,
        study: request.study,
        nominal,
        study_result: Results {
            nominal: metric,
            unit,
            summary: summarize(&rows)?,
            rows,
        },
    })
}
