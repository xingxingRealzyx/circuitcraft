//! Tangent models shared by Newton stamping, AC and reported terminal currents.
use super::{C, Diode, Element, Kind, Matrix};
use crate::circuit::{Bipolar, Mos};

#[derive(Clone, Copy)]
struct Drop(usize, usize);
impl Drop {
    fn v(self, x: &[C]) -> C {
        x[self.0] - x[self.1]
    }
    fn stamp(self, a: &mut Matrix, row: usize, g: f64) {
        a.add(row, self.0, g);
        a.add(row, self.1, -g);
    }
}

// A current flowing between two terminals, controlled by two voltage drops.
// Derivatives are with respect to physical voltages (polarity already folded in).
pub(super) struct Flow {
    port: Drop,
    value: f64,
    terms: [(Drop, f64); 2],
}

impl Flow {
    /// `sign` is positive if forward bias drives current into the first pin.
    /// The chain rule cancels the two polarity factors in the conductance.
    fn diode(j: Diode, port: Drop, sign: f64, x: &[C]) -> Result<Self, String> {
        let (i, g) = j.current_and_slope(sign * port.v(x).re)?;
        Ok(Self {
            port,
            value: sign * i,
            terms: [(port, g), (port, 0.)],
        })
    }

    pub(super) fn differential(&self, x: &[C]) -> C {
        self.terms.iter().map(|&(d, g)| d.v(x) * g).sum()
    }
    /// First derivative of the MOS channel flow is with respect to Vgs.
    pub(super) fn transconductance(&self) -> f64 {
        self.terms[0].1
    }
    pub(super) fn current(&self) -> f64 {
        self.value
    }
    pub(super) fn stamp(&self, a: &mut Matrix, guess: &[C], ac: bool) {
        for (d, g) in self.terms {
            d.stamp(a, self.port.0, g);
            d.stamp(a, self.port.1, -g);
        }
        if !ac {
            let offset = self.value - self.differential(guess).re;
            a.rhs(self.port.0, -offset);
            a.rhs(self.port.1, offset);
        }
    }
    pub(super) fn stamp_at_anode(&self, a: &mut Matrix, guess: &[C], row: usize) {
        for (d, g) in self.terms {
            d.stamp(a, row, g);
        }
        a.rhs(row, self.differential(guess).re - self.value);
    }
    pub(super) fn consistent(&self, new: &Flow, x: &[C], next: &[C]) -> bool {
        let delta: f64 = self
            .terms
            .iter()
            .map(|&(d, g)| g * (d.v(next) - d.v(x)).re)
            .sum();
        (new.value - self.value - delta).abs() <= 1e-12 + 1e-8 * new.value.abs()
    }
}

impl Mos {
    fn drain(self, d: usize, g: usize, s: usize, x: &[C]) -> Flow {
        if self.nfactor != 0. {
            let gs = Drop(g, s);
            let ds = Drop(d, s);
            let [i, gm, gds] = self.continuous(
                self.sign * gs.v(x).re - self.threshold,
                self.sign * ds.v(x).re,
            );
            return Flow {
                port: ds,
                value: self.sign * i,
                terms: [(gs, gm), (ds, gds)],
            };
        }
        // Always evaluate the forward channel. Swapping D/S also swaps
        // the controlling node in the gate derivative in reverse operation.
        let reverse = self.sign * Drop(d, s).v(x).re < 0.;
        let (drain, source, dir) = if reverse { (s, d, -1.) } else { (d, s, 1.) };
        let gs = Drop(g, source);
        let ds = Drop(drain, source);
        let ov = self.sign * gs.v(x).re - self.threshold;
        let v = self.sign * ds.v(x).re;
        let a = v.min(ov.max(0.));
        let channel = self.beta * a * (ov - 0.5 * a);
        let modulation = 1. + self.lambda * v;
        let gm = self.beta * a * modulation;
        let gds = self.beta * (ov - a).max(0.) * modulation + self.lambda * channel;
        Flow {
            port: Drop(d, s),
            value: dir * self.sign * channel * modulation,
            terms: [(gs, dir * gm), (ds, dir * gds)],
        }
    }
}

impl Bipolar {
    pub(super) fn variable_base_charge(self) -> bool {
        self.ikf > 0. || self.ikr > 0. || self.vaf > 0. || self.var > 0.
    }

