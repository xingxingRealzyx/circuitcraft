//! Parameter studies on parsed instances. Shared model declarations stay intact.
//! Only the nominal waveform and one scalar per run survive.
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
    Temperature,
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
    #[serde(rename = "output_noise_rms")]
    OutputNoiseRms,
    #[serde(rename = "input_noise_rms")]
    InputNoiseRms,
}

#[derive(Debug, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Part {
    pub reference: String,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub parameter: Option<String>,
    pub tolerance_pct: f64,
}

#[derive(Debug, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Settings {
    pub kind: Mode,
    #[serde(default)]
    pub parts: Vec<Part>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub temperatures_c: Option<Vec<f64>>,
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
    #[serde(skip_serializing_if = "Option::is_none")]
    pub temperature_c: Option<f64>,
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
        if matches!(self.kind, Mode::Temperature) {
            let list = self.temperatures_c.as_deref().unwrap_or(&[]);
            if !(2..=101).contains(&list.len())
                || list.iter().any(|t| !(-100.0..=300.0).contains(t))
                || list.windows(2).any(|pair| pair[0] >= pair[1])
                || !self.parts.is_empty()
                || self.points.is_some()
                || self.samples.is_some()
                || self.seed.is_some()
            {
                return Err("temperature requires 2..101 increasing temperatures_c in -100..300 C and no part variations".into());
            }
            return Ok(list.len());
        } else if self.temperatures_c.is_some() {
            return Err("temperatures_c requires a temperature study".into());
        }
        match (
            self.kind,
            self.parts.len(),
            self.points,
            self.samples,
            self.seed,
        ) {
            (Mode::Temperature, ..) => unreachable!(),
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
            AnalysisResult::Noise(n) => match self.measure {
                Measure::OutputNoiseRms => Ok(n.output_rms_v),
                Measure::InputNoiseRms => n
                    .input_rms
                    .ok_or_else(|| "input noise undefined at zero gain".into()),
                _ => Err("noise requires an RMS measurement".into()),
            },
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
                Measure::InputNoiseRms | Measure::OutputNoiseRms => {
                    return Err("expected .noise".into());
                }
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
    nominal: f64,
    fraction: f64,
}

impl Parameter {
    fn at(&self, offset: f64) -> f64 {
        self.nominal * (1. + self.fraction * offset)
    }

    fn resolve(nominal: f64, part: &Part, runs: usize) -> Result<Self, String> {
        let name = &part.reference;
        let p = Self {
            nominal,
            fraction: part.tolerance_pct / 100.,
        };
        if !(p.fraction > 0. && p.fraction < 1. && p.at(-1.) != 0. && p.at(1.).is_finite()) {
            return Err(format!(
                "{name}: tolerance_pct must be in (0,100) and yield finite nonzero values"
            ));
        }
        // Negative biases and signed MOS thresholds keep their polarity.
        let mut last = p.at(-1.).abs();
        let collapsed = (1..runs).any(|i| {
            let current = p.at(linear(i, runs)).abs();
            let collapsed = current <= last;
            last = current;
            collapsed
        });
        if collapsed || p.at(-1.).abs() >= nominal.abs() || p.at(1.).abs() <= nominal.abs() {
            return Err(format!(
                "{name}: tolerance range below numerical resolution"
            ));
        }
        Ok(p)
    }
}

// Work in the units of the input model, then derive solver coefficients
// once per instance. VTO is signed, GBW is in Hz and IS is specified at 27 C.
#[derive(Clone)]
struct Device {
    kind: Kind,
    gbw: f64,
    vto: f64,
}

impl Device {
    fn slot(&mut self, key: &str) -> Option<&mut f64> {
        Some(match (&mut self.kind, key) {
            (Kind::R(x) | Kind::L(x) | Kind::C(x), "value") => x,
            (Kind::Saturable(core), "value") => &mut core.l0,
            (Kind::Saturable(core), "iknee") => &mut core.knee,
            (Kind::V(s) | Kind::I(s), "dc") => &mut s.dc,
            (Kind::S { model, .. }, "ron") => &mut model.ron,
            (Kind::S { model, .. }, "roff") => &mut model.roff,
            (Kind::D(d), "is") => &mut d.is,
            (Kind::D(d), "n") => &mut d.n,
            (Kind::D(d), "rs") => &mut d.rs,
            (Kind::Q { model, .. }, "bf") => &mut model.bf,
            (Kind::Q { model, .. }, "br") => &mut model.br,
            (Kind::M { model, .. }, "beta") => &mut model.beta,
            (Kind::M { .. }, "vto") => &mut self.vto,
            (Kind::M { model, .. }, "lambda") => &mut model.lambda,
            (Kind::A { model, .. }, "aol") => &mut model.gain,
            (Kind::A { .. }, "gbw") => &mut self.gbw,
            (Kind::A { model, .. }, "rout") => &mut model.rout,
            (Kind::A { model, .. }, "en") => &mut model.en,
            (Kind::A { model, .. }, "in") => &mut model.input_noise,
            (Kind::A { model, .. }, "fcorner") => &mut model.corner,
            _ => return None,
        })
    }

