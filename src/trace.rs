//! Selective transient capture. Keep the full MNA state between steps but
//! allocate report memory only for explicit public probes.
use crate::{Analysis, Backend, Circuit, MatrixInfo, Solver, StepControl, Traces, axis};
use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Request {
    netlist: String,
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
    solver.transient(&times, &mut StepControl::new(), |x, a| {
        for (trace, &k) in voltages.iter_mut().zip(&v) {
            trace.push(x[k].re);
        }
        for (trace, &k) in currents.iter_mut().zip(&i) {
            trace.push(a[k].re);
        }
    })?;
    let traces = Traces {
        voltages_v: check.voltages.iter().cloned().zip(voltages).collect(),
        currents_a: check.currents.iter().cloned().zip(currents).collect(),
    };
    Ok(Report {
        format: "circuitcraft.trace/1",
        check,
        time_s: times,
        traces,
    })
}
