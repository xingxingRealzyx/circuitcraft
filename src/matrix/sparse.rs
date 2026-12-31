//! Sparse unsymmetric complex LU with row scaling and independently pivoted
//! rows and columns. Indices always refer to original equations/unknowns.
use super::{C, Corrections, add_complex};
use std::cell::RefCell;
use std::collections::{BTreeMap, BTreeSet, VecDeque};

// Most stamps touch only a few nodes. Keep a short sorted array per row
// during assembly. A high-fanout rail switches to tree-based accumulation
// before insertions into its middle would become quadratic.
#[derive(Clone)]
enum Row {
    Packed(Vec<Entry>),
    Rail(BTreeMap<usize, C>),
}

impl Default for Row {
    fn default() -> Self {
        Self::Packed(Vec::new())
    }
}
impl Row {
    fn add(&mut self, col: usize, value: C) -> C {
        let mut lost = C::ZERO;
        match self {
            Self::Rail(row) => {
                let v = row.entry(col).or_default();
                lost = add_complex(v, value);
                if *v == C::ZERO {
                    row.remove(&col);
                }
            }
            Self::Packed(row) => match row.binary_search_by_key(&col, |e| e.0) {
                Ok(k) => {
                    lost = add_complex(&mut row[k].1, value);
                    if row[k].1 == C::ZERO {
                        row.remove(k);
                    }
                }
                Err(k) => {
                    row.insert(k, (col, C::ZERO + value));
                    if row.len() > 64 {
                        *self = Self::Rail(row.drain(..).collect());
                    }
                }
            },
        }
        lost
    }
    fn into_sorted(self) -> Vec<Entry> {
        match self {
            Self::Packed(row) => row,
            Self::Rail(row) => row.into_iter().collect(),
        }
    }
    fn defect(&self, b: C, x: &[C]) -> C {
        let term = |v: C, (j, a): Entry| v + a * x[j];
        match self {
            Self::Packed(row) => row.iter().copied().fold(-b, term),
            Self::Rail(row) => row.iter().map(|(&j, &v)| (j, v)).fold(-b, term),
        }
    }
}

type Entry = (usize, C);

// Count initial entries and every subsequent fill, including entries later
// cancelled. Also cap work for matrices that become dense during elimination.
const BASE_SIZE: usize = 8192;
const BASE_ENTRIES: usize = 524_288;
const BASE_UPDATES: usize = 32_000_000;

// Keep the old ceiling for circuits within the original size range. Larger
// decks may spend the same amount per unknown up to the hard size limit.
fn budgets(n: usize) -> (usize, usize) {
    let size = n.clamp(BASE_SIZE, super::MAX_UNKNOWNS);
    (
        (BASE_ENTRIES / BASE_SIZE) * size,
        ((BASE_UPDATES as u64 * size as u64) / BASE_SIZE as u64) as usize,
    )
}

const _: () = assert!(super::MAX_UNKNOWNS <= 1 << 15);
const _: () = assert!(BASE_ENTRIES * (super::MAX_UNKNOWNS / BASE_SIZE) <= u32::MAX as usize);

pub(super) struct Sparse {
    rows: Vec<Row>,
    rhs: Vec<C>,
    corrections: Corrections,
}

/// A single exact match, scoped to a Solver. Never keyed just by sparsity,
/// since the derivative, frequency, step size or bias may change the numbers.
#[derive(Default)]
pub(crate) struct Cache(RefCell<Option<Factors>>);

impl Cache {
    // Gear compiles a separate numeric plan. Retain the pivot order
    // but release the now superseded factors before its allocation.
    pub(super) fn take_order(&self) -> Vec<(usize, usize)> {
        self.0
            .take()
            .unwrap()
            .pivots
            .into_iter()
            .map(|p| (p.row, p.col))
            .collect()
    }
}
impl Sparse {
    pub fn new(n: usize) -> Self {
        debug_assert!((1..=super::MAX_UNKNOWNS).contains(&n));
        let mut rows = vec![Row::default(); n];
        rows[0].add(0, C::ONE);
        Self {
            rows,
            rhs: vec![C::ZERO; n],
            corrections: Corrections::default(),
        }
    }

    pub fn add(&mut self, row: usize, col: usize, value: C) {
        if value == C::ZERO {
            return;
        }
        let lost = if col == self.rhs.len() {
            add_complex(&mut self.rhs[row], value)
        } else {
            self.rows[row].add(col, value)
        };
        self.corrections.record(row, col, lost);
    }

