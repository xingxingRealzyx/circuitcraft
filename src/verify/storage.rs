//! Charge and flux on the tighter trajectory. Each pair of observer calls
//! contains an accepted midpoint and endpoint, not a Newton iteration or a
//! TR stage. Integrate the measured port signals, never the companion stamps.
use super::Check;
use crate::circuit::{Circuit, Element, Kind};
use num_complex::Complex64 as C;

pub(super) struct Storage<'a> {
    branches: Vec<Branch<'a>>,
    end: f64,
    mid: Option<f64>,
    complete: bool,
    valid: bool,
    initial_jump: bool,
    charge: Check,
    flux: Check,
}

struct Branch<'a> {
    element: &'a Element,
    index: usize,
    factor: f64,
    capacitor: bool,
    initial: f64,
    last: f64,
    rate: f64,
    mid_rate: f64,
    max_terminal: f64,
    integral: Integral,
}

#[derive(Default)]
struct Integral {
    simpson: f64,
    variation: f64,
    uncertainty: f64,
}

impl Branch<'_> {
    fn terminal(&self, x: &[C]) -> f64 {
        x[self.element.p].re.abs().max(x[self.element.n].re.abs())
    }

    fn read(&mut self, x: &[C], currents: &[C]) -> (f64, f64) {
        // A small differential signal riding on a large common-mode level
        // may have lost significant digits before any quadrature takes place.
        self.max_terminal = self.max_terminal.max(self.terminal(x));
        let v = (x[self.element.p] - x[self.element.n]).re;
        let i = currents[self.index].re;
        if self.capacitor { (v, i) } else { (i, v) }
    }

    fn advance(&mut self, h: f64, end_state: f64, end_rate: f64) {
        let midpoint = h * self.mid_rate;
        let trapezoid = h * (0.5 * self.rate + 0.5 * end_rate);
        let sum = &mut self.integral;
        sum.simpson += midpoint * (2. / 3.) + trapezoid / 3.;
        sum.variation +=
            midpoint.abs() * (2. / 3.) + h * (self.rate.abs() / 6. + end_rate.abs() / 6.);
        // Do not let signed errors at opposite edges cancel. Also account
        // for repeatedly differencing large, nearly equal stored states.
        let common_mode = if self.capacitor { self.factor } else { h };
        sum.uncertainty += 8. * f64::EPSILON * self.max_terminal * common_mode
            + (midpoint - trapezoid).abs()
            + 32. * f64::EPSILON * self.factor * (self.last.abs() + end_state.abs());
        self.last = end_state;
        self.rate = end_rate;
    }

    fn close(&mut self, check: &mut Check, sample: usize, skip: Option<&'static str>) {
        let sum = std::mem::take(&mut self.integral);
        let change = self.factor * (self.last - self.initial);
        self.initial = self.last;
        let allowed = check.absolute_tolerance + check.relative_tolerance * sum.variation;
        if let Some(reason) = skip {
            check.skip(1, reason);
        } else if !sum.variation.is_finite()
            || !sum.uncertainty.is_finite()
            || !sum.simpson.is_finite()
            || !change.is_finite()
        {
            check.skip(1, "storage integral outside numeric range");
        } else if 4. * sum.uncertainty > allowed {
            check.skip(1, "insufficient quadrature resolution");
        } else {
            check.observe(
                &self.element.name,
                sample,
                (sum.simpson - change).abs(),
                sum.variation,
            );
        }
    }
}

impl<'a> Storage<'a> {
    pub(super) fn new(c: &'a Circuit, x: &[C], currents: &[C]) -> Self {
        let mut branches = Vec::new();
        let mut initial_jump = false;
        for (index, element) in c.elements.iter().enumerate() {
            let (factor, capacitor) = match &element.kind {
                Kind::C(value) => (*value, true),
                Kind::L(value) => (*value, false),
                Kind::Initial(_) => {
                    initial_jump = true;
                    continue;
                }
                Kind::V(s) | Kind::I(s) => {
                    initial_jump |= s.has_waveform() && s.initial_value() != s.dc;
                    continue;
                }
                // Saturating magnetics and charge-based semiconductor
                // devices do not satisfy the linear storage law.
                _ => continue,
            };
            let mut b = Branch {
                element,
                index,
                factor,
                capacitor,
                initial: 0.,
                last: 0.,
                rate: 0.,
                mid_rate: 0.,
                max_terminal: 0.,
                integral: Integral::default(),
            };
            (b.last, b.rate) = b.read(x, currents);
            b.initial = b.last;
            branches.push(b);
        }
        Self {
            branches,
            end: 0.,
            mid: None,
            complete: false,
            valid: true,
            initial_jump,
            charge: Check::new("refined_charge", "C", 1e-16, 5e-4),
            flux: Check::new("refined_flux", "Wb", 1e-15, 5e-4),
        }
    }

    pub(super) fn observe(&mut self, t: f64, x: &[C], currents: &[C]) {
        if let Some(mid) = self.mid.take() {
            let h = t - self.end;
            // Must be the actual midpoint of this accepted step.
            self.valid &= self.end < mid && mid < t && mid == self.end + 0.5 * h;
            for b in &mut self.branches {
                let (state, rate) = b.read(x, currents);
                b.advance(h, state, rate);
                b.max_terminal = b.terminal(x);
            }
            self.end = t;
            self.complete = true;
        } else {
            self.mid = Some(t);
            for b in &mut self.branches {
                b.mid_rate = b.read(x, currents).1;
            }
        }
    }

