//! Forward-oriented depletion and diffusion charge. The caller maps physical
//! terminal voltages to this polarity for PNP and PMOS.
use crate::circuit::{Diode, Junction};

impl Junction {
    /// Return Q(V) in coulombs and its derivative dQ/dV in farads.
    /// Use the same primitive for transient history and the AC Jacobian.
    pub(super) fn charge_and_slope(
        self,
        voltage: f64,
        diode: Option<Diode>,
    ) -> Result<(f64, f64), String> {
        if !voltage.is_finite() {
            return Err("non-finite junction voltage".into());
        }
        let (mut q, mut c) = self.depletion(voltage);
        if self.transit > 0. {
            let diode = diode.ok_or("missing junction transport model")?;
            let (current, conductance) = diode.current_and_slope(voltage)?;
            q += self.transit * current;
            c += self.transit * conductance;
        }
        if !q.is_finite() || !c.is_finite() {
            return Err("junction charge or capacitance out of range".into());
        }
        Ok((q, c))
    }

    fn depletion(self, v: f64) -> (f64, f64) {
        if self.c0 == 0. || self.grading == 0. {
            return (self.c0 * v, self.c0);
        }
        // Integrate C0 / (1 - V / Vj)^M from zero to min(V, FC * Vj).
        // log1p/expm1 preserve small voltage steps and M close to unity.
        let log = (-(v / self.potential).min(self.fc)).ln_1p();
        let exponent = 1. - self.grading;
        let q = -self.c0 * ((exponent * log).exp_m1() / exponent * self.potential);
        let c = self.c0 * (-self.grading * log).exp();
        let dv = v - self.fc * self.potential;
        if dv <= 0. {
            return (q, c);
        }
        // Above FC * Vj continue the tangent of C, so Q, C and dC/dV
        // remain continuous without evaluating the singularity at Vj.
        let dc = c * self.grading * (dv / self.potential) / (1. - self.fc);
        (q + dv * (c + 0.5 * dc), c + dc)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn depletion_has_the_analytic_charge_and_continues_across_forward_bias() {
        let j = Junction {
            c0: 2e-12,
            potential: 0.8,
            fc: 0.75,
            ..Default::default()
        };
        // At V = -3 Vj, the square root is 2. At FC * Vj it is 1/2.
        // dC/dV at the transition is 10 pF/V, also for V above Vj.
        for (v, expected_q, expected_c) in [
            (-2.4, -3.2e-12, 1e-12),
            (0.0, 0.0, 2e-12),
            (0.6, 1.6e-12, 4e-12),
            (1.0, 4.0e-12, 8e-12),
        ] {
            let (q, c) = j.charge_and_slope(v, None).unwrap();
            assert!((q - expected_q).abs() < 1e-26);
            assert!((c - expected_c).abs() < 1e-26);
        }
    }

    #[test]
    fn slope_matches_finite_differences_with_transport_and_depletion() {
        let d = Diode {
            vt: crate::solver::VT,
            rs: 0.,
            eg: 1.11,
            xti: 3.,
            flicker: crate::circuit::Flicker { kf: 0., af: 1. },
            is: 1e-13,
            n: 1.2,
            isr: 0.,
            nr: 2.,
            junction: Junction {
                c0: 3e-12,
                potential: 0.75,
                grading: 0.33,
                fc: 0.55,
                transit: 8e-9,
            },
        };
        let eval = |v| d.junction.charge_and_slope(v, Some(d)).unwrap();
        let h = 1e-6;
        for v in [-2., 0., 0.4125, 0.62, 0.75] {
            let slope = eval(v).1;
            let measured = (eval(v + h).0 - eval(v - h).0) / (2. * h);
            assert!((slope - measured).abs() < 1e-9 * slope, "{v}");
        }
    }

    #[test]
    fn very_small_voltage_does_not_disappear_and_overflow_is_an_error() {
        let j = Junction {
            c0: 1e-12,
            grading: 1. - f64::EPSILON,
            ..Default::default()
        };
        let (q, _) = j.charge_and_slope(1e-20, None).unwrap();
        assert!((q / 1e-32 - 1.).abs() < 1e-14);
        assert!(j.charge_and_slope(f64::MAX, None).is_err());
    }
}