    fn finish(&mut self) {
        for ((row, col, _), lost) in std::mem::take(&mut self.corrections).0 {
            if col == self.rhs.len() {
                self.rhs[row] += lost;
            } else if lost != C::ZERO {
                self.rows[row].add(col, lost);
            }
        }
    }

    pub(super) fn defect(mut self, x: &[C]) -> f64 {
        self.finish();
        let mut norm = 0f64;
        for (row, b) in self.rows.iter().zip(&self.rhs) {
            let r = row.defect(*b, x);
            if !r.is_finite() {
                return f64::INFINITY;
            }
            norm = norm.max(r.norm());
        }
        norm
    }

    // A sub-picosecond charge equation can dwarf its own current
    // coefficient by 15 or more orders of magnitude. Balance the units
    // of each column before row scaling and retry the pivot.
    // Powers of two preserve the significands and no coefficient is
    // dropped. Repivot, then check the original equations in their
    // original units. The transient cache never sees the scaled order.
    pub(super) fn equilibrate(mut self, labels: &[String]) -> Option<Vec<C>> {
        self.finish();
        let rows: Vec<_> = self.rows.into_iter().map(Row::into_sorted).collect();
        let mut col_max = vec![0_f64; self.rhs.len()];
        let mut row_max = Vec::with_capacity(self.rhs.len());
        for row in &rows {
            let scale = row.iter().map(|(_, v)| v.norm()).fold(0., f64::max);
            if scale == 0. || !scale.is_finite() {
                return None;
            }
            row_max.push(scale);
            for &(j, v) in row {
                col_max[j] = col_max[j].max(v.norm());
            }
        }
        if col_max.iter().all(|&v| v < 1e12) {
            return None;
        }
        let mut balanced = Self {
            rows: vec![Row::default(); rows.len()],
            rhs: self.rhs.clone(),
            corrections: Corrections::default(),
        };
        for v in &mut col_max {
            if *v == 0. {
                return None;
            }
            *v = 2f64.powi((-0.5 * v.log2()).floor() as i32);
            if !v.is_finite() {
                return None;
            }
        }
        for (src, dst) in rows.iter().zip(&mut balanced.rows) {
            for &(j, v) in src {
                let a = v * col_max[j];
                if !a.is_finite() || a == C::ZERO {
                    return None;
                }
                dst.add(j, a);
            }
        }
        let mut x = balanced.solve(labels, &Cache::default()).ok()?;
        for (v, scale) in x.iter_mut().zip(col_max) {
            *v *= scale;
            if !v.is_finite() {
                return None;
            }
        }
        for (i, row) in rows.iter().enumerate() {
            let mut r = -self.rhs[i] / row_max[i];
            let mut norm = r.norm();
            for &(j, a) in row {
                let t = (a / row_max[i]) * x[j];
                r += t;
                norm += t.norm();
            }
            if !r.is_finite() || !norm.is_finite() || r.norm() > 1e-12 + 1e-10 * norm {
                return None;
            }
        }
        Some(x)
    }

    pub fn solve(mut self, labels: &[String], cache: &Cache) -> Result<Vec<C>, String> {
        self.finish();
        let rows: Vec<_> = self.rows.into_iter().map(Row::into_sorted).collect();
        let mut slot = cache.0.borrow_mut();
        if let Some(f) = slot.as_ref()
            && rows == f.original
        {
            return f.solve(self.rhs, labels);
        }
        // Release old fill before creating the next set of factors.
        *slot = None;
        let (entries, updates) = budgets(rows.len());
        let factors = Factors::factor(rows, labels, entries, updates)?;
        let result = factors.solve(self.rhs, labels)?;
        *slot = Some(factors);
        Ok(result)
    }
}

struct Pivot {
    row: usize,
    col: usize,
    diagonal: C,
    upper: u32,
    lower: u32,
    end: u32,
}

// Each pivot owns two consecutive ranges. Storing the coefficients in flat
// arrays frees the capacity of the eliminated live row immediately. Preserve
// both parts of complex coefficients, even the sign of zero in real systems.
struct Coefficients {
    index: Vec<u16>,
    real: Vec<f64>,
    imag: Option<Vec<f64>>,
}

impl Coefficients {
    fn new(capacity: usize, complex: bool) -> Self {
        Self {
            index: Vec::with_capacity(capacity),
            real: Vec::with_capacity(capacity),
            imag: complex.then(|| Vec::with_capacity(capacity)),
        }
    }

    fn offset(&self) -> u32 {
        self.index.len() as u32
    }

