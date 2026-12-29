//! Time-domain excitations are evaluated at solver stages, not sampled into PWL.
use crate::axis::MAX_POINTS;
use crate::circuit::{Pulse, Source};
use std::f64::consts::{PI, TAU};
impl Pulse {
    pub fn value(self, t: f64) -> f64 {
        let since = t - self.delay;
        if since <= 0. {
            return self.low;
        }
        let k = (since / self.period).floor();
        let start = self.delay + k * self.period;
        let rise = start + self.rise;
        let fall = start + (self.rise + self.width);
        let end = start + (self.rise + self.width + self.fall);
        let level = if t <= start || t >= end {
            0.
        } else if t < rise {
            (t - start) / (rise - start)
        } else if t <= fall {
            1.
        } else {
            (end - t) / (end - fall)
        };
        self.low * (1. - level) + self.high * level
    }
}
impl Source {
    pub(crate) fn corners(&self, stop: f64, axis: &mut Vec<f64>) -> Result<(), String> {
        let mut push = |v: f64| {
            if v > 0. && v < stop {
                axis.push(v);
            }
        };
        if let Some(s) = self.sine {
            if (stop - s.delay).max(0.) * s.hz > 1_000_000. / 32.
                || (stop - s.delay).max(0.) * s.damping > 125_000.
            {
                return Err("SIN cycles exceed transient integration budget".into());
            }
            push(s.delay);
            if s.amplitude != 0. && s.delay < stop {
                // A narrow comparator opening at a sine extremum can otherwise
                // be missed by all stages of the adaptive integrator.
                let first = ((TAU * s.hz).atan2(s.damping) - s.phase).rem_euclid(PI) / TAU;
                let peaks = ((stop - s.delay) * s.hz * 2.).ceil() as usize;
                for i in 0..=peaks {
                    push(s.delay + (first + 0.5 * i as f64) / s.hz);
                }
            }
        } else if let Some(p) = self.pulse {
            if p.delay >= stop {
                return Ok(());
            }
            let count = ((stop - p.delay) / p.period).ceil();
            if count > MAX_POINTS as f64 {
                return Err("PULSE exceeds breakpoint budget".into());
            }
            let offsets = [0., p.rise, p.rise + p.width, p.rise + p.width + p.fall];
            for k in 0..count as usize {
                let start = p.delay + (k as f64) * p.period;
                let mut prev = None;
                for offset in offsets {
                    let v = start + offset;
                    if v > stop {
                        break;
                    }
                    if let Some(t) = prev
                        && v - t <= 32. * f64::EPSILON * v
                    {
                        return Err("PULSE edges below transient time resolution".into());
                    }
                    push(v);
                    prev = Some(v);
                }
            }
        } else {
            for &(v, _) in &self.pwl {
                push(v)
            }
        }
        if axis.len() > MAX_POINTS * 4 {
            return Err("too many source breakpoints".into());
        }
        Ok(())
    }
}
