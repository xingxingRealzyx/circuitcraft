//! Real-valued sparse refactorization for successive transient Newton solves.
//! Plan only the fill locations. Each stamp, pivot, RHS and residual is numeric.
use super::{
    C, accumulate,
    sparse::{Cache, Sparse},
};
use std::cell::RefCell;
use std::collections::{BTreeMap, BTreeSet};

#[derive(Default)]
pub(crate) struct Reuse(RefCell<Option<Plan>>, pub(crate) std::cell::Cell<usize>);

// Index n denotes the RHS. It fits alongside all unknowns in u16.
type Stamp = (u16, u16, f64);

pub(super) struct Real {
    n: usize,
    data: Vec<Stamp>,
}
struct Plan {
    // Ordered input stamps include structural zeros and duplicate adds.
    // (row, column, destination in matrix or RHS). Row and column include
    // the RHS sentinel n. Slot indices also include structural fill.
    pattern: Vec<(u16, u16, u32)>,
    slots: Vec<(u16, u16)>,
    pivots: Vec<Pivot>,
    scales: Vec<f64>,
    factors: Vec<f64>,
    matrix: Vec<f64>,
    rhs: Vec<f64>,
    work: Vec<f64>,
}
const _: () = assert!(super::MAX_UNKNOWNS <= u16::MAX as usize);
const MAX_SLOTS: usize = 524_288;
const MAX_PRODUCTS: usize = 2_000_000;
const _: () = assert!(MAX_SLOTS <= u32::MAX as usize);

struct Pivot {
    row: usize,
    col: usize,
    diag: usize,
    upper: Vec<(usize, usize)>,
    lower: Vec<(usize, usize)>,
    // One destination per lower × upper pair in their original order.
    // The corresponding source slot already lives in the upper row.
    updates: Vec<u32>,
}

