//! Compare each in-window clock sample to the same phase of the previous
//! cycle. The ring stores only requested probes for one reference period.
use super::capture::{Analog, Digital};
use super::logic::Logic;
use crate::C;
use serde::{Deserialize, Serialize};

#[derive(Debug, Deserialize, Serialize, Clone, Copy)]
#[serde(deny_unknown_fields)]
pub struct Repeat {
    pub period_ticks: usize,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub max_delta_v: Option<f64>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub max_delta_a: Option<f64>,
}

#[derive(Debug, Default, Serialize)]
pub struct Deviation {
    pub delta: f64,
    pub probe: String,
    pub tick: usize,
}

#[derive(Debug, Default, Serialize)]
pub struct Comparison {
    pub compared_ticks: usize,
    pub digital_mismatches: usize,
    pub first_digital_mismatch: Option<usize>,
    pub voltage: Option<Deviation>,
    pub current: Option<Deviation>,
    pub passed: bool,
}

pub(super) struct Monitor {
    limits: Repeat,
    report: Comparison,
    tick: usize,
    ring: Vec<f64>,
}

impl Repeat {
    pub(super) fn validate(
        self,
        window_ticks: usize,
        voltages: usize,
        currents: usize,
        signals: usize,
    ) -> Result<(), String> {
        if self.period_ticks == 0 || self.period_ticks > window_ticks / 2 {
            return Err(
                "mixed repeat requires two complete periods of in-window clock samples".into(),
            );
        }
        if self.period_ticks > 1_000_000 / (voltages + currents + signals) {
            return Err("mixed repeat history exceeds 1000000 probe values".into());
        }
        for (count, limit, unit) in [
            (voltages, self.max_delta_v, "v"),
            (currents, self.max_delta_a, "a"),
        ] {
            if limit.is_some() != (count > 0) || limit.is_some_and(|d| !d.is_finite() || d < 0.) {
                return Err(format!(
                    "mixed repeat requires nonnegative max_delta_{unit} exactly when its probes are selected"
                ));
            }
        }
        Ok(())
    }
}

impl Monitor {
    pub fn new(limits: Repeat) -> Self {
        Self {
            limits,
            report: Comparison {
                passed: true,
                ..Comparison::default()
            },
            tick: 0,
            ring: Vec::new(),
        }
    }
    pub fn finish(self) -> Comparison {
        self.report
    }

    pub fn compare(
        &mut self,
        clock: usize,
        inputs: [(&[Analog], &[C]); 2],
        signals: &[Digital],
        logic: &Logic,
    ) -> Result<(), String> {
        let total = inputs[0].0.len() + inputs[1].0.len() + signals.len();
        if self.ring.is_empty() {
            self.ring = vec![0.; total * self.limits.period_ticks];
        }
        let start = total * (self.tick % self.limits.period_ticks);
        let mut cells = self.ring[start..].iter_mut();
        let ready = self.tick >= self.limits.period_ticks;
        self.tick += 1;
        if ready {
            self.report.compared_ticks += 1;
        }
        let mut previous = |v| std::mem::replace(cells.next().unwrap(), v);
        let [(v, x), (i, y)] = inputs;
        for (group, row, worst, tol) in [
            (v, x, &mut self.report.voltage, self.limits.max_delta_v),
            (i, y, &mut self.report.current, self.limits.max_delta_a),
        ] {
            for p in group {
                let value = row[p.probe.index].re;
                let prior = previous(value);
                if ready {
                    let delta = (value - prior).abs();
                    if !delta.is_finite() {
                        return Err(format!(
                            "mixed repeat difference overflow for {} at tick {clock}",
                            p.probe.name
                        ));
                    }
                    if worst.as_ref().is_none_or(|w| w.delta < delta) {
                        *worst = Some(Deviation {
                            delta,
                            probe: p.probe.name.clone(),
                            tick: clock,
                        });
                    }
                    self.report.passed &= delta <= tol.unwrap();
                }
            }
        }
        for p in signals {
            let bit = f64::from(logic.value(p.probe.index));
            if previous(bit) != bit && ready {
                self.report.first_digital_mismatch.get_or_insert(clock);
                self.report.digital_mismatches += 1;
                self.report.passed = false;
            }
        }
        Ok(())
    }
}