    pub(super) fn close_interval(&mut self, sample: usize) {
        let reason = if !self.valid || !self.complete || self.mid.is_some() {
            Some("incomplete accepted step")
        } else if self.initial_jump {
            Some("initial condition or ideal step")
        } else {
            None
        };
        for b in &mut self.branches {
            let check = if b.capacitor {
                &mut self.charge
            } else {
                &mut self.flux
            };
            b.close(check, sample, reason);
        }
        self.complete = false;
        self.valid = true;
        self.initial_jump = false;
    }

    pub(super) fn finish(self) -> Vec<Check> {
        [self.charge, self.flux]
            .into_iter()
            .filter(|c| c.checked + c.skipped > 0)
            .collect()
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::verify::Status;

    fn component_pair() -> Circuit {
        crate::parse_deck("storage\nC1 cap 0 2u\nL1 coil 0 3m\n.tran 1 2\n.end").unwrap()
    }
    fn pair(t: f64) -> ([C; 3], [C; 2]) {
        // dV/dt=-1 V/s across 2 uF. dI/dt=2 A/s through 3 mH.
        (
            [C::ZERO, C::from(1. - t), C::from(6e-3)],
            [C::from(-2e-6), C::from(2. * t)],
        )
    }

    #[test]
    fn integrates_both_polarities_and_detects_wrong_state_change() {
        let c = component_pair();
        let (x, i) = pair(0.);
        let mut store = Storage::new(&c, &x, &i);
        for t in [0.125, 0.25, 0.625, 1.] {
            let (x, i) = pair(t);
            store.observe(t, &x, &i);
        }
        store.close_interval(1);
        for t in [1.5, 2.] {
            // Reported rates remain smooth, both state changes are corrupted.
            let (x, i) = pair(1. + 0.9 * (t - 1.));
            store.observe(t, &x, &i);
        }
        store.close_interval(2);
        for check in store.finish() {
            assert_eq!((check.checked, check.violations, check.skipped), (2, 1, 0));
            assert_eq!(check.worst.unwrap().sample, 2);
        }
    }

    #[test]
    fn opposite_quadrature_errors_are_not_allowed_to_cancel() {
        let c = component_pair();
        let (x, i) = pair(0.);
        let mut store = Storage::new(&c, &x, &i);
        for (time, delta) in [(0.25, 1e-4), (0.5, 0.), (0.75, -1e-4), (1., 0.)] {
            let (x, mut i) = pair(time);
            i[0].re += delta;
            store.observe(time, &x, &i);
        }
        store.close_interval(1);
        let checks = store.finish();
        assert_eq!(checks[0].status, Status::NotChecked);
        assert_eq!(checks[1].status, Status::Pass);
    }

    #[test]
    fn unresolved_differential_under_large_common_mode_is_not_certified() {
        let c = crate::parse_deck(
            "common
C1 a b 1u
.tran 1 2
.end",
        )
        .unwrap();
        let nodes = [C::ZERO, C::from(1e9), C::from(1e9)];
        let currents = [C::ZERO];
        let mut store = Storage::new(&c, &nodes, &currents);
        store.observe(0.5, &nodes, &currents);
        store.observe(1., &nodes, &currents);
        store.close_interval(1);
        assert_eq!(store.finish()[0].status, Status::NotChecked);
    }

    #[test]
    fn skips_ideal_initial_jump_but_restarts_from_its_endpoint() {
        let c =
            crate::parse_deck("jump\nC1 cap 0 2u\nV1 cap 0 DC 0 PWL(0 1 2 -1)\n.tran 1 2\n.end")
                .unwrap();
        let mut store = Storage::new(&c, &[C::ZERO; 2], &[C::ZERO; 2]);
        for sample in 1..=2 {
            for t in [sample as f64 - 0.5, sample as f64] {
                let (x, i) = pair(t);
                store.observe(t, &x, &i);
            }
            store.close_interval(sample);
        }
        let checks = store.finish();
        assert_eq!(checks.len(), 1);
        assert_eq!((checks[0].checked, checks[0].skipped), (1, 1));
        assert_eq!(checks[0].status, Status::Partial);
    }

    #[test]
    fn actual_refined_rc_rl_trajectories_supply_resolved_intervals() {
        let deck = "parallel
V1 drive 0 PWL(0 0 10u 1)
R1 drive cap 1k
C1 cap 0 1n
R2 drive coil 100
L1 coil 0 1m
.tran 500n 20u
.end";
        let result = crate::verify::verify(deck, crate::Backend::Auto).unwrap();
        let tran = &result.analyses[0];
        for id in ["refined_charge", "refined_flux"] {
            let check = tran.checks.iter().find(|c| c.id == id).unwrap();
            assert!(check.checked > 0, "{check:?}");
            assert_eq!(check.checked + check.skipped, tran.samples - 1);
            assert_eq!(check.violations, 0, "{check:?}");
        }
    }
}
