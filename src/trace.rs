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

/// Tighten Gear integration without changing the public capture grid.
#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct StepWindow {
    pub start_s: f64,
    pub end_s: f64,
    pub max_step_s: f64,
}

#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(default, deny_unknown_fields)]
pub struct GearControl {
    pub relative_tolerance: f64,
    pub event_tolerance_s: f64,
    pub affine_events: bool,
    pub windows: Vec<StepWindow>,
}

impl Default for GearControl {
    fn default() -> Self {
        Self {
            relative_tolerance: 1e-3,
            event_tolerance_s: 1e-12,
            affine_events: false,
            windows: vec![],
        }
    }
}

impl GearControl {
    pub(crate) fn validate(&self, stop: f64, cap: Option<f64>) -> Result<(), String> {
        if !(1e-6..=1e-3).contains(&self.relative_tolerance)
            || !(1e-15..=1e-12).contains(&self.event_tolerance_s)
            || self.windows.len() > 128
        {
            return Err("Gear requires relative_tolerance in 1e-6..1e-3, event_tolerance_s in 1e-15..1e-12 and at most 128 windows".into());
        }
        let mut prev = 0.;
        let outside = cap.unwrap_or(f64::INFINITY);
        let mut required = 0.;
        for w in &self.windows {
            if !(prev <= w.start_s
                && w.start_s < w.end_s
                && w.end_s <= stop
                && w.max_step_s.is_finite()
                && w.max_step_s > 0.)
            {
                return Err(
                    "Gear needs ordered non-overlapping in-range windows with positive steps"
                        .into(),
                );
            }
            required +=
                (w.start_s - prev) / outside + (w.end_s - w.start_s) / outside.min(w.max_step_s);
            prev = w.end_s;
        }
        if required + (stop - prev) / outside > 6_000_000. {
            return Err("Gear integration budget exceeded".into());
        }
        Ok(())
    }
}

/// The simulator always runs from bias to the end of .tran. Only public
/// samples in this interval are materialized. Keep skipped extrema as well.
#[derive(Deserialize, Serialize, Debug)]
#[serde(deny_unknown_fields)]
pub struct Capture {
    #[serde(default)]
    pub start_s: f64,
    pub end_s: Option<f64>,
    #[serde(default = "one")]
    pub stride: usize,
}

fn one() -> usize {
    1
}

#[derive(Serialize, Debug)]
pub struct Extrema {
    pub min: f64,
    pub min_time_s: f64,
    pub max: f64,
    pub max_time_s: f64,
}

impl Extrema {
    fn observe(&mut self, t: f64, val: f64) {
        if val < self.min {
            self.min = val;
            self.min_time_s = t;
        }
        if val > self.max {
            self.max = val;
            self.max_time_s = t;
        }
    }
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Request {
    netlist: String,
    #[serde(default)]
    integration: Integration,
    #[serde(default)]
    max_internal_step_s: Option<f64>,
    gear_control: Option<GearControl>,
    capture: Option<Capture>,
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
    #[serde(skip_serializing_if = "Option::is_none")]
    pub capture: Option<Capture>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub grid_samples: Option<usize>,
    pub integration: Integration,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub max_internal_step_s: Option<f64>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub gear_control: Option<GearControl>,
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
    pub extrema: Option<std::collections::BTreeMap<String, Extrema>>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub diagnostics: Option<GearDiagnostics>,
}

struct Plan {
    circuit: Circuit,
    indices: [Vec<usize>; 2],
    times: Vec<f64>,
    range: std::ops::RangeInclusive<usize>,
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
    if r.gear_control.is_some() && r.integration != Integration::Gear {
        return Err("gear_control requires Gear".into());
    }
    r.gear_control
        .as_ref()
        .unwrap_or(&GearControl::default())
        .validate(*stop, r.max_internal_step_s)?;
    let times = if r.capture.is_some() {
        axis::bounded_times(&circuit, *step, *stop, 1_000_000)?
    } else {
        axis::times(&circuit, *step, *stop)?
    };
    let (range, samples) = if let Some(c) = &r.capture {
        let end = c.end_s.unwrap_or(*stop);
        let eps = 16. * f64::EPSILON;
        if c.start_s < 0. || end <= c.start_s || end > *stop * (1. + eps) || c.stride == 0 {
            return Err("capture needs a positive stride and 0 <= start_s < end_s <= stop".into());
        }
        let first = times.partition_point(|t| *t < c.start_s * (1. - eps));
        let after = times.partition_point(|t| *t <= end * (1. + eps));
        if after < first + 2 {
            return Err("capture needs at least two grid points".into());
        }
        let last = after - 1;
        (first..=last, 1 + (last - first).div_ceil(c.stride))
    } else {
        (0..=times.len() - 1, times.len())
    };
    if samples > axis::MAX_POINTS || count * samples > 2_000_000 {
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
        samples,
        grid_samples: r.capture.as_ref().map(|_| times.len()),
        capture: r.capture,
        integration: r.integration,
        max_internal_step_s: r.max_internal_step_s,
        gear_control: r.gear_control,
        voltages: r.voltages,
        currents: r.currents,
    };
    Ok(Plan {
        circuit,
        indices,
        range,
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
        range,
        check,
    } = plan(input, backend)?;
    let (mut voltages, mut currents) = (vec![Vec::new(); v.len()], vec![Vec::new(); i.len()]);
    let solver = Solver::new(&circuit, backend)?;
    let mut index = 0;
    let mut saved = Vec::with_capacity(check.samples);
    let mut levels = check.capture.as_ref().map(|_| {
        (0..v.len() + i.len())
            .map(|_| Extrema {
                min: f64::INFINITY,
                max: f64::NEG_INFINITY,
                min_time_s: 0.,
                max_time_s: 0.,
            })
            .collect::<Vec<_>>()
    });
    let mut capture = |x: &[num_complex::Complex64], a: Vec<num_complex::Complex64>| {
        let k = index;
        index += 1;
        if !range.contains(&k) {
            return;
        }
        if let Some(c) = &check.capture {
            let values = v.iter().map(|&j| x[j].re).chain(i.iter().map(|&j| a[j].re));
            for (ext, val) in levels.as_mut().unwrap().iter_mut().zip(values) {
                ext.observe(times[k], val);
            }
            if k != *range.end() && !(k - range.start()).is_multiple_of(c.stride) {
                return;
            }
        }
        saved.push(times[k]);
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
        Integration::Gear => Some(solver.gear(
            &times,
            check.max_internal_step_s,
            check.gear_control.as_ref(),
            false,
            |_, x, a, _| {
                capture(x, a);
                Ok(())
            },
        )?),
    };
    let traces = Traces {
        voltages_v: check.voltages.iter().cloned().zip(voltages).collect(),
        currents_a: check.currents.iter().cloned().zip(currents).collect(),
    };
    if saved.len() != check.samples || index != times.len() {
        return Err("trace capture count mismatch".into());
    }
    let extrema = levels.map(|levels| {
        check
            .voltages
            .iter()
            .map(|n| format!("V({n})"))
            .chain(check.currents.iter().map(|n| format!("I({n})")))
            .zip(levels)
            .collect()
    });
    Ok(Report {
        diagnostics,
        format: "circuitcraft.trace/1",
        check,
        time_s: saved,
        extrema,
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
    #[serde(skip_serializing_if = "Vec::is_empty")]
    pub window_steps: Vec<usize>,
    pub first_order_steps: usize,
    pub smallest_step_s: f64,
    pub largest_step_s: f64,
    pub max_scaled_error: f64,
    pub symbolic_reuses: usize,
    pub last_newton_retry: Option<String>,
}