impl Real {
    pub(super) fn new(n: usize) -> Self {
        Self {
            n,
            data: Vec::with_capacity(n * 5),
        }
    }
    pub(super) fn add(&mut self, row: usize, col: usize, v: C) {
        self.data.push((
            row as u16,
            col as u16,
            if v.im == 0. { v.re } else { f64::NAN },
        ));
    }
    pub(super) fn solve(
        self,
        labels: &[String],
        cache: &Cache,
        reuse: &Reuse,
        shifted: bool,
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
            a.add(i as usize, j as usize, C::from(v));
        }
        let x = match a.solve(labels, cache) {
            Err(e) if shifted && e.starts_with("singular or ill-conditioned") => {
                let mut scaled = Sparse::new(self.n);
                for &(i, j, v) in &self.data {
                    scaled.add(i as usize, j as usize, C::from(v));
                }
                return scaled.equilibrate(labels).ok_or(e);
            }
            answer => answer?,
        };
        let order = cache.take_order();
        *slot = Plan::compile(&self.data, &order);
        Ok(x)
    }
}
impl Plan {
    fn compile(data: &[Stamp], order: &[(usize, usize)]) -> Option<Self> {
        let n = order.len();
        if data.len() > MAX_SLOTS {
            return None;
        }
        let mut rows = vec![BTreeMap::new(); n];
        let mut cols = vec![BTreeSet::new(); n];
        let mut slots = Vec::new();
        let mut pattern = Vec::with_capacity(data.len());
        let mut pivots = Vec::with_capacity(n);
        for &(i, j, _) in data {
            let (i, j) = (i as usize, j as usize);
            let dst = if j == n {
                i
            } else {
                *rows[i].entry(j).or_insert_with(|| {
                    cols[j].insert(i);
                    slots.push((i as u16, j as u16));
                    slots.len() - 1
                })
            };
            pattern.push((i as u16, j as u16, dst as u32));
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
                if cost > MAX_PRODUCTS {
                    return None;
                }
                for &(j, _) in &upper {
                    let dst = *rows[i].entry(j).or_insert_with(|| {
                        cols[j].insert(i);
                        slots.push((i as u16, j as u16));
                        slots.len() - 1
                    });
                    if slots.len() > MAX_SLOTS {
                        return None;
                    }
                    updates.push(dst as u32);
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
            pattern,
            slots,
            pivots,
            scales: vec![0.; n],
            factors: vec![0.; size],
            matrix: vec![0.; entries],
            rhs: vec![0.; n],
            work: vec![0.; n],
        })
    }
    fn apply(&mut self, data: &[Stamp]) -> Option<Vec<C>> {
        if data.len() != self.pattern.len() {
            return None;
        }
        let n = self.rhs.len();
        self.rhs.fill(0.);
        self.matrix.fill(0.);
        self.scales.fill(0.);
        // Until scaling, factor and work slots are available to accumulate
        // the same corrections as sparse assembly, without allocating.
        self.work.fill(0.);
        self.factors.fill(0.);
        for (&(i, j, v), &(r, c, dst)) in data.iter().zip(&self.pattern) {
            if (i, j) != (r, c) {
                return None;
            }
            let k = dst as usize;
            let (sum, correction) = if j as usize == n {
                (&mut self.rhs[k], &mut self.work[k])
            } else {
                (&mut self.matrix[k], &mut self.factors[k])
            };
            let lost = accumulate(sum, v);
            if lost != 0. && accumulate(correction, lost) != 0. {
                // The single scratch term is insufficient. Reassemble all
                // stamps with the expandable sparse accumulator.
                return None;
            }
        }
        for ((&(i, _), v), correction) in self.slots.iter().zip(&mut self.matrix).zip(&self.factors)
        {
            *v += correction;
            let i = i as usize;
            self.scales[i] = self.scales[i].max(v.abs());
        }
        let a = &mut self.factors;
        for (k, &(i, _)) in self.slots.iter().enumerate() {
            a[k] = self.matrix[k] / self.scales[i as usize];
        }
        let b = &mut self.work;
        for (i, v) in b.iter_mut().enumerate().skip(1) {
            self.rhs[i] += *v;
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
                let targets = &p.updates[offset..offset + p.upper.len()];
                for (&d, &(_, s)) in targets.iter().zip(&p.upper) {
                    a[d as usize] -= m * a[s];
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
            let i = i as usize;
            let term = value / self.scales[i] * x[j as usize].re;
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
    fn reused_plan_preserves_small_rhs_and_diagonal_after_cancellation() {
        let reuse = Reuse::default();
        let cache = Cache::default();
        let labels = ["0", "out"].map(String::from);
        for expected in [1., 2., -0.5] {
            let mut row = Real::new(2);
            for (col, small) in [(1, 1e-9), (2, 1e-9 * expected)] {
                for v in [1e9, small, -1e9] {
                    row.add(1, col, C::from(v));
                }
            }
            let x = row.solve(&labels, &cache, &reuse, false).unwrap();
            assert_eq!(x[1], C::from(expected));
        }
        assert_eq!(reuse.1.get(), 2);
    }

    #[test]
    fn maximum_rhs_index_is_distinct_from_the_last_diagonal() {
        let n = super::super::MAX_UNKNOWNS;
        let mut m = Real::new(n);
        for i in 1..n {
            m.add(i, i, C::ONE);
        }
        m.add(n - 1, n, C::from(2.));
        let order: Vec<_> = (0..n).map(|i| (i, i)).collect();
        let mut plan = Plan::compile(&m.data, &order).unwrap();
        assert_eq!(plan.apply(&m.data).unwrap()[n - 1], C::from(2.));
        m.data.last_mut().unwrap().2 = -3.;
        let x = plan.apply(&m.data).unwrap();
        assert_eq!(x[n - 1], C::from(-3.));
        assert!(x[..n - 1].iter().all(|&v| v == C::ZERO));
    }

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
            row.solve(&labels, &cache, &reuse, true)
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
