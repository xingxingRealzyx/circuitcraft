//! Selective transient capture. Keep the full MNA state between steps but
//! allocate report memory only for explicit public probes.
use crate::{Analysis, Backend, Circuit, MatrixInfo, Solver, StepControl, Traces, axis};
use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};

#[derive(Clone, Copy, Default, Debug, Serialize, Deserialize, PartialEq)]
#[serde(rename_all = "snake_case")]
pub enum Integration {
    #[default]
    TrBdf2,
    Gear,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Request {
    netlist: String,
    #[serde(default)]
    integration: Integration,
    #[serde(default)]
    max_internal_step_s: Option<f64>,
    #[serde(default)]
    voltages: Vec<String>,
    #[serde(default)]
    currents: Vec<String>,
}

#[derive(Serialize, Debug)]
pub struct Check {
    pub format: &'static str,
    pub version: &'static str,
    pub input_sha256: String,
    pub netlist_sha256: String,
    pub matrix: MatrixInfo,
    pub temperature_c: f64,
    pub samples: usize,
    pub integration: Integration,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub max_internal_step_s: Option<f64>,
    pub voltages: Vec<String>,
    pub currents: Vec<String>,
}
#[derive(Serialize, Debug)]
pub struct Report {
    pub format: &'static str,
    pub check: Check,
    pub time_s: Vec<f64>,
    #[serde(flatten)]
    pub traces: Traces<f64>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub diagnostics: Option<GearDiagnostics>,
}

struct Plan {
    circuit: Circuit,
    indices: [Vec<usize>; 2],
    times: Vec<f64>,
    check: Check,
}

fn plan(text: &str, backend: Backend) -> Result<Plan, String> {
    if text.len() > crate::study::MAX_REQUEST_BYTES {
        return Err("trace request exceeds 6 MiB".into());
    }
    let mut r: Request =
        serde_json::from_str(text).map_err(|e| format!("invalid trace request: {e}"))?;
    if let Some(max) = r.max_internal_step_s
        && (r.integration != Integration::Gear || max <= 0. || !max.is_finite())
    {
        return Err("max_internal_step_s requires Gear and a positive finite step".into());
    }
    let count = r.voltages.len() + r.currents.len();
    if !(1..=1024).contains(&count) {
        return Err("trace needs 1..1024 public probes".into());
    }
    let circuit = crate::parse_deck(&r.netlist)?;
    let [Analysis::Tran { step, stop }] = circuit.analyses.as_slice() else {
        return Err("trace needs exactly one .tran".into());
    };
    let matrix = {
        let solver = Solver::new(&circuit, backend)?;
        solver.check_returns(false)?;
        solver.matrix
    };
    if r.max_internal_step_s.is_some_and(|h| stop / h > 6_000_000.) {
        return Err("Gear integration budget exceeded".into());
    }
    let times = axis::times(&circuit, *step, *stop)?;
    if count * times.len() > 2_000_000 {
        return Err("trace exceeds probe sample budget".into());
    }
    let indices = [
        resolve(&mut r.voltages, circuit.nodes.iter())?,
        resolve(&mut r.currents, circuit.elements.iter().map(|e| &e.name))?,
    ];
    let check = Check {
        format: "circuitcraft.trace-check/1",
        version: env!("CARGO_PKG_VERSION"),
        input_sha256: format!("{:x}", Sha256::digest(text.as_bytes())),
        netlist_sha256: format!("{:x}", Sha256::digest(r.netlist.as_bytes())),
        matrix,
        temperature_c: circuit.temperature_c,
        samples: times.len(),
        integration: r.integration,
        max_internal_step_s: r.max_internal_step_s,
        voltages: r.voltages,
        currents: r.currents,
    };
    Ok(Plan {
        circuit,
        indices,
        times,
        check,
    })
}

fn resolve<'a>(
    names: &mut [String],
    keys: impl Iterator<Item = &'a String>,
) -> Result<Vec<usize>, String> {
    let mut lookup: std::collections::HashMap<_, _> = keys
        .enumerate()
        .filter(|(_, k)| *k != "0" && !k.starts_with('@'))
        .map(|(index, key)| (key.to_ascii_lowercase(), (index, key)))
        .collect();
    names
        .iter_mut()
        .map(|name| {
            let (index, key) = lookup
                .remove(&name.to_ascii_lowercase())
                .ok_or_else(|| format!("unknown, internal or duplicate trace probe {name}"))?;
            name.clone_from(key);
            Ok(index)
        })
        .collect()
}

pub fn check(input: &str) -> Result<Check, String> {
    check_with_backend(input, Backend::Auto)
}
pub fn check_with_backend(input: &str, backend: Backend) -> Result<Check, String> {
    Ok(plan(input, backend)?.check)
}
pub fn solve(input: &str) -> Result<Report, String> {
    solve_with_backend(input, Backend::Auto)
}
pub fn solve_with_backend(input: &str, backend: Backend) -> Result<Report, String> {
    let Plan {
        circuit,
        indices: [v, i],
        times,
        check,
    } = plan(input, backend)?;
    let (mut voltages, mut currents) = (vec![Vec::new(); v.len()], vec![Vec::new(); i.len()]);
    let solver = Solver::new(&circuit, backend)?;
    let capture = |x: &[num_complex::Complex64], a: Vec<num_complex::Complex64>| {
        for (trace, &k) in voltages.iter_mut().zip(&v) {
            trace.push(x[k].re);
        }
        for (trace, &k) in currents.iter_mut().zip(&i) {
            trace.push(a[k].re);
        }
    };
    let diagnostics = match check.integration {
        Integration::TrBdf2 => {
            solver.transient(&times, &mut StepControl::new(), capture)?;
            None
        }
        Integration::Gear => Some(solver.gear(&times, check.max_internal_step_s, capture)?),
    };
    let traces = Traces {
        voltages_v: check.voltages.iter().cloned().zip(voltages).collect(),
        currents_a: check.currents.iter().cloned().zip(currents).collect(),
    };
    Ok(Report {
        diagnostics,
        format: "circuitcraft.trace/1",
        check,
        time_s: times,
        traces,
    })
}

#[derive(Default, Debug, Serialize)]
pub struct GearDiagnostics {
    pub trials: usize,
    pub accepted: usize,
    pub newton_retries: usize,
    pub error_rejections: usize,
    pub event_splits: usize,
    pub first_order_steps: usize,
    pub smallest_step_s: f64,
    pub largest_step_s: f64,
    pub max_scaled_error: f64,
    pub symbolic_reuses: usize,
    pub last_newton_retry: Option<String>,
}
