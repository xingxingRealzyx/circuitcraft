//! Solver choice is local to the request. Both backends consume the same
//! MNA stamps and fix ground independently of element order.
mod dense;
mod real;
pub(crate) use real::Reuse;
mod sparse;

use dense::Dense;
use num_complex::Complex64 as C;
use serde::Serialize;
use sparse::Sparse;
use std::collections::BTreeMap;

pub(crate) use sparse::Cache;
pub const DENSE_LIMIT: usize = 256;
pub const MAX_UNKNOWNS: usize = 32_768;

// Neumaier summation while stamping. The next term can be larger than
// the running sum (including after cancellation), in either component.
#[inline]
fn accumulate(sum: &mut f64, value: f64) -> f64 {
    let old = *sum;
    *sum = old + value;
    if old.abs() >= value.abs() {
        (old - *sum) + value
    } else {
        (value - *sum) + old
    }
}

#[inline]
fn add_complex(sum: &mut C, value: C) -> C {
    C::new(
        accumulate(&mut sum.re, value.re),
        accumulate(&mut sum.im, value.im),
    )
}

// Only inexact additions need storage. Keep it separate until the end of
// assembly: a subsequent stamp can cancel an entry (even remove a sparse
// slot), leaving its roundoff as the entire coefficient or excitation.
#[derive(Default)]
struct Corrections(BTreeMap<(usize, usize, usize), C>);

impl Corrections {
    fn record(&mut self, row: usize, col: usize, mut lost: C) {
        // A correction can itself suffer cancellation, e.g. 1e30 + 1e9
        // + 1e-9 - 1e9 - 1e30. Allocate another term only if this happens.
        // BTreeMap visits each slot in order from the first term down.
        let mut level = 0;
        while lost != C::ZERO {
            let term = self.0.entry((row, col, level)).or_default();
            if *term == C::ZERO || !lost.is_finite() {
                *term = lost;
                break;
            }
            lost = add_complex(term, lost);
            level += 1;
        }
    }
}

/// Auto preserves the dense solver on small decks. Explicit requests never
/// switch algorithms after a failed factorization.
#[derive(Clone, Copy, Debug, Default, Eq, PartialEq, Serialize)]
#[serde(rename_all = "lowercase")]
pub enum Backend {
    #[default]
    Auto,
    Dense,
    Sparse,
}

/// Includes the ground row, branch currents and private device states.
#[derive(Clone, Copy, Debug, Eq, PartialEq, Serialize)]
pub struct MatrixInfo {
    pub unknowns: usize,
    pub backend: Backend,
}

impl MatrixInfo {
    pub(crate) fn resolve(unknowns: usize, requested: Backend) -> Result<Self, String> {
        if unknowns > MAX_UNKNOWNS {
            return Err(format!(
                "circuit requires {unknowns} unknowns including ground; maximum is {MAX_UNKNOWNS}"
            ));
        }
        let backend = match requested {
            Backend::Auto if unknowns <= DENSE_LIMIT => Backend::Dense,
            Backend::Auto => Backend::Sparse,
            Backend::Dense if unknowns > DENSE_LIMIT => {
                return Err(format!(
                    "dense solver supports up to {DENSE_LIMIT} unknowns including ground; requested {unknowns}, use auto or sparse"
                ));
            }
            backend => backend,
        };
        Ok(Self { unknowns, backend })
    }
}

enum Storage {
    Dense(Dense),
    Sparse(Sparse),
    Real(real::Real),
}

pub(crate) struct Matrix {
    // Empty for the usual absolute solve. In a shifted Newton solve
    // x = origin + dx, every ordinary stamp contributes -A*origin to
    // the RHS. Storage elements supply known differences directly.
    pub(crate) origin: Vec<C>,
    transposed: bool,
    storage: Storage,
    n: usize,
}

impl Matrix {
    pub fn transient(info: MatrixInfo) -> Self {
        if info.backend != Backend::Sparse {
            return Self::new(info);
        }
        Self {
            storage: Storage::Real(real::Real::new(info.unknowns)),
            n: info.unknowns,
            origin: Vec::new(),
            transposed: false,
        }
    }
    pub fn refactor(
        self,
        labels: &[String],
        cache: &Cache,
        reuse: &Reuse,
    ) -> Result<Vec<C>, String> {
        if let Storage::Real(r) = self.storage {
            r.solve(labels, cache, reuse, !self.origin.is_empty())
        } else {
            self.solve(labels, cache)
        }
    }
    pub fn new(info: MatrixInfo) -> Self {
        let n = info.unknowns;
        let storage = match info.backend {
            Backend::Dense => Storage::Dense(Dense::new(n)),
            Backend::Sparse => Storage::Sparse(Sparse::new(n)),
            Backend::Auto => unreachable!("resolve backend before stamping"),
        };
        Self {
            storage,
            n,
            origin: Vec::new(),
            transposed: false,
        }
    }

    /// Stamp the ordinary AC equations into Aᵀ, with the voltage observation
    /// replacing all independent AC excitations in the right-hand side.
    pub fn adjoint(info: MatrixInfo, output: usize, reference: usize) -> Self {
        let mut a = Self::new(info);
        a.rhs(output, 1.);
        a.rhs(reference, -1.);
        a.transposed = true;
        a
    }

    pub fn add(&mut self, row: usize, col: usize, value: impl Into<C>) {
        let value = value.into();
        if col < self.n && !self.origin.is_empty() {
            self.rhs(row, -self.origin[col] * value);
        }
        self.increment(row, col, value);
    }
    /// Coefficient already expressed in terms of the Newton increment.
    pub fn increment(&mut self, row: usize, col: usize, value: impl Into<C>) {
        if row == 0 || col == 0 {
            return;
        }
        let (row, col) = if self.transposed {
            if col == self.n {
                return;
            }
            (col, row)
        } else {
            (row, col)
        };
        match &mut self.storage {
            Storage::Dense(d) => d.add(row, col, value),
            Storage::Real(s) => s.add(row, col, value.into()),
            Storage::Sparse(s) => s.add(row, col, value.into()),
        }
    }

    pub fn rhs(&mut self, row: usize, value: impl Into<C>) {
        self.add(row, self.n, value);
    }

    /// Infinity norm of the unscaled physical residual, for choosing
    /// a Newton step only. Acceptance uses the full component checks.
    pub fn defect(self, x: &[C]) -> f64 {
        match self.storage {
            Storage::Dense(a) => a.defect(x),
            Storage::Sparse(a) => a.defect(x),
            Storage::Real(_) => unreachable!(),
        }
    }

    pub fn solve(self, labels: &[String], cache: &Cache) -> Result<Vec<C>, String> {
        match self.storage {
            Storage::Dense(d) => d.solve(labels),
            Storage::Real(_) => unreachable!(),
            Storage::Sparse(s) => s.solve(labels, cache),
        }
    }
}
