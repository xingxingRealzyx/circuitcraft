//! SPICE circuit analysis, parameter studies and RV32 functional simulation.
//! Library callers provide inputs in memory. File lookup belongs to the CLI.
mod axis;
mod circuit;
pub mod digital;
mod matrix;
mod parser;
mod solver;
pub mod study;
mod subckt;

use circuit::{Analysis, Circuit, Kind};
pub use matrix::{Backend, DENSE_LIMIT, MAX_UNKNOWNS, MatrixInfo};
use num_complex::Complex64 as C;
use serde::Serialize;
use sha2::{Digest, Sha256};
pub use solver::noise::{NoiseContribution, NoiseSpectrum};
use solver::{Mode, Solver, StepControl};
use std::collections::BTreeMap;

pub const MAX_INPUT_BYTES: usize = 2 * 1024 * 1024;

#[derive(Debug, Serialize)]
pub struct Report {
    pub format: &'static str,
    pub version: &'static str,
    pub title: String,
    pub input_sha256: String,
    pub matrix: MatrixInfo,
    pub temperature_c: f64,
    pub analyses: Vec<AnalysisResult>,
}

#[derive(Debug, Serialize)]
#[serde(tag = "kind", rename_all = "lowercase")]
pub enum AnalysisResult {
    Noise(Box<NoiseSpectrum>),
    Op {
        #[serde(flatten)]
        data: Traces<f64>,
    },
    Dc {
        source: String,
        unit: &'static str,
        values: Vec<f64>,
        #[serde(flatten)]
        data: Traces<f64>,
    },
    Ac {
        frequency_hz: Vec<f64>,
        #[serde(flatten)]
        data: Traces<[f64; 2]>,
    },
    Tran {
        time_s: Vec<f64>,
        #[serde(flatten)]
        data: Traces<f64>,
    },
}

/// Keys preserve node and component spelling. AC samples are [real, imaginary].
#[derive(Debug, Default, Serialize)]
pub struct Traces<T> {
    pub voltages_v: BTreeMap<String, Vec<T>>,
    pub currents_a: BTreeMap<String, Vec<T>>,
}

impl<T> Traces<T> {
    fn push(&mut self, c: &Circuit, x: &[C], currents: Vec<C>, convert: fn(C) -> T) {
        for (node, &v) in c.nodes.iter().zip(x).skip(1) {
            self.voltages_v
                .entry(node.clone())
                .or_default()
                .push(convert(v));
        }
        for (e, i) in c.elements.iter().zip(currents) {
            self.currents_a
                .entry(e.name.clone())
                .or_default()
                .push(convert(i));
        }
    }
}

fn real(z: C) -> f64 {
    z.re
}

struct Run<'a> {
    solver: Solver<'a>,
    op: Option<Vec<C>>,
    remaining: usize,
    control: &'a mut StepControl,
}

impl Run<'_> {
    fn bias(&mut self) -> Result<Vec<C>, String> {
        if let Some(op) = &self.op {
            return Ok(op.clone());
        }
        let x = self
            .solver
            .solve(Mode::Bias, &self.solver.initial())
            .map_err(|s| format!("operating point: {s}"))?;
        self.op = Some(x.clone());
        Ok(x)
    }

    fn reserve(&mut self, count: usize) -> Result<(), String> {
        self.remaining = self
            .remaining
            .checked_sub(count)
            .ok_or("report exceeds sample budget")?;
        Ok(())
    }

    fn analyze(&mut self, analysis: &Analysis) -> Result<AnalysisResult, String> {
        self.solver.check_returns(matches!(
            analysis,
            Analysis::Ac { .. } | Analysis::Noise { .. }
        ))?;
        let circuit = self.solver.circuit;
        match *analysis {
            Analysis::Op => {
                self.reserve(1)?;
                let mut data = Traces::default();
                let x = self.bias()?;
                data.push(circuit, &x, self.solver.currents(Mode::Bias, &x)?, real);
                Ok(AnalysisResult::Op { data })
            }
            Analysis::Dc {
                ref source,
                start,
                stop,
                step,
            } => {
                let values = axis::sweep(start, stop, step)?;
                self.reserve(values.len())?;
                let unit = if circuit
                    .elements
                    .iter()
                    .any(|e| e.name == *source && matches!(e.kind, Kind::V(_)))
                {
                    "V"
                } else {
                    "A"
                };
                let mut data = Traces::default();
                let mut x = self.solver.initial();
                for &v in &values {
                    let mode = Mode::Dc(source, v);
                    x = self
                        .solver
                        .solve(mode, &x)
                        .map_err(|s| format!("{source}={v} {unit}: {s}"))?;
                    data.push(circuit, &x, self.solver.currents(mode, &x)?, real);
                }
                Ok(AnalysisResult::Dc {
                    source: source.clone(),
                    unit,
                    values,
                    data,
                })
            }
            Analysis::Noise {
                probe,
                scale,
                count,
                start,
                stop,
            } => {
                let frequency_hz = axis::noise_frequencies(scale, count, start, stop)?;
                self.reserve(frequency_hz.len())?;
                let bias = if self.solver.needs_ac_bias() {
                    self.bias()?
                } else {
                    self.solver.initial()
                };
                let noise = self.solver.noise(probe, &bias, frequency_hz)?;
                Ok(AnalysisResult::Noise(Box::new(noise)))
            }
            Analysis::Ac {
                scale,
                count,
                start,
                stop,
            } => {
                let frequency_hz = axis::frequencies(scale, count, start, stop)?;
                self.reserve(frequency_hz.len())?;
                // Only nonlinear models need a DC linearization. A capacitor
                // divider can have a unique phasor solution without a DC path.
                let bias = if self.solver.needs_ac_bias() {
                    self.bias()?
                } else {
                    self.solver.initial()
                };
                let mut data = Traces::default();
                for &f in &frequency_hz {
                    let mode = Mode::Ac(f, &bias);
                    let x = self
                        .solver
                        .solve(mode, &bias)
                        .map_err(|s| format!("{f} Hz: {s}"))?;
                    data.push(circuit, &x, self.solver.currents(mode, &x)?, |v| {
                        [v.re, v.im]
                    });
                }
                Ok(AnalysisResult::Ac { frequency_hz, data })
            }
            Analysis::Tran { step, stop } => {
                let time_s = axis::times(circuit, step, stop)?;
                self.reserve(time_s.len())?;
                let mut last = self.bias()?;
                let mut data = Traces::default();
                data.push(
                    circuit,
                    &last,
                    self.solver.currents(Mode::Bias, &last)?,
                    real,
                );
                self.control.restart();
                for pair in time_s.windows(2) {
                    let (t0, t) = (pair[0], pair[1]);
                    let (next, currents) = self
                        .solver
                        .advance(t0, t, &last, self.control)
                        .map_err(|s| format!("t={t} s: {s}"))?;
                    data.push(circuit, &next, currents, real);
                    last = next;
                }
                Ok(AnalysisResult::Tran { time_s, data })
            }
        }
    }
}

