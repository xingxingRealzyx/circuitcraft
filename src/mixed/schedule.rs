//! Merge clock, DAC edges, fixed .tran samples and source breakpoints without
//! allocating a full axis. Clock times are absolute products, never cumulative.
use crate::{Circuit, Kind, axis};

pub(super) const LONG_GRID: usize = 1_000_000;

pub(super) struct Schedule {
    step: f64,
    stop: f64,
    period: f64,
    transition: f64,
    corners: Vec<f64>,
}

pub(super) fn same(a: f64, b: f64) -> bool {
    a.is_finite() && b.is_finite() && (a - b).abs() <= 16. * f64::EPSILON * a.abs().max(b.abs())
}

#[derive(Clone, Copy)]
pub(super) struct Point {
    pub time: f64,
    pub tick: Option<usize>,
    pub edge: bool,
}

#[derive(Clone)]
pub(super) struct Grid<'a> {
    s: &'a Schedule,
    clock: usize,
    regular: usize,
    corner: usize,
    done: bool,
    edge: f64,
}

impl Schedule {
    pub fn new(
        c: &Circuit,
        step: f64,
        stop: f64,
        period: f64,
        transition: f64,
        selected: bool,
    ) -> Result<Self, String> {
        if !(transition > 0. && transition <= period) {
            return Err("mixed needs 0 < transition_s <= period_s".into());
        }
        if step <= 0. || stop <= 0. {
            return Err("transient step and stop must be positive".into());
        }
        let limit = if selected {
            LONG_GRID
        } else {
            axis::MAX_POINTS
        };
        for interval in [step, period] {
            let count = stop / interval;
            if !count.is_finite() || count > (limit - 1) as f64 + 16. * f64::EPSILON * count {
                return Err(format!("mixed analysis exceeds {limit} points"));
            }
        }
        let mut corners = Vec::new();
        for element in &c.elements {
            if let Kind::V(source) | Kind::I(source) = &element.kind {
                source.corners(stop, &mut corners)?;
            }
        }
        corners.sort_unstable_by(f64::total_cmp);
        Ok(Self {
            step,
            stop,
            period,
            transition,
            corners,
        })
    }

    pub fn grid(&self) -> Grid<'_> {
        Grid {
            s: self,
            clock: 0,
            regular: 0,
            corner: 0,
            done: false,
            edge: f64::INFINITY,
        }
    }

    /// A DAC ramp must use the same (possibly snapped) end as the analog
    /// trajectory. Search only within this clock interval, never a second one.
    pub fn edge_after(&self, mut grid: Grid<'_>, tick: usize) -> f64 {
        grid.find(|p| p.edge)
            .map_or(tick as f64 * self.period + self.transition, |p| p.time)
    }

    pub fn stop(&self) -> f64 {
        self.stop
    }
    pub fn transition(&self) -> f64 {
        self.transition
    }
    pub fn period(&self) -> f64 {
        self.period
    }
}

impl Iterator for Grid<'_> {
    type Item = Point;
    fn next(&mut self) -> Option<Point> {
        if self.done {
            return None;
        }
        let s = self.s;
        let regular = self.regular as f64 * s.step;
        let clock = self.clock as f64 * s.period;
        let corner = s.corners.get(self.corner).copied().unwrap_or(f64::INFINITY);
        let first = regular.min(clock).min(corner).min(self.edge).min(s.stop);
        self.done = same(first, s.stop);
        let time = if self.done { s.stop } else { first };
        let edge = same(first, self.edge);
        if edge {
            self.edge = f64::INFINITY;
        }
        if same(first, regular) {
            self.regular += 1;
        }
        while s.corners.get(self.corner).is_some_and(|&t| same(t, first)) {
            self.corner += 1;
        }
        let tick = same(first, clock).then(|| {
            let index = self.clock;
            self.clock += 1;
            self.edge = clock + s.transition;
            index
        });
        Some(Point { time, tick, edge })
    }
}
