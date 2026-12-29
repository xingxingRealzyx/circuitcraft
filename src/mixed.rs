//! Clocked two-state digital control coupled to the transient SPICE solver.
//! One clock period is simulated at a time. Device state and the integrator's
//! trial budget are carried through every boundary, including DAC edges.
mod logic;
mod schedule;

use crate::circuit::Source;
use crate::{Analysis, Backend, C, Circuit, Kind, MatrixInfo, Mode, Solver, StepControl, Traces};
use logic::Logic;
use schedule::Schedule;
use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};
use std::collections::{BTreeMap, HashSet};

pub const MAX_REQUEST_BYTES: usize = 3 * crate::MAX_INPUT_BYTES;
const MAX_SIGNALS: usize = 1024;

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Request {
    netlist: String,
    period_s: f64,
    transition_s: Option<f64>,
    #[serde(default)]
    inputs: Vec<Adc>,
    #[serde(default)]
    registers: Vec<Register>,
    #[serde(default)]
    gates: Vec<Gate>,
    #[serde(default)]
    outputs: Vec<Dac>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Adc {
    name: String,
    node: String,
    reference: Option<String>,
    low_v: f64,
    high_v: f64,
    #[serde(default)]
    initial: bool,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Register {
    name: String,
    input: String,
    enable: Option<String>,
    reset: Option<String>,
    #[serde(default)]
    initial: bool,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Gate {
    name: String,
    op: Op,
    inputs: Vec<String>,
}

#[derive(Deserialize, Clone, Copy)]
#[serde(rename_all = "lowercase")]
enum Op {
    Not,
    And,
    Nand,
    Or,
    Nor,
    Xor,
    Xnor,
    Mux,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Dac {
    source: String,
    signal: String,
    low: f64,
    high: f64,
}

#[derive(Debug, Serialize)]
pub struct Check {
    pub format: &'static str,
    pub version: &'static str,
    pub input_sha256: String,
    pub matrix: MatrixInfo,
    pub samples: usize,
    pub ticks: usize,
    pub signals: usize,
    pub drivers: usize,
}

#[derive(Debug, Serialize)]
pub struct MixedReport {
    pub format: &'static str,
    pub version: &'static str,
    pub input_sha256: String,
    pub matrix: MatrixInfo,
    pub temperature_c: f64,
    pub title: String,
    pub time_s: Vec<f64>,
    #[serde(flatten)]
    pub analog: Traces<f64>,
    /// Digital tick i samples analog row tick_indices[i]. At that instant the
    /// new command is valid but its finite analog transition has not started.
    pub tick_indices: Vec<usize>,
    pub digital: BTreeMap<String, Vec<bool>>,
}

struct Driver {
    index: usize,
    signal: usize,
    previous: f64,
    low: f64,
    high: f64,
}

fn source(c: &mut Circuit, index: usize) -> Result<&mut Source, String> {
    let element = &mut c.elements[index];
    match &mut element.kind {
        Kind::V(src) | Kind::I(src) => Ok(src),
        _ => Err(format!(
            "DAC {} needs an independent V or I source",
            element.name
        )),
    }
}

impl Driver {
    fn compile(c: &mut Circuit, logic: &Logic, dac: Dac) -> Result<Self, String> {
        let index = c
            .elements
            .iter()
            .position(|e| e.name.eq_ignore_ascii_case(&dac.source))
            .ok_or_else(|| format!("unknown DAC source {}", dac.source))?;
        let s = source(c, index)?;
        if s.has_waveform() || s.ac != C::ZERO {
            return Err(format!("DAC {} needs a DC-only source", dac.source));
        }
        if dac.low >= dac.high || !(dac.high - dac.low).is_finite() {
            return Err(format!(
                "DAC {} needs low < high with finite span",
                dac.source
            ));
        }
        let on_rail = |v: f64| (s.dc - v).abs() <= 8. * f64::EPSILON * v.abs();
        if !on_rail(dac.low) && !on_rail(dac.high) {
            return Err(format!("DAC {} DC bias must equal low or high", dac.source));
        }
        Ok(Self {
            index,
            signal: logic.resolve(&dac.signal)?,
            previous: s.dc,
            low: dac.low,
            high: dac.high,
        })
    }

    fn drive(&mut self, c: &mut Circuit, logic: &Logic, now: f64, end: f64) -> Result<(), String> {
        let s = source(c, self.index)?;
        let next = if logic.value(self.signal) {
            self.high
        } else {
            self.low
        };
        s.pwl.clear();
        if next != self.previous {
            s.pwl.extend([(now, self.previous), (end, next)]);
        } else {
            s.dc = next;
        }
        self.previous = next;
        Ok(())
    }
}

struct Plan {
    c: Circuit,
    logic: Logic,
    drivers: Vec<Driver>,
    schedule: Schedule,
    check: Check,
}

fn prepare(input: &str, backend: Backend) -> Result<Plan, String> {
    if input.len() > MAX_REQUEST_BYTES {
        return Err("mixed request exceeds 6 MiB".into());
    }
    let r: Request = serde_json::from_str(input).map_err(|e| format!("mixed request: {e}"))?;
    let signals = r.inputs.len() + r.registers.len() + r.gates.len();
    if signals == 0 || signals + r.outputs.len() > MAX_SIGNALS {
        return Err(format!(
            "mixed requires at least one signal and at most {MAX_SIGNALS} signals and drivers"
        ));
    }
    let mut c = crate::parse_deck(&r.netlist)?;
    if c.elements.iter().any(|e| matches!(e.kind, Kind::T { .. })) {
        return Err("mixed does not support delayed transmission lines".into());
    }
    let logic = Logic::compile(&r, &c)?;
    let transition = match r.transition_s {
        Some(t) => t,
        None if r.outputs.is_empty() => r.period_s,
        None => return Err("DAC outputs require transition_s".into()),
    };
    let mut drivers = Vec::new();
    let mut assigned = HashSet::new();
    for dac in r.outputs {
        let driver = Driver::compile(&mut c, &logic, dac)?;
        if !assigned.insert(driver.index) {
            return Err(format!(
                "multiple DAC drivers for {}",
                c.elements[driver.index].name
            ));
        }
        drivers.push(driver);
    }
    let [Analysis::Tran { step, stop }] = c.analyses.as_slice() else {
        return Err("mixed requires exactly one .tran analysis".into());
    };
    let solver = Solver::new(&c, backend)?;
    solver.check_returns(false)?;
    let schedule = Schedule::new(&c, *step, *stop, r.period_s, transition)?;
    let samples = schedule.times.len();
    let ticks = schedule.ticks.len();
    if samples * (c.nodes.len() + c.elements.len()) + ticks * signals > 2_000_000 {
        return Err("mixed report exceeds sample budget".into());
    }
    let check = Check {
        format: "circuitcraft.mixed-check/1",
        version: env!("CARGO_PKG_VERSION"),
        input_sha256: format!("{:x}", Sha256::digest(input.as_bytes())),
        matrix: solver.matrix,
        samples,
        ticks,
        signals,
        drivers: drivers.len(),
    };
    Ok(Plan {
        c,
        logic,
        drivers,
        schedule,
        check,
    })
}

pub fn check(input: &str) -> Result<Check, String> {
    check_with_backend(input, Backend::Auto)
}

/// Validate connections, combinational order, return paths and sample limits.
pub fn check_with_backend(input: &str, backend: Backend) -> Result<Check, String> {
    Ok(prepare(input, backend)?.check)
}

pub fn solve(input: &str) -> Result<MixedReport, String> {
    solve_with_backend(input, Backend::Auto)
}

/// Run one sampled-data transient from the declared source biases.
pub fn solve_with_backend(input: &str, backend: Backend) -> Result<MixedReport, String> {
    let Plan {
        mut c,
        mut logic,
        mut drivers,
        schedule,
        check,
    } = prepare(input, backend)?;
    let mut analog = Traces::default();
    let solver = Solver::new(&c, backend)?;
    let mut state = solver
        .solve(Mode::Bias, &solver.initial())
        .map_err(|e| format!("mixed operating point: {e}"))?;
    analog.push(
        &c,
        &state,
        solver.currents(Mode::Bias, &state)?,
        crate::real,
    );
    let mut control = StepControl::new();
    let times = schedule.times;
    for (tick, &i) in schedule.ticks.iter().enumerate() {
        logic.tick(&state)?;
        let last = schedule
            .ticks
            .get(tick + 1)
            .copied()
            .unwrap_or(times.len() - 1);
        if i == last {
            break;
        }
        for driver in &mut drivers {
            driver.drive(&mut c, &logic, times[i], schedule.ends[tick])?;
        }
        // Only independent source values have changed. Branch, charge and
        // internal device states retain their indices across solver views.
        let solver = Solver::new(&c, backend)?;
        for pair in times[i..=last].windows(2) {
            let (next, currents) = solver
                .advance(pair[0], pair[1], &state, &mut control)
                .map_err(|e| format!("mixed tick {tick}, t={} s: {e}", pair[1]))?;
            analog.push(&c, &next, currents, crate::real);
            state = next;
        }
    }
    Ok(MixedReport {
        format: "circuitcraft.mixed/1",
        version: check.version,
        input_sha256: check.input_sha256,
        matrix: check.matrix,
        temperature_c: c.temperature_c,
        title: c.title,
        time_s: times,
        analog,
        tick_indices: schedule.ticks,
        digital: logic.traces(),
    })
}
