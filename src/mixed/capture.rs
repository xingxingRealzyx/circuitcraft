//! Keep analog and logic on the same saved rows. Statistics are measured
//! before decimation. No intermediate result escapes a failed integration.
use super::logic::Logic;
use super::repeat::{Comparison, Monitor, Repeat};
use super::schedule::{LONG_GRID, Point, Schedule, same};
use crate::{C, Circuit, Traces, axis};
use serde::{Deserialize, Serialize};
use std::collections::{BTreeMap, HashMap};

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(super) struct Capture {
    #[serde(default)]
    start_s: f64,
    end_s: Option<f64>,
    #[serde(default = "one")]
    stride: usize,
    #[serde(default)]
    voltages: Vec<String>,
    #[serde(default)]
    currents: Vec<String>,
    #[serde(default)]
    digital: Vec<String>,
    repeat: Option<Repeat>,
}
fn one() -> usize {
    1
}

#[derive(Debug, Serialize)]
pub struct Window {
    pub grid_samples: usize,
    pub clock_ticks: usize,
    pub window_samples: usize,
    pub window_ticks: usize,
    pub start_s: f64,
    pub end_s: f64,
    pub stride: usize,
    pub voltages: Vec<String>,
    pub currents: Vec<String>,
    pub digital: Vec<String>,
    pub algebraic: bool,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub repeat: Option<Repeat>,
}

#[derive(Debug, Serialize)]
pub struct Statistics {
    #[serde(flatten)]
    pub window: Window,
    pub tick_numbers: Vec<usize>,
    pub extrema: BTreeMap<String, crate::trace::Extrema>,
    pub activity: BTreeMap<String, Activity>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub comparison: Option<Comparison>,
}

#[derive(Debug, Serialize, Default)]
pub struct Activity {
    pub high_ticks: usize,
    pub transitions: usize,
    pub drive_intervals: usize,
    pub high_intervals: usize,
    #[serde(skip)]
    last: Option<bool>,
}

pub(super) struct Probe<T> {
    pub(super) name: String,
    pub(super) index: usize,
    values: Vec<T>,
}
pub(super) struct Analog {
    pub(super) probe: Probe<f64>,
    bounds: crate::trace::Extrema,
}
pub(super) struct Digital {
    pub(super) probe: Probe<bool>,
    activity: Activity,
}

#[derive(Default)]
struct Range {
    first: usize,
    last: usize,
    first_tick: Option<usize>,
    last_tick: Option<usize>,
    stride: usize,
}

impl Range {
    fn keep_tick(&self, tick: Option<usize>) -> bool {
        match (tick, self.first_tick, self.last_tick) {
            (Some(t), Some(a), Some(b)) if t >= a && t <= b => {
                t == b || (t - a).is_multiple_of(self.stride)
            }
            _ => false,
        }
    }
    fn keep(&self, i: usize, tick: Option<usize>) -> bool {
        i == self.last || (i - self.first).is_multiple_of(self.stride) || self.keep_tick(tick)
    }
}

pub(super) struct Recorder {
    range: Range,
    pub samples: usize,
    pub ticks: usize,
    voltages: Vec<Analog>,
    currents: Vec<Analog>,
    digital: Vec<Digital>,
    times: Vec<f64>,
    indices: Vec<usize>,
    numbers: Vec<usize>,
    monitor: Option<Monitor>,
}

fn resolve<'a, T>(
    names: Option<&mut Vec<String>>,
    all: impl Iterator<Item = (usize, &'a String)>,
    kind: &str,
) -> Result<Vec<Probe<T>>, String> {
    let make = |(index, key): (usize, &String)| Probe {
        name: key.clone(),
        index,
        values: Vec::<T>::new(),
    };
    if let Some(names) = names {
        if names.is_empty() {
            return Ok(vec![]);
        }
        let mut map: HashMap<_, _> = all.map(|p| (p.1.to_ascii_lowercase(), p)).collect();
        names
            .iter_mut()
            .map(|name| {
                let p = map.remove(&name.to_ascii_lowercase()).ok_or_else(|| {
                    format!("unknown, internal or duplicate mixed {kind} probe {name}")
                })?;
                name.clone_from(p.1);
                Ok(make(p))
            })
            .collect()
    } else {
        Ok(all.map(make).collect())
    }
}

