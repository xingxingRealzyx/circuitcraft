//! Internal representation. Node 0 is ground. All numerical values use SI units.
use num_complex::Complex64;

#[derive(Debug)]
pub(crate) struct Circuit {
    pub title: String,
    pub nodes: Vec<String>, // index 0 is "0"
    pub elements: Vec<Element>,
    pub analyses: Vec<Analysis>,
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
    D(Diode),
    M {
        gate: usize,
        model: Mos,
    },
    Q {
        base: usize,
        model: Bipolar,
    },
    E {
        plus: usize,
        minus: usize,
        gain: f64,
    },
    A {
        plus: usize,
        minus: usize,
        high: usize,
        low: usize,
        model: OpAmp,
    },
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

#[derive(Debug, Clone, Copy)]
pub(crate) struct Mos {
    pub sign: f64,
    pub threshold: f64,
    pub beta: f64,
    pub lambda: f64,
}

#[derive(Debug, Clone, Copy)]
pub(crate) struct Bipolar {
    pub sign: f64,
    pub forward: Diode,
    pub reverse: Diode,
    pub bf: f64,
    pub br: f64,
}

#[derive(Debug, Clone, Copy)]
pub(crate) struct OpAmp {
    pub gain: f64,
    pub rout: f64,
    pub tau: f64,
}
