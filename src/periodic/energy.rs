//! Passive sign convention. Report mean power only over a settled cycle.
use crate::{C, Circuit, Kind};
use serde::{Deserialize, Serialize};
use std::collections::{BTreeMap, HashSet};

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(super) struct Ports {
    inputs: Vec<String>,
    loads: Vec<String>,
    pub min_efficiency: Option<f64>,
}

#[derive(Serialize, Debug)]
pub struct Energy {
    pub input_w: f64,
    pub load_w: f64,
    pub losses_w: BTreeMap<String, f64>,
    pub total_loss_w: f64,
    pub storage_drift_w: f64,
    pub unassigned_source_w: f64,
    pub balance_residual_w: f64,
    pub integration_delta_w: f64,
    pub status: &'static str,
    pub efficiency: Option<f64>,
}

enum Role {
    Input,
    Load,
    Loss,
    Storage,
    Other,
}

pub(super) struct Meter<'a> {
    circuit: &'a Circuit,
    roles: Vec<Role>,
    joules: Vec<f64>,
    previous: Vec<f64>,
    time: Option<f64>,
    // Independent trapezoid across two adjacent capture intervals.
    // KCL alone cannot detect a narrow pulse missed by both power ports.
    anchor: Vec<f64>,
    anchor_time: Option<f64>,
    second_half: bool,
    alternate: Vec<f64>,
}

impl<'a> Meter<'a> {
    pub fn new(circuit: &'a Circuit, ports: &Ports) -> Result<Self, String> {
        if ports.inputs.is_empty()
            || ports.loads.is_empty()
            || ports
                .min_efficiency
                .is_some_and(|eta| !(0. ..=1.).contains(&eta))
        {
            return Err(
                "power requires input and load branches and min_efficiency in [0,1]".into(),
            );
        }
        let mut roles = Vec::new();
        for e in &circuit.elements {
            roles.push(match e.kind {
                Kind::R(_) | Kind::S { .. } | Kind::D(_) => Role::Loss,
                Kind::C(_) | Kind::L(_) | Kind::Saturable(_) => Role::Storage,
                Kind::Q { .. } | Kind::A { .. } | Kind::M { .. } | Kind::T { .. } => {
                    return Err(format!(
                        "power needs two-terminal power measurements, unsupported {}",
                        e.name
                    ));
                }
                _ => Role::Other,
            });
        }
        let mut seen = HashSet::new();
        for (names, input) in [(&ports.inputs, true), (&ports.loads, false)] {
            for name in names {
                let k = circuit
                    .elements
                    .iter()
                    .position(|e| !e.name.starts_with('@') && e.name.eq_ignore_ascii_case(name))
                    .ok_or_else(|| format!("unknown power branch {name}"))?;
                let kind = &circuit.elements[k].kind;
                if !(seen.insert(k)
                    && (matches!(kind, Kind::V(_) | Kind::I(_))
                        || (!input && matches!(kind, Kind::R(_)))))
                {
                    return Err(format!("duplicate or invalid power branch {name}"));
                }
                roles[k] = if input { Role::Input } else { Role::Load };
            }
        }
        let n = roles.len();
        Ok(Self {
            circuit,
            roles,
            joules: vec![0.; n],
            previous: vec![0.; n],
            time: None,
            anchor: vec![0.; n],
            anchor_time: None,
            second_half: false,
            alternate: vec![0.; n],
        })
    }

    // TR-BDF2 supplies a solved midpoint and endpoint for each step.
    // Gear supplies only the actual endpoints of accepted steps.
    pub fn add(&mut self, t: f64, x: &[C], a: &[C], gear: bool, midpoint: bool) {
        if self.anchor_time.is_none() || self.second_half {
            for (k, e) in self.circuit.elements.iter().enumerate() {
                let p = (x[e.p].re - x[e.n].re) * a[k].re;
                if let Some(start) = self.anchor_time {
                    self.alternate[k] += 0.5 * (self.anchor[k] + p) * (t - start);
                }
                self.anchor[k] = p;
            }
            self.anchor_time = Some(t);
            self.second_half = false;
        } else {
            self.second_half = true;
        }
        if let Some(start) = self.time
            && !midpoint
        {
            for (k, e) in self.circuit.elements.iter().enumerate() {
                let p = if gear {
                    0.5 * (self.previous[k] + (x[e.p].re - x[e.n].re) * a[k].re)
                } else {
                    self.previous[k]
                };
                self.joules[k] += p * (t - start);
            }
        }
        if midpoint || gear {
            for (k, e) in self.circuit.elements.iter().enumerate() {
                self.previous[k] = (x[e.p].re - x[e.n].re) * a[k].re;
            }
        }
        if !midpoint {
            self.time = Some(t);
        }
    }

    pub fn finish(self, period: f64) -> Result<Energy, String> {
        let mut losses_w = BTreeMap::new();
        let (mut input, mut load, mut other, mut stored) = (0., 0., 0., 0.);
        let mut reversed = false;
        let mut integration_delta_w = 0.0_f64;
        for (k, role) in self.roles.iter().enumerate() {
            let p = self.joules[k] / period;
            if !matches!(role, Role::Storage) {
                // An odd number of Gear intervals leaves one ordinary
                // trapezoid at the end, common to both estimates.
                let tail = if self.second_half {
                    0.5 * (self.previous[k] + self.anchor[k])
                        * (self.time.unwrap() - self.anchor_time.unwrap())
                } else {
                    0.
                };
                let delta = (p - (self.alternate[k] + tail) / period).abs();
                if !delta.is_finite() {
                    return Err("power integration overflow".into());
                }
                integration_delta_w = integration_delta_w.max(delta);
            }
            match role {
                Role::Input => {
                    input -= p;
                    reversed |= p > 0.;
                }
                Role::Load => {
                    load += p;
                    reversed |= p < 0.;
                }
                Role::Storage => stored += p,
                Role::Loss => {
                    losses_w.insert(self.circuit.elements[k].name.clone(), p);
                }
                Role::Other => other += p.abs(),
            }
        }
        let loss = losses_w.values().sum::<f64>();
        let residual = input - load - loss;
        if ![input, load, other, stored, loss, residual]
            .iter()
            .all(|x| x.is_finite())
        {
            return Err("power accumulation overflow".into());
        }
        let budget = input * 0.005;
        let status = if reversed || input <= 0. || load < 0. || load > input {
            "invalid_flow"
        } else if other > budget {
            "unassigned_source"
        } else if integration_delta_w > budget {
            "undersampled"
        } else if stored.abs() > budget
            || residual.abs() > budget
            || losses_w.values().any(|p| *p < -budget)
        {
            "unbalanced"
        } else {
            "balanced"
        };
        Ok(Energy {
            input_w: input,
            load_w: load,
            total_loss_w: loss,
            losses_w,
            storage_drift_w: stored,
            unassigned_source_w: other,
            balance_residual_w: residual,
            integration_delta_w,
            status,
            efficiency: (status == "balanced").then(|| load / input),
        })
    }
}