fn analog(probe: Probe<f64>) -> Analog {
    Analog {
        probe,
        bounds: crate::trace::Extrema {
            min: f64::INFINITY,
            max: f64::NEG_INFINITY,
            min_time_s: 0.,
            max_time_s: 0.,
        },
    }
}

impl Recorder {
    pub(super) fn new(
        c: &Circuit,
        logic: &Logic,
        s: &Schedule,
        mut capture: Option<Capture>,
        algebraic: bool,
    ) -> Result<(Self, Option<Window>), String> {
        let stop = s.stop();
        let (start, end, stride, limit) = if let Some(request) = &capture {
            let end = request.end_s.unwrap_or(stop);
            if request.start_s < 0.
                || end <= request.start_s
                || (end > stop && !same(end, stop))
                || request.stride == 0
            {
                return Err(
                    "mixed capture needs 0 <= start_s < end_s <= stop and positive stride".into(),
                );
            }
            if !(1..=1024).contains(
                &(request.voltages.len() + request.currents.len() + request.digital.len()),
            ) {
                return Err("mixed capture needs 1..1024 public probes".into());
            }
            (request.start_s, end.min(stop), request.stride, LONG_GRID)
        } else {
            (0., stop, 1, axis::MAX_POINTS)
        };
        let mut range = Range {
            stride,
            ..Range::default()
        };
        let (mut grid_samples, mut clock_ticks, mut window_samples, mut window_ticks) =
            (0, 0, 0, 0usize);
        for Point { time, tick, .. } in s.grid() {
            if grid_samples >= limit {
                return Err(format!(
                    "mixed time axis exceeds sample budget of {limit} points"
                ));
            }
            if let Some(tick) = tick {
                clock_ticks += 1;
                if time != stop {
                    let nominal = tick as f64 * s.period();
                    let edge = nominal + s.transition();
                    if !edge.is_finite() || edge <= time || same(edge, time) || same(edge, nominal)
                    {
                        return Err(format!(
                            "DAC transition below time resolution at tick {tick}, t={time} s"
                        ));
                    }
                }
            }
            if (time >= start || same(time, start)) && (time <= end || same(time, end)) {
                if window_samples == 0 {
                    range.first = grid_samples;
                }
                range.last = grid_samples;
                window_samples += 1;
                if let Some(tick) = tick {
                    range.first_tick.get_or_insert(tick);
                    range.last_tick = Some(tick);
                    window_ticks += 1;
                }
            }
            grid_samples += 1;
        }
        if window_samples < 2
            || (window_ticks == 0 && capture.as_ref().is_some_and(|c| !c.digital.is_empty()))
        {
            return Err(
                "mixed capture needs two grid points and a clock sample for digital probes".into(),
            );
        }
        let samples = if stride == 1 {
            window_samples
        } else {
            s.grid()
                .enumerate()
                .skip(range.first)
                .take(window_samples)
                .filter(|(i, p)| range.keep(*i, p.tick))
                .count()
        };
        let ticks = if window_ticks == 0 {
            0
        } else {
            1 + (window_ticks - 1).div_ceil(stride)
        };
        let (na, nd) = capture.as_ref().map_or(
            (c.nodes.len() + c.elements.len(), logic.names().len()),
            |r| (r.voltages.len() + r.currents.len(), r.digital.len()),
        );
        if samples > axis::MAX_POINTS || samples * na + ticks * nd > 2_000_000 {
            return Err(format!(
                "mixed report exceeds sample budget ({samples} analog rows, {ticks} clock rows); restrict capture probes or use a larger stride"
            ));
        }
        let repeat = capture.as_ref().and_then(|r| r.repeat);
        if let Some(r) = capture.as_ref()
            && let Some(test) = repeat
        {
            test.validate(
                window_ticks,
                r.voltages.len(),
                r.currents.len(),
                r.digital.len(),
            )?;
        }
        let voltages = resolve(
            capture.as_mut().map(|r| &mut r.voltages),
            c.nodes
                .iter()
                .enumerate()
                .skip(1)
                .filter(|(_, key)| !key.starts_with('@')),
            "voltage",
        )?
        .into_iter()
        .map(analog)
        .collect();
        let currents = resolve(
            capture.as_mut().map(|r| &mut r.currents),
            c.elements
                .iter()
                .map(|e| &e.name)
                .enumerate()
                .filter(|(_, key)| !key.starts_with('@')),
            "current",
        )?
        .into_iter()
        .map(analog)
        .collect();
        let digital = resolve(
            capture.as_mut().map(|r| &mut r.digital),
            logic.names().iter().enumerate(),
            "digital",
        )?
        .into_iter()
        .map(|probe| Digital {
            probe,
            activity: Activity::default(),
        })
        .collect();
        let window = capture.map(|r| Window {
            grid_samples,
            clock_ticks,
            window_samples,
            window_ticks,
            start_s: start,
            end_s: end,
            stride,
            voltages: r.voltages,
            currents: r.currents,
            digital: r.digital,
            algebraic,
            repeat,
        });
        Ok((
            Self {
                range,
                samples,
                ticks,
                voltages,
                currents,
                digital,
                times: Vec::new(),
                indices: Vec::new(),
                numbers: Vec::new(),
                monitor: repeat.map(Monitor::new),
            },
            window,
        ))
    }