    fn finish(mut self, temp: f64) -> Result<Kind, String> {
        match &mut self.kind {
            Kind::D(d) => {
                *d = d.at_temperature(temp)?;
                if d.n * d.vt == 0. || (d.rs > 0. && !(1. / d.rs).is_finite()) {
                    return Err("diode coefficient out of range".into());
                }
            }
            Kind::A { model, .. } => {
                model.tau = (model.gain / self.gbw) / std::f64::consts::TAU;
                if !(model.tau > 0. && model.tau.is_finite()) {
                    return Err("OPAMP time constant out of range".into());
                }
            }
            Kind::Saturable(c) if c.l0 * c.floor <= 0. || !(c.knee * c.l0).is_finite() => {
                return Err("inductor flux out of range".into());
            }
            Kind::M { model, .. } => model.threshold = model.sign * self.vto,
            Kind::S { model, .. }
                if !(1. / model.ron).is_finite() || !(1. / model.roff).is_finite() =>
            {
                return Err("switch conductance out of range".into());
            }
            _ => {}
        }
        Ok(self.kind)
    }
}

struct Instance {
    index: usize,
    device: Device,
    series: Option<usize>,
    columns: Vec<(usize, String)>,
}

impl Instance {
    fn bind(c: &Circuit, index: usize, reference: Option<&Circuit>) -> Result<Self, String> {
        let e = &c.elements[index];
        let mut device = Device {
            kind: e.kind.clone(),
            gbw: 0.,
            vto: 0.,
        };
        let mut series = None;
        match &mut device.kind {
            Kind::V(s) | Kind::I(s) => {
                if s.has_waveform()
                    || matches!(&c.analyses[0], crate::Analysis::Dc { source, .. } if source.eq_ignore_ascii_case(&e.name))
                {
                    return Err(format!(
                        "{}: DC variation conflicts with waveform or .dc sweep",
                        e.name
                    ));
                }
            }
            Kind::D(d) => {
                if let Some(raw) = reference {
                    let Kind::D(original) = raw.elements[index].kind else {
                        unreachable!()
                    };
                    *d = original;
                }
                if d.rs > 0. {
                    let label = format!("@Rs:{}", e.name);
                    series = Some(
                        c.elements
                            .iter()
                            .position(|item| item.name == label)
                            .ok_or("missing diode series branch")?,
                    );
                }
            }
            Kind::A { model, .. } => {
                device.gbw = (model.gain / std::f64::consts::TAU) / model.tau;
            }
            Kind::M { model, .. } => device.vto = model.sign * model.threshold,
            _ => {}
        }
        Ok(Self {
            index,
            device,
            series,
            columns: Vec::new(),
        })
    }

    fn variant(&self, values: &[f64], temp: f64) -> Result<Kind, String> {
        let mut device = self.device.clone();
        for (column, key) in &self.columns {
            *device.slot(key).expect("validated parameter") = values[*column];
        }
        device.finish(temp)
    }
}

fn bindings(
    c: &Circuit,
    r: &Request,
    points: usize,
) -> Result<(Vec<Instance>, Vec<Parameter>), String> {
    let mut instances = Vec::<Instance>::new();
    let mut parts = Vec::new();
    let mut reference = None;
    for (column, part) in r.study.parts.iter().enumerate() {
        let name = &part.reference;
        if name.starts_with('@') {
            return Err("internal branches are reserved".into());
        }
        let index = c
            .elements
            .iter()
            .position(|e| e.name.eq_ignore_ascii_case(name))
            .ok_or_else(|| format!("unknown element {name}"))?;
        if matches!(c.elements[index].kind, Kind::D(_))
            && c.temperature_c != crate::solver::TEMP_C
            && reference.is_none()
        {
            let flat = crate::subckt::expand(&r.netlist)?;
            reference = Some(crate::parser::parse_at(&flat, Some(crate::solver::TEMP_C))?);
        }
        let binding = if let Some(pos) = instances.iter().position(|v| v.index == index) {
            &mut instances[pos]
        } else {
            instances.push(Instance::bind(c, index, reference.as_ref())?);
            instances.last_mut().unwrap()
        };
        let key = part
            .parameter
            .as_deref()
            .unwrap_or("value")
            .to_ascii_lowercase();
        if binding.columns.iter().any(|(_, k)| k == &key) {
            return Err(format!("duplicate parameter {name}.{key}"));
        }
        let nominal = *binding
            .device
            .slot(&key)
            .ok_or_else(|| format!("unsupported parameter {name}.{key}"))?;
        if matches!(key.as_str(), "en" | "in" | "fcorner")
            && !matches!(c.analyses[0], crate::Analysis::Noise { .. })
        {
            return Err(format!("{name}.{key} requires .noise"));
        }
        if key == "gbw"
            && matches!(
                c.analyses[0],
                crate::Analysis::Op | crate::Analysis::Dc { .. }
            )
        {
            return Err(format!("{name}.gbw requires .ac, .noise or .tran"));
        }
        parts.push(Parameter::resolve(nominal, part, points)?);
        binding.columns.push((column, key));
    }
    // Check derived coefficients even for a randomly sampled study. The
    // largest per-instance grid is 64 combinations, independent of run count.
    let mut values = vec![0.; parts.len()];
    for binding in &instances {
        for mask in 0usize..1 << binding.columns.len() {
            for (j, (col, _)) in binding.columns.iter().enumerate() {
                values[*col] = parts[*col].at(if mask & (1 << j) == 0 { -1. } else { 1. });
            }
            binding
                .variant(&values, c.temperature_c)
                .map_err(|e| format!("{}: {e}", c.elements[binding.index].name))?;
        }
    }
    Ok((instances, parts))
}