    // A real system requires 15 index bits. Its spare bit stores the sign
    // of the imaginary zero. Complex systems keep the imaginary array.
    fn push(&mut self, index: usize, value: C) {
        debug_assert!(index < super::MAX_UNKNOWNS);
        self.real.push(value.re);
        let mut code = index as u16;
        if let Some(imag) = &mut self.imag {
            imag.push(value.im);
        } else {
            debug_assert!(value.im == 0.);
            code |= u16::from(value.im.is_sign_negative()) << 15;
        }
        self.index.push(code);
    }

    fn get(&self, k: u32) -> Entry {
        let k = k as usize;
        let code = self.index[k];
        let im = if let Some(imag) = &self.imag {
            imag[k]
        } else {
            f64::from_bits((code as u64 >> 15) << 63)
        };
        ((code & 0x7fff) as usize, C::new(self.real[k], im))
    }
}

struct Factors {
    original: Vec<Vec<Entry>>,
    scales: Vec<f64>,
    pivots: Vec<Pivot>,
    coefficients: Coefficients,
}

/// Sparse transpose for finding the affected rows, ordered by the number of
/// equations in each live column. A high-fanout supply is usually taken late.
struct Columns {
    rows: Vec<Column>,
    order: DegreeIndex,
}

// Addressable binary min-heap, one slot per live column. Updating a
// degree needs no allocations and keeps (degree, column) order on ties.
#[derive(Debug)]
struct DegreeIndex {
    heap: Vec<(usize, usize)>,
    index: Vec<usize>,
}
impl DegreeIndex {
    fn new(rows: &[Column]) -> Self {
        let mut heap: Vec<_> = rows.iter().enumerate().map(|(j, c)| (c.len(), j)).collect();
        heap.sort_unstable();
        let mut index = vec![0; heap.len()];
        for (k, &(_, j)) in heap.iter().enumerate() {
            index[j] = k;
        }
        Self { heap, index }
    }
    fn pop(&mut self) -> Option<usize> {
        let &(_, j) = self.heap.first()?;
        self.heap.swap_remove(0);
        if !self.heap.is_empty() {
            self.restore(0);
        }
        Some(j)
    }
    fn update(&mut self, col: usize, degree: usize) {
        let k = self.index[col];
        if self.heap[k].0 == degree {
            return;
        }
        self.heap[k].0 = degree;
        self.restore(k);
    }
    fn restore(&mut self, mut k: usize) {
        let key = self.heap[k];
        while k > 0 {
            let parent = (k - 1) / 2;
            if self.heap[parent] <= key {
                break;
            }
            self.heap[k] = self.heap[parent];
            self.index[self.heap[k].1] = k;
            k = parent;
        }
        while 2 * k + 1 < self.heap.len() {
            let mut next = 2 * k + 1;
            if next + 1 < self.heap.len() && self.heap[next + 1] < self.heap[next] {
                next += 1;
            }
            if self.heap[next] >= key {
                break;
            }
            self.heap[k] = self.heap[next];
            self.index[self.heap[k].1] = k;
            k = next;
        }
        self.heap[k] = key;
        self.index[key.1] = k;
    }
}
// Most live columns are short. Keep their row indices sorted and packed
// without a tree node per leaf. Promote high-fanout rails once to retain
// logarithmic inserts and deletes without switching near the cutoff.
#[derive(Clone, Debug, Eq, PartialEq)]
enum Column {
    Packed(Vec<u16>),
    Tree(BTreeSet<u16>),
}

impl Default for Column {
    fn default() -> Self {
        Self::Packed(Vec::new())
    }
}

impl Column {
    fn len(&self) -> usize {
        match self {
            Self::Packed(row) => row.len(),
            Self::Tree(row) => row.len(),
        }
    }
    fn remove(&mut self, i: usize) {
        let i = i as u16;
        match self {
            Self::Packed(row) => {
                row.remove(row.binary_search(&i).unwrap());
            }
            Self::Tree(row) => {
                row.remove(&i);
            }
        }
    }
    fn insert(&mut self, i: usize) {
        let i = i as u16;
        match self {
            Self::Packed(row) => {
                let k = row.binary_search(&i).unwrap_err();
                row.insert(k, i);
                if row.len() > 256 {
                    *self = Self::Tree(row.iter().copied().collect());
                }
            }
            Self::Tree(row) => {
                row.insert(i);
            }
        }
    }
    fn into_rows(self) -> Vec<u16> {
        match self {
            Self::Packed(row) => row,
            Self::Tree(row) => row.into_iter().collect(),
        }
    }
}