    pub(super) fn allocate(&mut self) {
        self.times.reserve_exact(self.samples);
        self.indices.reserve_exact(self.ticks);
        self.numbers.reserve_exact(self.ticks);
        for analog in self.voltages.iter_mut().chain(&mut self.currents) {
            analog.probe.values.reserve_exact(self.samples);
        }
        for digital in &mut self.digital {
            digital.probe.values.reserve_exact(self.ticks);
        }
    }

    pub(super) fn observe(
        &mut self,
        index: usize,
        point: Point,
        logic: &Logic,
        state: &[C],
        currents: &[C],
        stop: f64,
    ) -> Result<(), String> {
        if !(self.range.first..=self.range.last).contains(&index) {
            return Ok(());
        }
        let save = self.range.keep(index, point.tick);
        if save {
            self.times.push(point.time);
        }
        for (list, data) in [(&mut self.voltages, state), (&mut self.currents, currents)] {
            for Analog { probe, bounds } in list {
                let v = data[probe.index].re;
                if save {
                    probe.values.push(v);
                }
                if v < bounds.min {
                    bounds.min = v;
                    bounds.min_time_s = point.time;
                }
                if v > bounds.max {
                    bounds.max = v;
                    bounds.max_time_s = point.time;
                }
            }
        }
        if let Some(tick) = point.tick {
            if let Some(m) = &mut self.monitor {
                m.compare(
                    tick,
                    [(&self.voltages, state), (&self.currents, currents)],
                    &self.digital,
                    logic,
                )?;
            }
            let capture = self.range.keep_tick(Some(tick));
            if capture {
                self.indices.push(self.times.len() - 1);
                self.numbers.push(tick);
            }
            for Digital { probe, activity } in &mut self.digital {
                let v = logic.value(probe.index);
                if capture {
                    probe.values.push(v);
                }
                if activity.last.replace(v).is_some_and(|p| p != v) {
                    activity.transitions += 1;
                }
                if v {
                    activity.high_ticks += 1;
                }
                if point.time < stop {
                    activity.drive_intervals += 1;
                    if v {
                        activity.high_intervals += 1;
                    }
                }
            }
        }
        Ok(())
    }

    pub(super) fn finish(
        self,
        r: &mut super::MixedReport,
        window: Option<Window>,
    ) -> Result<(), String> {
        if self.times.len() != self.samples || self.indices.len() != self.ticks {
            return Err("mixed capture count mismatch".into());
        }
        let mut stats = window.map(|window| Statistics {
            window,
            tick_numbers: self.numbers,
            extrema: BTreeMap::new(),
            activity: BTreeMap::new(),
            comparison: self.monitor.map(Monitor::finish),
        });
        let Traces {
            voltages_v,
            currents_a,
        } = &mut r.analog;
        for (list, map, symbol) in [
            (self.voltages, voltages_v, "V"),
            (self.currents, currents_a, "I"),
        ] {
            for Analog { probe, bounds } in list {
                if let Some(stats) = &mut stats {
                    stats
                        .extrema
                        .insert(format!("{symbol}({})", probe.name), bounds);
                }
                map.insert(probe.name, probe.values);
            }
        }
        for Digital { probe, activity } in self.digital {
            if let Some(stats) = &mut stats {
                stats.activity.insert(probe.name.clone(), activity);
            }
            r.digital.insert(probe.name, probe.values);
        }
        r.time_s = self.times;
        r.tick_indices = self.indices;
        r.capture = stats;
        Ok(())
    }
}
