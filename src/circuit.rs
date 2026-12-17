//! Internal representation. Node 0 is ground. All numerical values use SI units.
use num_complex::Complex64;
use std::collections::HashMap;

#[derive(Debug)]
pub(crate) struct Circuit {
    pub title: String,
    pub nodes: Vec<String>, // index 0 is "0"
    pub elements: Vec<Element>,
    pub analyses: Vec<Analysis>,
    pub models: HashMap<String, Diode>,
}

#[derive(Debug)]
pub(crate) struct Element {
    pub name: String,
    pub p: usize,
    pub n: usize,
    pub kind: Kind,
    pub line: usize,
}

#[derive(Debug)]
pub(crate) enum Kind {
    R(f64),
    C(f64),
    L(f64),
    V(Source),
    I(Source),
    D(String),
}

#[derive(Debug, Default)]
pub(crate) struct Source {
    pub dc: f64, // if omitted, use PWL value at t=0 (or zero)
    pub ac: Complex64,
    pub pwl: Vec<(f64, f64)>,
}

#[derive(Debug, Clone, Copy)]
pub(crate) struct Diode {
    pub is: f64,
    pub n: f64,
}

#[derive(Debug)]
pub(crate) enum Analysis {
    Op,
    Dc {
        source: String,
        start: f64,
        stop: f64,
        step: f64,
    },
    Ac {
        scale: Scale,
        count: usize,
        start: f64,
        stop: f64,
    },
    Tran {
        step: f64,
        stop: f64,
    },
}

#[derive(Debug, Clone, Copy)]
pub(crate) enum Scale {
    Lin,
    Dec,
}
