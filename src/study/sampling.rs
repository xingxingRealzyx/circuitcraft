//! Deterministic offsets in [-1,1]. Identity preserves the v1 independent stream.
use super::{Mode, Settings, uniform};
use std::f64::consts::{FRAC_PI_6, PI, TAU};

pub(super) struct Sampler {
    pub points: usize,
    factor: Option<Vec<Vec<f64>>>,
}

impl Sampler {
    pub fn new(s: &Settings, points: usize) -> Result<Self, String> {
        let factor = match &s.correlation {
            None => None,
            Some(matrix) if matches!(s.kind, Mode::MonteCarlo) => cholesky(matrix, s.parts.len())?,
            Some(_) => return Err("correlation requires monte_carlo".into()),
        };
        Ok(Self { points, factor })
    }

    pub fn offsets(&self, s: &Settings, row: usize) -> Vec<f64> {
        let n = s.parts.len();
        if let Some(l) = &self.factor {
            // Box-Muller on a separate pair of counter coordinates for each column.
            let seed = s.seed.unwrap();
            let gaussian: Vec<_> = (0..n)
                .map(|j| {
                    let u = (1. - uniform(seed, row, j * 2)) * 0.5;
                    let v = (1. + uniform(seed, row, j * 2 + 1)) * 0.5;
                    (-2. * u.ln()).sqrt() * (TAU * v).cos()
                })
                .collect();
            return l
                .iter()
                .map(|weights| offset(weights.iter().zip(&gaussian).map(|(w, x)| w * x).sum()))
                .collect();
        }
        (0..n)
            .map(|j| match s.kind {
                Mode::Temperature => 0.,
                Mode::Sweep => super::linear(row, self.points),
                Mode::Corners => {
                    if row & (1 << j) == 0 {
                        -1.
                    } else {
                        1.
                    }
                }
                Mode::WorstCase => {
                    let radix = s.points.unwrap_or(3);
                    super::linear((row / radix.pow(j as u32)) % radix, radix)
                }
                Mode::MonteCarlo => uniform(s.seed.unwrap(), row, j),
            })
            .collect()
    }
}

// The requested matrix describes linear correlations of UNIFORM offsets.
// A normal copula produces rho = 6 asin(r/2) / pi, so factor its inverse.
// Allow singular matrices for perfectly (anti-)matched pairs. Never add jitter.
fn cholesky(matrix: &[Vec<f64>], n: usize) -> Result<Option<Vec<Vec<f64>>>, String> {
    if matrix.len() != n || matrix.iter().any(|row| row.len() != n) {
        return Err("correlation must be square in study.parts order".into());
    }
    let mut factor: Vec<Vec<f64>> = Vec::with_capacity(n);
    let mut independent = true;
    let eps = 128. * n as f64 * f64::EPSILON;
    for (i, row) in matrix.iter().enumerate() {
        let mut l = Vec::<f64>::with_capacity(i + 1);
        for (j, &rho) in row.iter().enumerate().take(i + 1) {
            if !(-1.0..=1.0).contains(&rho) || rho != matrix[j][i] || (i == j && rho != 1.) {
                return Err(
                    "correlation requires symmetry, diagonal 1 and entries in [-1,1]".into(),
                );
            }
            independent &= j == i || rho == 0.;
            let r = if rho.abs() == 1. {
                rho
            } else {
                2. * (FRAC_PI_6 * rho).sin()
            };
            let other = if j == i { &l } else { &factor[j] };
            let diff = r - l.iter().zip(other).map(|(x, y)| x * y).sum::<f64>();
            let value = if i == j && diff >= -eps {
                diff.max(0.).sqrt()
            } else if i != j && factor[j][j] > 0. {
                diff / factor[j][j]
            } else if diff.abs() <= eps {
                0.
            } else {
                return Err(
                    "correlation is not positive semidefinite after Gaussian copula conversion"
                        .into(),
                );
            };
            l.push(value);
        }
        factor.push(l);
    }
    Ok((!independent).then_some(factor))
}

// 2 Phi(x) - 1. Expand the integral after factoring out exp(-x²/2).
// All terms have the same sign. Beyond 8.5 sigma the double rounds to +/-1.
fn offset(x: f64) -> f64 {
    if x.abs() >= 8.5 {
        return x.signum();
    }
    let mut term = x;
    let mut sum = x;
    for n in 1..=180 {
        term *= x * x / (2 * n + 1) as f64;
        let next = sum + term;
        if next == sum {
            break;
        }
        sum = next;
    }
    (sum * (-0.5 * x * x).exp() * (2. / PI).sqrt()).clamp(-1., 1.)
}

#[cfg(test)]
mod tests {
    use super::offset;

    #[test]
    fn standard_normal_central_probabilities() {
        for (z, probability) in [
            (0., 0.),
            (1., 0.6826894921370859),
            (2., 0.9544997361036416),
            (4., 0.9999366575163338),
            (8., 0.9999999999999988),
            (10., 1.),
        ] {
            assert!((offset(z) - probability).abs() < 4e-15);
            assert_eq!(offset(z), -offset(-z));
        }
    }
}
