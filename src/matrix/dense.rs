//! Dense complex elimination for small circuit blocks. The ground row is fixed.
//! A zero pivot is reported to the caller, never repaired with a hidden shunt.
use super::{C, Corrections, add_complex};

// Real DC and transient stamps, including most structural zeros, need
// only an absolute value. AC coefficients keep the full complex norm.
#[inline]
fn magnitude(z: C) -> f64 {
    if z.im == 0. { z.re.abs() } else { z.norm() }
}

pub(super) struct Dense {
    rows: Vec<Vec<C>>,
    corrections: Corrections,
}

impl Dense {
    pub fn new(size: usize) -> Self {
        let mut rows = vec![vec![C::ZERO; size + 1]; size];
        rows[0][0] = C::ONE;
        Self {
            rows,
            corrections: Corrections::default(),
        }
    }

    pub fn add(&mut self, row: usize, col: usize, value: impl Into<C>) {
        let lost = add_complex(&mut self.rows[row][col], value.into());
        self.corrections.record(row, col, lost);
    }

    fn finish(&mut self) {
        for ((row, col, _), lost) in std::mem::take(&mut self.corrections).0 {
            self.rows[row][col] += lost;
        }
    }

    pub(super) fn defect(mut self, x: &[C]) -> f64 {
        self.finish();
        let n = x.len();
        let mut norm = 0f64;
        for row in &self.rows {
            let r = row.iter().zip(x).fold(-row[n], |v, (a, x)| v + *a * *x);
            if !r.is_finite() {
                return f64::INFINITY;
            }
            norm = norm.max(r.norm());
        }
        norm
    }

    pub fn solve(mut self, labels: &[String]) -> Result<Vec<C>, String> {
        self.finish();
        let n = self.rows.len();
        for (i, row) in self.rows.iter_mut().enumerate() {
            let scale = row[..n].iter().copied().map(magnitude).fold(0.0, f64::max);
            if scale == 0.0 {
                return Err(format!(
                    "unconstrained {} (floating node or invalid branch)",
                    labels[i]
                ));
            }
            for z in row {
                *z /= scale;
                if !z.is_finite() {
                    return Err("non-finite matrix coefficient".into());
                }
            }
        }
        // Row normalization followed by partial pivoting. Keep the original for a
        // backward-error check, especially important for badly scaled RLC networks.
        let original = self.rows.clone();
        for (k, label) in labels.iter().enumerate() {
            let pivot = (k..n)
                .max_by(|&i, &j| {
                    self.rows[i][k]
                        .norm_sqr()
                        .total_cmp(&self.rows[j][k].norm_sqr())
                })
                .unwrap();
            self.rows.swap(k, pivot);
            let (upper, lower) = self.rows.split_at_mut(k + 1);
            let row = &upper[k];
            if row[k].norm() < 32.0 * f64::EPSILON {
                return Err(format!(
                    "singular or ill-conditioned system at {label}; check ground and ideal sources"
                ));
            }
            for other in lower {
                if other[k] == C::ZERO {
                    continue;
                }
                let multiplier = other[k] / row[k];
                for j in k + 1..=n {
                    other[j] -= multiplier * row[j];
                }
            }
        }

        let mut x = vec![C::ZERO; n];
        for (i, row) in self.rows.iter().enumerate().rev() {
            let mut rhs = row[n];
            for j in i + 1..n {
                rhs -= row[j] * x[j];
            }
            x[i] = rhs / row[i];
            if !x[i].is_finite() {
                return Err(format!("non-finite solution at {}", labels[i]));
            }
        }
        for (i, row) in original.iter().enumerate() {
            let mut residual = -row[n];
            let mut scale = magnitude(row[n]);
            for (&a, &b) in row.iter().zip(&x) {
                if a != C::ZERO {
                    let term = a * b;
                    residual += term;
                    scale += magnitude(term);
                }
            }
            if !residual.is_finite()
                || !scale.is_finite()
                || residual.norm() > 1e-12 + 1e-10 * scale
            {
                return Err(format!("excessive linear residual at {}", labels[i]));
            }
        }
        Ok(x)
    }
}
