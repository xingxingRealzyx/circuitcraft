//! Sparse unsymmetric complex LU with row scaling and independently pivoted
//! rows and columns. Indices always refer to original equations/unknowns.
use super::C;
use std::cell::RefCell;
use std::collections::{BTreeMap, BTreeSet};

type Row = BTreeMap<usize, C>;
type Entry = (usize, C);

// Count initial entries and every subsequent fill, including entries later
// cancelled. Also cap work for matrices that become dense during elimination.
const MAX_ENTRIES: usize = 524_288;
const MAX_UPDATES: usize = 32_000_000;

pub(super) struct Sparse {
    rows: Vec<Row>,
    rhs: Vec<C>,
}

/// A single exact match, scoped to a Solver. Never keyed just by sparsity,
/// since the derivative, frequency, step size or bias may change the numbers.
#[derive(Default)]
pub(crate) struct Cache(RefCell<Option<Factors>>);

impl Cache {
    pub(super) fn order(&self) -> Vec<(usize, usize)> {
        self.0
            .borrow()
            .as_ref()
            .unwrap()
            .pivots
            .iter()
            .map(|p| (p.row, p.col))
            .collect()
    }
}
impl Sparse {
    pub fn new(n: usize) -> Self {
        let mut rows = vec![Row::new(); n];
        rows[0].insert(0, C::ONE);
        Self {
            rows,
            rhs: vec![C::ZERO; n],
        }
    }

    pub fn add(&mut self, row: usize, col: usize, value: C) {
        if col == self.rhs.len() {
            self.rhs[row] += value;
        } else if value != C::ZERO {
            let v = self.rows[row].entry(col).or_default();
            *v += value;
            if *v == C::ZERO {
                self.rows[row].remove(&col);
            }
        }
    }

    pub(super) fn defect(&self, x: &[C]) -> f64 {
        let mut norm = 0f64;
        for (row, b) in self.rows.iter().zip(&self.rhs) {
            let r = row.iter().fold(-*b, |v, (&j, a)| v + *a * x[j]);
            if !r.is_finite() {
                return f64::INFINITY;
            }
            norm = norm.max(r.norm());
        }
        norm
    }

    pub fn solve(self, labels: &[String], cache: &Cache) -> Result<Vec<C>, String> {
        let mut slot = cache.0.borrow_mut();
        if let Some(f) = slot.as_ref()
            && self.rows == f.original
        {
            return f.solve(self.rhs, labels);
        }
        // Release old fill before creating the next set of factors.
        *slot = None;
        let factors = Factors::factor(self.rows, labels, MAX_ENTRIES, MAX_UPDATES)?;
        let result = factors.solve(self.rhs, labels)?;
        *slot = Some(factors);
        Ok(result)
    }
}

struct Pivot {
    row: usize,
    col: usize,
    diagonal: C,
    upper: Vec<Entry>,
    lower: Vec<Entry>,
}

struct Factors {
    original: Vec<Row>,
    scales: Vec<f64>,
    pivots: Vec<Pivot>,
}

/// Sparse transpose for finding the affected rows, ordered by the number of
/// equations in each live column. A high-fanout supply is usually taken late.
struct Columns {
    rows: Vec<BTreeSet<usize>>,
    order: BTreeSet<(usize, usize)>,
}

impl Columns {
    fn new(rows: &[Row]) -> Self {
        let mut columns = vec![BTreeSet::new(); rows.len()];
        for (i, row) in rows.iter().enumerate() {
            for &j in row.keys() {
                columns[j].insert(i);
            }
        }
        let order = columns
            .iter()
            .enumerate()
            .map(|(j, c)| (c.len(), j))
            .collect();
        Self {
            rows: columns,
            order,
        }
    }

    fn update(&mut self, col: usize, row: usize, insert: bool) {
        let rows = &mut self.rows[col];
        self.order.remove(&(rows.len(), col));
        if insert {
            rows.insert(row);
        } else {
            rows.remove(&row);
        }
        self.order.insert((rows.len(), col));
    }

    fn pop(&mut self) -> Option<(usize, BTreeSet<usize>)> {
        let (_, col) = self.order.pop_first()?;
        Some((col, std::mem::take(&mut self.rows[col])))
    }
}

fn singular(label: &str) -> String {
    format!("singular or ill-conditioned system at {label}; check ground and ideal sources")
}

