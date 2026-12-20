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
        // Instance capacitances in F. Bulk is tied to source.
        cgs: f64,
        cgd: f64,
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
pub(crate) struct Flicker {
    pub kf: f64,
    pub af: f64,
}

#[derive(Debug, Clone, Copy)]
pub(crate) struct Diode {
    pub flicker: Flicker,
    pub is: f64,
    pub n: f64,
    pub junction: Junction,
}

/// Parameters for a single physical junction. Voltage is positive in forward bias.
#[derive(Debug, Clone, Copy)]
pub(crate) struct Junction {
    pub c0: f64,        // zero-bias depletion capacitance, F
    pub potential: f64, // built-in potential, V
    pub grading: f64,
    pub fc: f64,      // fraction of potential at the continuation point
    pub transit: f64, // ideal diffusion transit time, s
}

impl Default for Junction {
    fn default() -> Self {
        Self {
            c0: 0.,
            potential: 1.,
            grading: 0.5,
            fc: 0.5,
            transit: 0.,
        }
    }
}

impl Junction {
    pub(crate) fn enabled(self) -> bool {
        self.c0 > 0. || self.transit > 0.
    }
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
    Noise {
        probe: NoiseProbe,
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
pub(crate) struct NoiseProbe {
    pub output: usize,
    pub reference: usize,
    pub source: usize,
}

#[derive(Debug, Clone, Copy)]
pub(crate) enum Scale {
    Lin,
    Dec,
}

#[derive(Debug, Clone, Copy)]
pub(crate) struct Mos {
    pub flicker: Flicker, // KF normalized by the instance geometry
    pub nlev: u8,
    pub sign: f64,
    pub threshold: f64,
    pub beta: f64,
    pub lambda: f64,
    pub cox_wl: f64,              // oxide capacitance over the full gate area, F
    pub drain_junction: Junction, // source and bulk are the same terminal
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
    pub en: f64,
    pub input_noise: f64,
    pub corner: f64,
    pub gain: f64,
    pub rout: f64,
    pub tau: f64,
}