    // Gummel-Poon normalized base charge and derivatives in forward-positive
    // BE and BC coordinates. The forward Early voltage acts through BC.
    pub(super) fn base_factor(
        self,
        be: f64,
        bc: f64,
        (f, gf): (f64, f64),
        (r, gr): (f64, f64),
    ) -> Result<[f64; 3], String> {
        if !self.variable_base_charge() {
            return Ok([1., 0., 0.]);
        }
        let inv = |k: f64| if k == 0. { 0. } else { k.recip() };
        let (af, ar) = (inv(self.ikf), inv(self.ikr));
        let root = (1. + 4. * (f * af + r * ar)).sqrt();
        if !root.is_finite() || root <= 0. {
            return Err("BJT high injection outside base-charge domain".into());
        }
        let (vf, vr) = (inv(self.vaf), inv(self.var));
        let early = 1. - bc * vf - be * vr;
        if !early.is_finite() || early <= 0. {
            return Err("BJT Early voltage outside base-charge domain".into());
        }
        let qb = 0.5 * (1. + root) / early;
        let factor = [
            qb,
            (gf / root * af + qb * vr) / early,
            (gr / root * ar + qb * vf) / early,
        ];
        if !factor.iter().all(|x| x.is_finite()) {
            return Err("BJT base charge or derivative out of range".into());
        }
        Ok(factor)
    }

    fn flows(self, c: usize, b: usize, e: usize, x: &[C]) -> Result<(Flow, Flow), String> {
        let be = Drop(b, e);
        let bc = Drop(b, c);
        let vbe = self.sign * be.v(x).re;
        let vbc = self.sign * bc.v(x).re;
        let (f, gf) = self.forward.current_and_slope(vbe)?;
        let (r, gr) = self.reverse.current_and_slope(vbc)?;
        let [q, qf, qr] = self.base_factor(vbe, vbc, (f, gf), (r, gr))?;
        let transport = (f - r) / q;
        let collector = Flow {
            port: Drop(c, e),
            value: self.sign * (transport - r / self.br),
            terms: [
                (be, (gf - transport * qf) / q),
                (bc, (-gr - transport * qr) / q - gr / self.br),
            ],
        };
        let base = Flow {
            port: be,
            value: self.sign * (f / self.bf + r / self.br),
            terms: [(be, gf / self.bf), (bc, gr / self.br)],
        };
        Ok((collector, base))
    }
}

impl Element {
    pub(super) fn flows(&self, x: &[C]) -> Result<(Flow, Option<Flow>), String> {
        let (p, n) = (self.p, self.n);
        Ok(match self.kind {
            Kind::S { plus, minus, model } => {
                let port = Drop(p, n);
                let ctrl = Drop(plus, minus);
                let (g, dg) = model.conductance(ctrl.v(x).re);
                let v = port.v(x).re;
                (
                    Flow {
                        port,
                        value: v * g,
                        terms: [(port, g), (ctrl, v * dg)],
                    },
                    None,
                )
            }
            Kind::D(d) => (Flow::diode(d, Drop(p, n), 1., x)?, None),
            Kind::M { gate, model, .. } => {
                // Only the channel swaps source and drain. The bulk diode
                // stays on the physical pins, with the same sign as Qdb.
                let body = (model.body.is > 0.)
                    .then(|| Flow::diode(model.body, Drop(p, n), -model.sign, x))
                    .transpose()?;
                (model.drain(p, gate, n, x), body)
            }
            Kind::Q { base, model } => {
                let (c, b) = model.flows(p, base, n, x)?;
                (c, Some(b))
            }
            _ => unreachable!(),
        })
    }

    pub(super) fn damping(&self, x: &[C], next: &[C]) -> f64 {
        let limit = |j: Diode, d: Drop, sign: f64| {
            let old = sign * d.v(x).re;
            let new = sign * d.v(next).re;
            let upper = old.max(0.) + 4. * j.n * j.vt;
            if new > upper {
                (upper - old) / (new - old)
            } else {
                1.
            }
        };
        match self.kind {
            Kind::D(d) => limit(d, Drop(self.p, self.n), 1.),
            Kind::M { model, .. } if model.body.is > 0. => {
                limit(model.body, Drop(self.p, self.n), -model.sign)
            }
            Kind::Q { base, model: m } => limit(m.forward, Drop(base, self.n), m.sign).min(limit(
                m.reverse,
                Drop(base, self.p),
                m.sign,
            )),
            _ => 1.,
        }
    }
}