fn parse_deck(netlist: &str) -> Result<Circuit, String> {
    if netlist.len() > MAX_INPUT_BYTES {
        return Err("netlist exceeds 2 MiB".into());
    }
    parser::parse(&subckt::expand(netlist)?)
}

#[derive(Debug, Serialize)]
pub struct Check {
    pub format: &'static str,
    pub input_sha256: String,
    pub matrix: MatrixInfo,
    pub nodes: usize,
    pub elements: usize,
    pub samples: usize,
}

/// Validate syntax, hierarchy and resource limits without solving a bias point.
pub fn check(netlist: &str) -> Result<Check, String> {
    check_with_backend(netlist, Backend::Auto)
}

/// Preflight against a specific solver's matrix budget.
pub fn check_with_backend(netlist: &str, backend: Backend) -> Result<Check, String> {
    let c = parse_deck(netlist)?;
    let (samples, matrix) = check_circuit(&c, backend)?;
    Ok(Check {
        format: "circuitcraft.check/1",
        input_sha256: format!("{:x}", Sha256::digest(netlist.as_bytes())),
        matrix,
        nodes: c.nodes.len(),
        elements: c.elements.len(),
        samples,
    })
}

fn check_circuit(c: &Circuit, backend: Backend) -> Result<(usize, MatrixInfo), String> {
    let matrix = Solver::new(c, backend)?.matrix;
    let mut samples = 0;
    for analysis in &c.analyses {
        samples += match *analysis {
            Analysis::Op => 1,
            Analysis::Dc {
                start, stop, step, ..
            } => axis::sweep(start, stop, step)?.len(),
            Analysis::Noise {
                scale,
                count,
                start,
                stop,
                ..
            } => axis::noise_frequencies(scale, count, start, stop)?.len(),
            Analysis::Ac {
                scale,
                count,
                start,
                stop,
            } => axis::frequencies(scale, count, start, stop)?.len(),
            Analysis::Tran { step, stop } => axis::times(c, step, stop)?.len(),
        };
        if samples > budget(c) {
            return Err("report exceeds sample budget".into());
        }
    }
    Ok((samples, matrix))
}

fn budget(c: &Circuit) -> usize {
    axis::MAX_POINTS.min(2_000_000 / (c.nodes.len() + c.elements.len()))
}

/// Run all directives or return a diagnostic. Failed runs never return partial data.
pub fn solve(netlist: &str) -> Result<Report, String> {
    solve_with_backend(netlist, Backend::Auto)
}

/// Solve the original bytes without rewriting the netlist or its digest.
pub fn solve_with_backend(netlist: &str, backend: Backend) -> Result<Report, String> {
    let c = parse_deck(netlist)?;
    let (analyses, matrix) = analyze(&c, &mut StepControl::new(), backend)?;
    Ok(report(&c, netlist, analyses, matrix))
}

fn analyze(
    c: &Circuit,
    control: &mut StepControl,
    backend: Backend,
) -> Result<(Vec<AnalysisResult>, MatrixInfo), String> {
    let solver = Solver::new(c, backend)?;
    let mut run = Run {
        solver,
        op: None,
        control,
        remaining: budget(c),
    };
    let mut analyses = Vec::new();
    for (i, analysis) in c.analyses.iter().enumerate() {
        analyses.push(
            run.analyze(analysis)
                .map_err(|s| format!("analysis {}: {s}", i + 1))?,
        );
    }
    Ok((analyses, run.solver.matrix))
}

fn report(c: &Circuit, netlist: &str, analyses: Vec<AnalysisResult>, matrix: MatrixInfo) -> Report {
    Report {
        format: "circuitcraft.result/1",
        version: env!("CARGO_PKG_VERSION"),
        title: c.title.clone(),
        input_sha256: format!("{:x}", Sha256::digest(netlist.as_bytes())),
        temperature_c: solver::TEMP_C,
        matrix,
        analyses,
    }
}