impl Columns {
    fn new(rows: &[Vec<Entry>]) -> Self {
        let mut columns = vec![Column::default(); rows.len()];
        for (i, row) in rows.iter().enumerate() {
            for &(j, _) in row {
                columns[j].insert(i);
            }
        }
        let order = DegreeIndex::new(&columns);
        Self {
            rows: columns,
            order,
        }
    }

    // Only columns in the pivot row can change. Defer heap updates until
    // the final counts are known, even if a column changes many times.
    fn begin_pivot(&mut self, upper: &[Entry], row: usize) {
        for &(j, _) in upper {
            self.rows[j].remove(row);
        }
    }

    fn end_pivot(&mut self, upper: &[Entry]) {
        for &(j, _) in upper {
            self.order.update(j, self.rows[j].len());
        }
    }

    fn pop(&mut self) -> Option<(usize, Vec<u16>)> {
        let col = self.order.pop()?;
        Some((col, std::mem::take(&mut self.rows[col]).into_rows()))
    }
}

fn singular(label: &str) -> String {
    format!("singular or ill-conditioned system at {label}; check ground and ideal sources")
}

// During elimination a row is a sorted run of coefficients. Adding one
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
                    self.columns.rows[j].remove(i);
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
        original: Vec<Vec<Entry>>,
        labels: &[String],
        entries: usize,
        mut work: usize,
    ) -> Result<Self, String> {
        let remaining = entries
            .checked_sub(original.iter().map(Vec::len).sum())
            .ok_or("sparse matrix entry budget exceeded")?;
        let mut a: Vec<VecDeque<Entry>> = original
            .iter()
            .map(|r| r.iter().copied().collect())
            .collect();
        let mut scales = Vec::with_capacity(a.len());
        let mut complex = false;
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
                complex |= value.im != 0.;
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
        // No fill is typical for a simple chain. For larger, denser input
        // reserve the bounded fill space to avoid copying entire factors as
        // they grow. Only pages containing actual entries are written.
        let initial = entries - remaining;
        let capacity = if a.len() >= 1024 && initial > 4 * a.len() {
            entries
        } else {
            initial
        } - a.len();
        let mut coefficients = Coefficients::new(capacity, complex);

        while let Some((col, affected)) = elimination.columns.pop() {
            // Scaled partial pivoting in this column. Break equal-magnitude
            // ties by shortest row, then prefer the original diagonal.
            let affected = affected.iter().copied().map(usize::from);
            let row = affected
                .clone()
                .max_by(|&i, &j| {
                    a[i][position(&a[i], col)]
                        .1
                        .norm_sqr()
                        .total_cmp(&a[j][position(&a[j], col)].1.norm_sqr())
                        .then_with(|| a[j].len().cmp(&a[i].len()))
                        .then_with(|| (i == col).cmp(&(j == col)))
                })
                .ok_or_else(|| singular(&labels[col]))?;
            let mut pivot = std::mem::take(&mut a[row]);
            let diagonal = pivot.remove(position(&pivot, col)).unwrap().1;
            if diagonal.norm() < 32. * f64::EPSILON {
                return Err(singular(&labels[col]));
            }
            work = work
                .checked_sub((affected.len() - 1).saturating_mul(pivot.len()))
                .ok_or("sparse LU update budget exceeded")?;
            let start = coefficients.offset();
            let upper = pivot.make_contiguous();
            for &(j, value) in upper.iter() {
                coefficients.push(j, value);
            }
            let lower = coefficients.offset();
            elimination.columns.begin_pivot(upper, row);
            for i in affected.filter(|&i| i != row) {
                let target = &mut a[i];
                let multiplier = target.remove(position(target, col)).unwrap().1 / diagonal;
                if !multiplier.is_finite() {
                    return Err(singular(&labels[col]));
                }
                coefficients.push(i, multiplier);
                elimination.merge(target, i, upper, multiplier, &labels[col])?;
            }
            elimination.columns.end_pivot(upper);
            pivots.push(Pivot {
                row,
                col,
                diagonal,
                upper: start,
                lower,
                end: coefficients.offset(),
            });
        }
        Ok(Self {
            original,
            scales,
            pivots,
            coefficients,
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
            for k in p.lower..p.end {
                let (row, m) = self.coefficients.get(k);
                rhs[row] -= m * b;
            }
        }
        let mut x = vec![C::ZERO; rhs.len()];
        for p in self.pivots.iter().rev() {
            let mut b = rhs[p.row];
            for k in p.upper..p.lower {
                let (col, coeff) = self.coefficients.get(k);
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
            for &(col, coeff) in row {
                let term = (coeff / self.scales[i]) * x[col];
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
