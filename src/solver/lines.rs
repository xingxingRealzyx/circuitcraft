//! Lossless two-port. Each incoming wave is the other port's delayed
//! outgoing wave. Trial and rejected integration steps never update history.
use super::{C, Matrix, Mode, TAU};
use std::{cell::RefCell, collections::VecDeque};

type Port = (usize, usize);
pub(super) struct Line {
    ports: [Port; 2],
    k: usize,
    z: f64,
    pub(super) delay: f64,
    history: RefCell<VecDeque<(f64, [f64; 2])>>,
}

impl Line {
    pub(super) fn new(a: Port, b: Port, k: usize, z: f64, delay: f64) -> Self {
        Self {
            ports: [a, b],
            k,
            z,
            delay,
            history: RefCell::default(),
        }
    }
    pub(super) fn start(&self, x: &[C]) -> Result<(), String> {
        self.history.borrow_mut().clear();
        self.push(0., x, 1)
    }
    pub(super) fn push(&self, t: f64, x: &[C], lines: usize) -> Result<(), String> {
        let mut h = self.history.borrow_mut();
        while h.len() > 1 && h[1].0 <= t - self.delay {
            h.pop_front();
        }
        if h.len() >= 2_000_000 / lines {
            return Err("transmission line history budget exceeded".into());
        }
        let mut waves = [0.; 2];
        for (i, (p, n)) in self.ports.into_iter().enumerate() {
            waves[i] = (x[p] - x[n] + self.z * x[self.k + i]).re;
            if !waves[i].is_finite() {
                return Err("non-finite transmission line wave".into());
            }
        }
        h.push_back((t, waves));
        Ok(())
    }
    fn delayed(&self, t: f64, port: usize) -> Result<f64, String> {
        let at = t - self.delay;
        let h = self.history.borrow();
        let j = h.partition_point(|(time, _)| *time < at);
        if j == 0 {
            return Ok(h[0].1[port]);
        }
        let (t0, a) = h[j - 1];
        if j == h.len() {
            if at - t0 > 64. * f64::EPSILON * t {
                return Err("time step exceeds transmission line delay".into());
            }
            return Ok(a[port]);
        }
        let (t1, b) = h[j];
        let f = (at - t0) / (t1 - t0);
        Ok(a[port] * (1. - f) + b[port] * f)
    }
    pub(super) fn stamp(&self, a: &mut Matrix, mode: Mode<'_>) -> Result<(), String> {
        for (i, (p, n)) in self.ports.into_iter().enumerate() {
            let k = self.k + i;
            a.add(p, k, 1.);
            a.add(n, k, -1.);
            a.add(k, p, 1.);
            a.add(k, n, -1.);
            a.add(k, k, -self.z);
            if let Mode::Time(t, _) = mode {
                a.rhs(k, self.delayed(t, 1 - i)?);
            } else {
                let phase = if let Mode::Ac(f, _) = mode {
                    C::from_polar(1., -TAU * f * self.delay)
                } else {
                    C::ONE
                };
                let (other, reference) = self.ports[1 - i];
                a.add(k, other, -phase);
                a.add(k, reference, phase);
                a.add(k, self.k + 1 - i, -self.z * phase);
            }
        }
        Ok(())
    }
}
