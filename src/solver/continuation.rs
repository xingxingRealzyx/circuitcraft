//! Bias continuation and residual line search. A continuation stage is
//! only a seed. No scaled source or artificial shunt survives acceptance.
use super::{C, Kind, Matrix, Mode, Solver};

#[derive(Clone, Copy)]
pub(super) struct BiasAssist {
    pub(super) cold: bool,
    pub(super) scale: f64,
    pub(super) gmin: f64,
}
impl BiasAssist {
    pub(super) const OFF: Self = Self {
        cold: false,
        scale: 1.,
        gmin: 0.,
    };
}

impl Solver<'_> {
    // A saturated G TABLE clamp has zero slope. Its Newton step can
    // jump over the whole conducting region to the opposite plateau.
    // Bisect the skipped intervals by index, sampling inside a segment
    // so the next linearization sees its slope even at a narrow knee.
    pub(super) fn table_damping(&self, x: &[C], next: &[C]) -> f64 {
        let mut bound = 1.0_f64;
        for e in &self.behaviors {
            let Kind::Behavior {
                voltage: false,
                expr,
            } = &e.kind
            else {
                continue;
            };
            let Some(points) = expr.voltage_table(e.p, e.n) else {
                continue;
            };
            // Match the one-sided derivative convention in transfer().
            let region = |v| {
                if v <= points[0].0 {
                    0
                } else {
                    points.partition_point(|&(t, _)| t <= v)
                }
            };
            let (a, b) = (e.voltage(x).re, e.voltage(next).re);
            let (i, j) = (region(a), region(b));
            if i.abs_diff(j) > 1 {
                let k = i.midpoint(j);
                let target = points[k - 1].0.midpoint(points[k].0);
                let alpha = (target - a) / (b - a);
                if alpha > 0. {
                    bound = bound.min(alpha);
                }
            }
        }
        bound
    }

    pub(super) fn continue_bias(&self, mode: Mode<'_>, seed: &[C]) -> Result<Vec<C>, String> {
        debug_assert!(matches!(mode, Mode::Bias | Mode::Dc(..)));
        // Keep all real sources at full strength when a plain gmin
        // continuation suffices. The second route ramps both V and I.
        let mut last = String::new();
        for ramp in [false, true] {
            let mut x = seed.to_vec();
            let stages = if ramp { 16 } else { 1 };
            let source = (1..=stages).map(|k| BiasAssist {
                cold: false,
                scale: k as f64 / stages as f64,
                gmin: 1e-3,
            });
            let remove = [1e-4, 1e-5, 1e-6, 1e-8, 1e-10, 1e-12, 0.]
                .into_iter()
                .map(|gmin| BiasAssist {
                    cold: false,
                    scale: 1.,
                    gmin,
                });
            let mut complete = true;
            for stage in source.chain(remove) {
                match self.newton(mode, &x, stage) {
                    Ok(point) => x = point,
                    Err(e) => {
                        last = e;
                        complete = false;
                        break;
                    }
                }
            }
            if complete {
                return Ok(x);
            }
        }
        if !self.behaviors.is_empty() && self.nonlinear.iter().any(|e| matches!(e.kind, Kind::D(_)))
        {
            // A stiff diode can limit the entire update to microvolts,
            // preventing the behavioral controls from ever switching to
            // their correct startup state. Let those controls settle using
            // only a weak temporary path through each diode. Neither the
            // trial conductance nor the node shunts are accepted.
            let assist = BiasAssist {
                cold: true,
                gmin: 1e-12,
                scale: 1.,
            };
            let mut x = seed.to_vec();
            for i in 0..12 {
                match self.linearize(mode, &x, i == 0, false, assist) {
                    Ok(next) => x = next,
                    Err(_) => return Err(last),
                }
            }
            if let Ok(point) = self.newton(mode, &x, BiasAssist::OFF) {
                return Ok(point);
            }
        }
        Err(last)
    }

    pub(super) fn backtrack(
        &self,
        mode: Mode<'_>,
        x: &[C],
        next: &[C],
        assist: BiasAssist,
        bound: f64,
    ) -> f64 {
        let norm = |state: &[C]| {
            let mut a = Matrix::new(self.matrix);
            if self
                .stamp(&mut a, mode, state, false, false, assist)
                .is_err()
            {
                return f64::INFINITY;
            }
            a.defect(state)
        };
        let initial = norm(x);
        let mut alpha = bound;
        let mut trial = x.to_vec();
        for _ in 0..8 {
            for ((out, a), b) in trial.iter_mut().zip(x).zip(next) {
                *out = *a + (*b - *a) * alpha;
            }
            if norm(&trial) < initial * (1. - 1e-4 * alpha) {
                return alpha;
            }
            alpha *= 0.5;
        }
        // A piecewise source may need a full step to leave a plateau.
        bound
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::Backend;
    #[test]
    fn continuation_removes_shunts_and_restores_full_source_levels() {
        let circuit =
            crate::parser::parse("op\nV1 in 0 7\nR1 in out 1meg\nI1 out 0 2u\n.op\n.end").unwrap();
        for backend in [Backend::Dense, Backend::Sparse] {
            let solver = Solver::new(&circuit, backend).unwrap();
            let x = solver.continue_bias(Mode::Bias, &solver.initial()).unwrap();
            assert!((x[1].re - 7.).abs() < 1e-12 && (x[2].re - 5.).abs() < 1e-12);
            let half = solver
                .newton(
                    Mode::Bias,
                    &x,
                    BiasAssist {
                        cold: false,
                        scale: 0.5,
                        gmin: 0.,
                    },
                )
                .unwrap();
            assert!((half[1].re - 3.5).abs() < 1e-12 && (half[2].re - 2.5).abs() < 1e-12);
        }
    }

    #[test]
    fn continuation_cannot_fix_conflicting_ideal_sources() {
        let circuit =
            crate::parser::parse("op\nV1 in 0 7\nV2 in 0 1\nR1 in 0 100\n.op\n.end").unwrap();
        for backend in [Backend::Dense, Backend::Sparse] {
            let solver = Solver::new(&circuit, backend).unwrap();
            assert!(solver.continue_bias(Mode::Bias, &solver.initial()).is_err());
        }
    }

    #[test]
    fn backtracking_checks_the_nonlinear_equation() {
        let circuit =
            crate::parser::parse("op\nR1 x 0 1meg\nG1 x 0 VALUE={V(x)*V(x)-2}\n.op\n.end").unwrap();
        for backend in [Backend::Dense, Backend::Sparse] {
            let solver = Solver::new(&circuit, backend).unwrap();
            let mut seed = solver.initial();
            seed[1] = C::from(0.1);
            let mut bad = seed.clone();
            bad[1] = C::from(10.);
            let alpha = solver.backtrack(Mode::Bias, &seed, &bad, BiasAssist::OFF, 1.);
            let residual = |x: f64| (x * x + 1e-6 * x - 2.).abs();
            assert!(alpha > 0. && alpha < 1.);
            assert!(residual(0.1 + alpha * 9.9) < residual(0.1));
        }
    }
}
