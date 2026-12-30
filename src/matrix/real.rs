//! Real-valued sparse refactorization for successive transient Newton solves.
//! Plan only the fill locations. Each stamp, pivot, RHS and residual is numeric.
use super::{
    C,
    sparse::{Cache, Sparse},
};
use std::cell::RefCell;
use std::collections::{BTreeMap, BTreeSet};

#[derive(Default)]
pub(crate) struct Reuse(RefCell<Option<Plan>>, pub(crate) std::cell::Cell<usize>);

pub(super) struct Real {
    n: usize,
    data: Vec<(usize, usize, f64)>,
}
struct Plan {
    // Ordered input stamps include structural zeros and duplicate adds.
    pattern: Vec<(usize, usize)>,
    destinations: Vec<usize>,
    slots: Vec<(usize, usize)>,
    pivots: Vec<Pivot>,
    scales: Vec<f64>,
    factors: Vec<f64>,
    matrix: Vec<f64>,
    rhs: Vec<f64>,
    work: Vec<f64>,
}
struct Pivot {
    row: usize,
    col: usize,
    diag: usize,
    upper: Vec<(usize, usize)>,
    lower: Vec<(usize, usize)>,
    updates: Vec<(usize, usize)>,
}

impl Real {
    pub(super) fn new(n: usize) -> Self {
        Self {
            n,
            data: Vec::with_capacity(n * 5),
        }
    }
    pub(super) fn add(&mut self, row: usize, col: usize, v: C) {
        self.data
            .push((row, col, if v.im == 0. { v.re } else { f64::NAN }));
    }
    pub(super) fn solve(
        self,
        labels: &[String],
        cache: &Cache,
        reuse: &Reuse,
    ) -> Result<Vec<C>, String> {
        let mut slot = reuse.0.borrow_mut();
        if let Some(plan) = slot.as_mut()
            && let Some(solution) = plan.apply(&self.data)
        {
            reuse.1.set(reuse.1.get() + 1);
            return Ok(solution);
        }
        *slot = None;
        let mut a = Sparse::new(self.n);
        for &(i, j, v) in &self.data {
            a.add(i, j, C::from(v));
        }
        let x = a.solve(labels, cache)?;
        let order = cache.order();
        *slot = Plan::compile(&self.data, &order);
        Ok(x)
    }
}
impl Plan {
    fn compile(data: &[(usize, usize, f64)], order: &[(usize, usize)]) -> Option<Self> {
        let n = order.len();
        let mut rows = vec![BTreeMap::new(); n];
        let mut cols = vec![BTreeSet::new(); n];
        let mut slots = Vec::new();
        let mut destinations = Vec::with_capacity(data.len());
        let mut pivots = Vec::with_capacity(n);
        if data.len() > 524288 {
            return None;
        }
        for &(i, j, _) in data {
            if j == n {
                destinations.push(i);
                continue;
            }
            destinations.push(*rows[i].entry(j).or_insert_with(|| {
                cols[j].insert(i);
                slots.push((i, j));
                slots.len() - 1
            }));
        }
        let entries = slots.len();
        let mut cost = 0usize;
        for &(row, col) in order {
            if col == 0 {
                continue;
            }
            let mut source = std::mem::take(&mut rows[row]);
            let diag = source.remove(&col)?;
            let upper: Vec<_> = source.into_iter().collect();
            for &(j, _) in &upper {
                cols[j].remove(&row);
            }
            let mut lower = Vec::new();
            let mut updates = Vec::new();
            for i in std::mem::take(&mut cols[col]) {
                if i == row {
                    continue;
                }
                let m = rows[i].remove(&col)?;
                lower.push((i, m));
                cost += upper.len();
                if cost > 2_000_000 {
                    return None;
                }
                for &(j, k) in &upper {
                    let dst = *rows[i].entry(j).or_insert_with(|| {
                        cols[j].insert(i);
                        slots.push((i, j));
                        slots.len() - 1
                    });
                    if slots.len() > 524288 {
                        return None;
                    }
                    updates.push((dst, k));
                }
            }
            pivots.push(Pivot {
                row,
                col,
                diag,
                upper,
                lower,
                updates,
            });
        }
        let size = slots.len();
        slots.truncate(entries);
        Some(Self {
            pattern: data.iter().map(|&(i, j, _)| (i, j)).collect(),
            destinations,
            slots,
            pivots,
            scales: vec![0.; n],
            factors: vec![0.; size],
            matrix: vec![0.; entries],
            rhs: vec![0.; n],
            work: vec![0.; n],
        })
    }
    fn apply(&mut self, data: &[(usize, usize, f64)]) -> Option<Vec<C>> {
        if data.len() != self.pattern.len() {
            return None;
        }
        let n = self.rhs.len();
        self.rhs.fill(0.);
        self.matrix.fill(0.);
        self.scales.fill(0.);
        for ((&(i, j, v), &key), &k) in data.iter().zip(&self.pattern).zip(&self.destinations) {
            if (i, j) != key {
                return None;
            }
            if j == n {
                self.rhs[k] += v;
            } else {
                self.matrix[k] += v;
            }
        }
        for (&(i, _), v) in self.slots.iter().zip(&self.matrix) {
            self.scales[i] = self.scales[i].max(v.abs());
        }
        let a = &mut self.factors;
        a.fill(0.);
        for (k, &(i, _)) in self.slots.iter().enumerate() {
            a[k] = self.matrix[k] / self.scales[i];
        }
        let b = &mut self.work;
        for (i, v) in b.iter_mut().enumerate().skip(1) {
            *v = self.rhs[i] / self.scales[i];
        }
        for p in &self.pivots {
            let pivot = a[p.diag];
            if pivot.abs() < 32. * f64::EPSILON || !pivot.is_finite() {
                return None;
            }
            let mut offset = 0;
            for &(row, k) in &p.lower {
                let m = a[k] / pivot;
                if m.abs() > 128. || !m.is_finite() {
                    return None;
                }
                b[row] -= m * b[p.row];
                for &(d, s) in &p.updates[offset..offset + p.upper.len()] {
                    a[d] -= m * a[s];
                }
                offset += p.upper.len();
            }
        }
        let mut x = vec![C::ZERO; n];
        for p in self.pivots.iter().rev() {
            let mut v = b[p.row];
            for &(j, k) in &p.upper {
                v -= a[k] * x[j].re;
            }
            x[p.col].re = v / a[p.diag];
            if !x[p.col].re.is_finite() {
                return None;
            }
        }
        for (i, v) in b.iter_mut().enumerate().skip(1) {
            *v = -self.rhs[i] / self.scales[i];
            self.rhs[i] = v.abs();
        }
        for (&(i, j), &value) in self.slots.iter().zip(&self.matrix) {
            let term = value / self.scales[i] * x[j].re;
            b[i] += term;
            self.rhs[i] += term.abs();
        }
        for (residual, scale) in b.iter().zip(&self.rhs).skip(1) {
            if !residual.is_finite() || !scale.is_finite() || residual.abs() > 1e-12 + 1e-10 * scale
            {
                return None;
            }
        }
        Some(x)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn reuse_recomputes_changed_derivatives_and_repivots_on_a_zero() {
        let reuse = Reuse::default();
        let cache = Cache::default();
        let labels = ["0", "out", "in"].map(String::from);
        let solve = |g: f64, scale: f64| {
            let mut row = Real::new(3);
            for (i, j, v) in [
                (1, 1, g),
                (1, 2, 1.),
                (2, 1, 0.5),
                (2, 2, 1.),
                (1, 3, scale * (g + 2.)),
                (2, 3, scale * 2.5),
            ] {
                row.add(i, j, C::from(v));
            }
            row.solve(&labels, &cache, &reuse)
        };
        for (g, s) in [(2., 1.), (3., 2.), (0., 3.), (-0.5, 4.)] {
            let x = solve(g, s).unwrap();
            assert!((x[1].re - s).abs() < 1e-10);
            assert!((x[2].re - 2. * s).abs() < 1e-10);
        }
        assert!(reuse.1.get() > 0);
        assert!(solve(0.5, 1.).is_err());
        assert!(solve(f64::NAN, 1.).is_err());
    }
}
