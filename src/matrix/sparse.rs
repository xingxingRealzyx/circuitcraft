//! Sparse unsymmetric complex LU with row scaling and independently pivoted
//! rows and columns. Indices always refer to original equations/unknowns.
use super::C;
use std::cell::RefCell;
use std::collections::{BTreeMap, BTreeSet, VecDeque};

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

    // Only columns in the pivot row can change. Remove each from the
    // degree index once before elimination, then insert its final count.
    // Individual fill and cancellation events only touch the transpose.
    fn begin_pivot(&mut self, upper: &[Entry], row: usize) {
        for &(j, _) in upper {
            self.order.remove(&(self.rows[j].len(), j));
            self.rows[j].remove(&row);
        }
    }

    fn end_pivot(&mut self, upper: &[Entry]) {
        for &(j, _) in upper {
            self.order.insert((self.rows[j].len(), j));
        }
    }

    fn pop(&mut self) -> Option<(usize, BTreeSet<usize>)> {
        let (_, col) = self.order.pop_first()?;
        Some((col, std::mem::take(&mut self.rows[col])))
    }
}

fn singular(label: &str) -> String {
    format!("singular or ill-conditioned system at {label}; check ground and ideal sources")
}

// Stamps and exact cache keys keep their map representation. During
// elimination a row is a sorted run of coefficients, so adding one
// multiple of the pivot row takes a single merge with a reusable buffer.
fn position(row: &VecDeque<Entry>, col: usize) -> usize {
    row.binary_search_by_key(&col, |entry| entry.0)
        .expect("live column must refer to a coefficient")
}

struct Elimination {
    columns: Columns,
    scratch: Vec<Entry>,
    remaining: usize,
}

impl Elimination {
    fn merge(
        &mut self,
        target: &mut VecDeque<Entry>,
        i: usize,
        upper: &[Entry],
        multiplier: C,
        label: &str,
    ) -> Result<(), String> {
        if upper.is_empty() || multiplier == C::ZERO {
            return Ok(());
        }
        // One supply rail can have thousands of terms. A leaf usually
        // changes only an existing conductance. Update that case in place
        // until the first structural change, then merge the untouched tail.
        let mut upper = upper;
        if target.len() > 128 && target.len() > 16 * upper.len() {
            while let Some(&(j, value)) = upper.first() {
                let delta = multiplier * value;
                if delta != C::ZERO {
                    let Ok(k) = target.binary_search_by_key(&j, |entry| entry.0) else {
                        break;
                    };
                    let v = target[k].1 - delta;
                    if v == C::ZERO {
                        break;
                    }
                    if !v.is_finite() {
                        return Err(singular(label));
                    }
                    target[k].1 = v;
                }
                upper = &upper[1..];
            }
            if upper.is_empty() {
                return Ok(());
            }
        }
        let source = target.make_contiguous();
        let result = &mut self.scratch;
        result.clear();
        let mut k = 0;
        for &(j, value) in upper {
            let delta = multiplier * value;
            if delta == C::ZERO {
                continue;
            }
            // Keep the original arithmetic and update order, including
            // exact zero cancellations and the cumulative fill budget.
            while k < source.len() && source[k].0 < j {
                result.push(source[k]);
                k += 1;
            }
            if k < source.len() && source[k].0 == j {
                let v = source[k].1 - delta;
                if !v.is_finite() {
                    return Err(singular(label));
                }
                if v == C::ZERO {
                    self.columns.rows[j].remove(&i);
                } else {
                    result.push((j, v));
                }
                k += 1;
            } else {
                if !delta.is_finite() {
                    return Err(singular(label));
                }
                self.remaining = self
                    .remaining
                    .checked_sub(1)
                    .ok_or("sparse LU fill budget exceeded")?;
                result.push((j, -delta));
                self.columns.rows[j].insert(i);
            }
        }
        result.extend_from_slice(&source[k..]);
        target.clear();
        target.extend(result.iter().copied());
        Ok(())
    }
}

impl Factors {
    fn factor(
        original: Vec<Row>,
        labels: &[String],
        entries: usize,
        mut work: usize,
    ) -> Result<Self, String> {
        let remaining = entries
            .checked_sub(original.iter().map(Row::len).sum())
            .ok_or("sparse matrix entry budget exceeded")?;
        let mut a: Vec<VecDeque<Entry>> = original
            .iter()
            .map(|r| r.iter().map(|(&j, &v)| (j, v)).collect())
            .collect();
        let mut scales = Vec::with_capacity(a.len());
        for (i, row) in a.iter_mut().enumerate() {
            let scale = row.iter().map(|(_, z)| z.norm()).fold(0., f64::max);
            if scale == 0. {
                return Err(format!(
                    "unconstrained {} (floating node or invalid branch)",
                    labels[i]
                ));
            }
            for (_, value) in row {
                *value /= scale;
                if !value.is_finite() {
                    return Err("non-finite matrix coefficient".into());
                }
            }
            scales.push(scale);
        }

        let mut elimination = Elimination {
            columns: Columns::new(&original),
            remaining,
            scratch: Vec::new(),
        };
        let mut pivots = Vec::with_capacity(a.len());

        while let Some((col, mut affected)) = elimination.columns.pop() {
            // Scaled partial pivoting in this column. Break equal-magnitude
            // ties by shortest row, then prefer the original diagonal.
            let row = affected
                .iter()
                .copied()
                .max_by(|&i, &j| {
                    a[i][position(&a[i], col)]
                        .1
                        .norm_sqr()
                        .total_cmp(&a[j][position(&a[j], col)].1.norm_sqr())
                        .then_with(|| a[j].len().cmp(&a[i].len()))
                        .then_with(|| (i == col).cmp(&(j == col)))
                })
                .ok_or_else(|| singular(&labels[col]))?;
            affected.remove(&row);
            let mut pivot = std::mem::take(&mut a[row]);
            let diagonal = pivot.remove(position(&pivot, col)).unwrap().1;
            if diagonal.norm() < 32. * f64::EPSILON {
                return Err(singular(&labels[col]));
            }
            work = work
                .checked_sub(affected.len().saturating_mul(pivot.len()))
                .ok_or("sparse LU update budget exceeded")?;
            let upper: Vec<Entry> = pivot.into();
            elimination.columns.begin_pivot(&upper, row);
            let mut lower = Vec::with_capacity(affected.len());
            for i in affected {
                let target = &mut a[i];
                let multiplier = target.remove(position(target, col)).unwrap().1 / diagonal;
                if !multiplier.is_finite() {
                    return Err(singular(&labels[col]));
                }
                lower.push((i, multiplier));
                elimination.merge(target, i, &upper, multiplier, &labels[col])?;
            }
            elimination.columns.end_pivot(&upper);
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