struct Plan {
    circuit: Circuit,
    request: Request,
    instances: Vec<Instance>,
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
    let noise = matches!(
        settings.measure,
        Measure::InputNoiseRms | Measure::OutputNoiseRms
    );
    if let crate::Analysis::Noise {
        probe, start, stop, ..
    } = circuit.analyses[0]
    {
        if !noise || start >= stop {
            return Err(
                "noise study needs a nonzero bandwidth and input_noise_rms or output_noise_rms"
                    .into(),
            );
        }
        let valid = if matches!(settings.measure, Measure::InputNoiseRms) {
            let drive = &circuit.elements[probe.source];
            request.target.eq_ignore_ascii_case(&drive.name)
                && matches!(
                    (&drive.kind, settings.probe),
                    (Kind::V(_), Probe::Voltage) | (Kind::I(_), Probe::Current)
                )
        } else {
            request
                .target
                .eq_ignore_ascii_case(&circuit.nodes[probe.output])
                && matches!(settings.probe, Probe::Voltage)
        };
        if !valid {
            return Err("noise target or units do not match .noise probe or source".into());
        }
    } else if noise {
        return Err("noise measurement requires .noise".into());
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
    if let Some(temps) = &settings.temperatures_c {
        let flat = crate::subckt::expand(&request.netlist)?;
        if flat.len().saturating_mul(runs) > 64 * 1024 * 1024 {
            return Err("temperature sweep expansion budget exceeded".into());
        }
        for &temp in temps {
            crate::parser::parse_at(&flat, Some(temp)).map_err(|e| format!("{temp} C: {e}"))?;
        }
    }
    let target = &request.target;
    if target.starts_with('@') {
        return Err("internal probes are reserved".into());
    }
    let matches = |s: &&String| s.eq_ignore_ascii_case(target);
    request.target = if matches!(settings.measure, Measure::InputNoiseRms) {
        circuit.elements.iter().map(|e| &e.name).find(matches)
    } else {
        match settings.probe {
            Probe::Voltage => circuit.nodes.iter().find(matches),
            Probe::Current => circuit.elements.iter().map(|e| &e.name).find(matches),
        }
    }
    .ok_or_else(|| format!("unknown probe target {target}"))?
    .clone();
    let points = if matches!(settings.kind, Mode::Sweep) {
        runs
    } else {
        2
    };
    let (instances, parts) = bindings(&circuit, &request, points)?;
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
        instances,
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
        instances,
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
    let expanded = if matches!(kind, Mode::Temperature) {
        Some(crate::subckt::expand(&request.netlist)?)
    } else {
        None
    };
    for i in 0..check.runs {
        let temperature_c = request.study.temperatures_c.as_ref().map(|temps| temps[i]);
        if let Some(flat) = &expanded {
            circuit = crate::parser::parse_at(flat, temperature_c)?;
        }
        let mut values_si = Vec::with_capacity(parts.len());
        for (j, param) in parts.iter().enumerate() {
            let offset = match kind {
                Mode::Temperature => unreachable!(),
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
            values_si.push(param.at(offset));
        }
        for binding in &instances {
            let kind = binding
                .variant(&values_si, circuit.temperature_c)
                .map_err(|e| format!("study run {} {values_si:?}: {e}", i + 1))?;
            if let (Some(k), Kind::D(d)) = (binding.series, &kind) {
                circuit.elements[k].kind = Kind::R(d.rs);
            }
            circuit.elements[binding.index].kind = kind;
        }
        let value = crate::analyze(&circuit, &mut control, matrix.backend)
            .and_then(|(a, _)| request.study.read(&request.target, &a[0]))
            .map_err(|e| {
                format!(
                    "study run {} {values_si:?} at {} C: {e}",
                    i + 1,
                    circuit.temperature_c
                )
            })?;
        rows.push(Row {
            temperature_c,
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