impl Factors {
    fn factor(
        original: Vec<Row>,
        labels: &[String],
        entries: usize,
        mut work: usize,
    ) -> Result<Self, String> {
        let mut remaining = entries
            .checked_sub(original.iter().map(Row::len).sum())
            .ok_or("sparse matrix entry budget exceeded")?;
        let mut a = original.clone();
        let mut scales = Vec::with_capacity(a.len());
        for (i, row) in a.iter_mut().enumerate() {
            let scale = row.values().map(|z| z.norm()).fold(0., f64::max);
            if scale == 0. {
                return Err(format!(
                    "unconstrained {} (floating node or invalid branch)",
                    labels[i]
                ));
            }
            for value in row.values_mut() {
                *value /= scale;
                if !value.is_finite() {
                    return Err("non-finite matrix coefficient".into());
                }
            }
            scales.push(scale);
        }

        let mut columns = Columns::new(&a);
        let mut pivots = Vec::with_capacity(a.len());
        while let Some((col, mut affected)) = columns.pop() {
            // Scaled partial pivoting in this column. Break equal-magnitude
            // ties by shortest row, then prefer the original diagonal.
            let row = affected
                .iter()
                .copied()
                .max_by(|&i, &j| {
                    a[i][&col]
                        .norm_sqr()
                        .total_cmp(&a[j][&col].norm_sqr())
                        .then_with(|| a[j].len().cmp(&a[i].len()))
                        .then_with(|| (i == col).cmp(&(j == col)))
                })
                .ok_or_else(|| singular(&labels[col]))?;
            affected.remove(&row);
            let mut pivot = std::mem::take(&mut a[row]);
            let diagonal = pivot.remove(&col).unwrap();
            if diagonal.norm() < 32. * f64::EPSILON {
                return Err(singular(&labels[col]));
            }
            work = work
                .checked_sub(affected.len().saturating_mul(pivot.len()))
                .ok_or("sparse LU update budget exceeded")?;
            let upper: Vec<_> = pivot.into_iter().collect();
            for &(j, _) in &upper {
                columns.update(j, row, false);
            }
            let mut lower = Vec::with_capacity(affected.len());
            for i in affected {
                let target = &mut a[i];
                let multiplier = target.remove(&col).unwrap() / diagonal;
                if !multiplier.is_finite() {
                    return Err(singular(&labels[col]));
                }
                lower.push((i, multiplier));
                for &(j, value) in &upper {
                    let delta = multiplier * value;
                    if delta == C::ZERO {
                        continue;
                    }
                    match target.entry(j) {
                        std::collections::btree_map::Entry::Occupied(mut e) => {
                            let v = e.get_mut();
                            *v -= delta;
                            if !v.is_finite() {
                                return Err(singular(&labels[col]));
                            }
                            if *v == C::ZERO {
                                e.remove();
                                columns.update(j, i, false);
                            }
                        }
                        std::collections::btree_map::Entry::Vacant(e) => {
                            if !delta.is_finite() {
                                return Err(singular(&labels[col]));
                            }
                            remaining = remaining
                                .checked_sub(1)
                                .ok_or("sparse LU fill budget exceeded")?;
                            e.insert(-delta);
                            columns.update(j, i, true);
                        }
                    }
                }
            }
            pivots.push(Pivot {
                row,
                col,
                diagonal,
                upper,
                lower,
            });
        }
        Ok(Self {
            original,
            scales,
            pivots,
        })
    }

    fn solve(&self, mut rhs: Vec<C>, labels: &[String]) -> Result<Vec<C>, String> {
        for (b, s) in rhs.iter_mut().zip(&self.scales) {
            *b /= *s;
            if !b.is_finite() {
                return Err("non-finite matrix coefficient".into());
            }
        }
        let original_rhs = rhs.clone();
        for p in &self.pivots {
            let b = rhs[p.row];
            for &(row, m) in &p.lower {
                rhs[row] -= m * b;
            }
        }
        let mut x = vec![C::ZERO; rhs.len()];
        for p in self.pivots.iter().rev() {
            let mut b = rhs[p.row];
            for &(col, coeff) in &p.upper {
                b -= coeff * x[col];
            }
            x[p.col] = b / p.diagonal;
            if !x[p.col].is_finite() {
                return Err(format!("non-finite solution at {}", labels[p.col]));
            }
        }
        // Check the original, scaled MNA equations, never just the factors.
        for (i, row) in self.original.iter().enumerate() {
            let mut residual = -original_rhs[i];
            let mut scale = residual.norm();
            for (&col, coeff) in row {
                let term = (*coeff / self.scales[i]) * x[col];
                residual += term;
                scale += term.norm();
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

#[cfg(test)]
mod tests;
