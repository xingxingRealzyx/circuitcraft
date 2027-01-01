//! Internal representation. Node 0 is ground. All numerical values use SI units.
use num_complex::Complex64;

#[derive(Debug, Clone)]
pub(crate) struct Circuit {
    pub title: String,
    pub temperature_c: f64,
    pub nodes: Vec<String>, // index 0 is "0"
    pub elements: Vec<Element>,
    pub analyses: Vec<Analysis>,
}

#[derive(Debug, Clone)]
pub(crate) struct Element {
    pub name: String,
    pub p: usize,
    pub n: usize,
    pub kind: Kind,
    pub line: usize,
}

#[derive(Debug, Clone)]
pub(crate) enum Kind {
    R(f64),
    C(f64),
    L(f64),
    Saturable(Core),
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
    G {
        plus: usize,
        minus: usize,
        gain: f64,
    },
    S {
        plus: usize,
        minus: usize,
        model: Switch,
    },
    Behavior {
        voltage: bool,
        expr: crate::behavior::Expr,
    },
    CurrentControlled {
        voltage: bool,
        control: String,
        index: usize,
        gain: f64,
    },
    T {
        p2: usize,
        n2: usize,
        z: f64,
        delay: f64,
    },
    Initial(f64),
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

/// Reversible flux law with a positive high-current asymptote.
#[derive(Debug, Clone, Copy)]
pub(crate) struct Core {
    pub l0: f64,
    pub knee: f64,
    pub floor: f64,
}
impl Core {
    pub fn flux(self, i: f64) -> f64 {
        let u = i / self.knee;
        self.l0 * (self.floor * i + (1. - self.floor) * self.knee * u.atan())
    }
    pub fn incremental(self, i: f64) -> f64 {
        let u = i / self.knee;
        self.l0 * (self.floor + (1. - self.floor) / (1. + u * u))
    }
}

#[derive(Debug, Default, Clone)]
pub(crate) struct Source {
    pub sine: Option<Sine>,
    pub pulse: Option<Pulse>,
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
    pub isr: f64, // generation/recombination saturation current, A; zero disables
    pub nr: f64,
    pub vt: f64,
    pub rs: f64,
    pub eg: f64,
    pub xti: f64,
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

#[derive(Debug, Clone)]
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
    pub nfactor: f64, // subthreshold slope factor, 0 selects the original square law
    pub sign: f64,
    pub threshold: f64,
    pub beta: f64,
    pub lambda: f64,
    pub cox_wl: f64, // oxide capacitance over the full gate area, F
    pub body: Diode, // bulk tied to source; is=0 disables conduction only
}

#[derive(Debug, Clone, Copy)]
pub(crate) struct Bipolar {
    pub sign: f64,
    pub forward: Diode,
    pub reverse: Diode,
    pub bf: f64,
    pub br: f64,
    pub ikf: f64, // high-injection knees in A, 0 disables that direction
    pub ikr: f64,
    pub vaf: f64, // Early voltages in V, 0 denotes infinite Early voltage
    pub var: f64,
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

#[derive(Debug, Clone, Copy)]
pub(crate) struct Sine {
    pub offset: f64,
    pub amplitude: f64,
    pub hz: f64,
    pub delay: f64,
    pub damping: f64,
    pub phase: f64,
}

impl Sine {
    pub fn value(self, t: f64) -> f64 {
        let s = (t - self.delay).max(0.);
        let angle = std::f64::consts::TAU * (self.hz * s).fract() + self.phase;
        self.offset + self.amplitude * angle.sin() * (-self.damping * s).exp()
    }
}

#[derive(Debug, Clone, Copy)]
pub(crate) struct Pulse {
    pub low: f64,
    pub high: f64,
    pub delay: f64,
    pub rise: f64,
    pub fall: f64,
    pub width: f64,
    pub period: f64,
}

impl Source {
    pub fn has_waveform(&self) -> bool {
        self.pulse.is_some() || self.sine.is_some() || !self.pwl.is_empty()
    }
    pub fn initial_value(&self) -> f64 {
        if let Some(s) = self.sine {
            s.value(0.)
        } else if let Some(p) = self.pulse {
            p.low
        } else {
            self.pwl.first().map_or(0., |p| p.1)
        }
    }
}

#[derive(Debug, Clone, Copy)]
pub(crate) struct Switch {
    pub ron: f64,
    pub roff: f64,
    pub on: f64,
    pub off: f64,
}
impl Switch {
    // Interpolate log resistance using a cubic with flat endpoints.
    pub fn conductance(self, v: f64) -> (f64, f64) {
        if self.on == self.off {
            return (1. / if v > self.on { self.ron } else { self.roff }, 0.);
        }
        let t = (v - self.off) / (self.on - self.off);
        if t <= 0. {
            return (1. / self.roff, 0.);
        }
        if t >= 1. {
            return (1. / self.ron, 0.);
        }
        let k = self.roff.ln() - self.ron.ln();
        let g = (t * t * (3. - 2. * t) * k - self.roff.ln()).exp();
        (g, g * k * 6. * t * (1. - t) / (self.on - self.off))
    }
}

impl Diode {
    // A model's nominal current is specified at 27 C. The voltage
    // derivative and all stored-charge terms use the same thermal voltage.
    pub fn at_temperature(mut self, c: f64) -> Result<Self, String> {
        if c == crate::solver::TEMP_C {
            return Ok(self);
        }
        let ratio = (c + 273.15) / (crate::solver::TEMP_C + 273.15);
        self.vt = crate::solver::VT * ratio;
        if self.is > 0. {
            let log_scale = (self.xti * ratio.ln() + self.eg * (ratio - 1.) / self.vt) / self.n;
            self.is *= log_scale.exp();
            if !self.is.is_finite() || self.is <= 0. {
                return Err("junction current outside representable temperature range".into());
            }
        }
        if self.isr > 0. {
            let log_scale = (self.xti * ratio.ln() + self.eg * (ratio - 1.) / self.vt) / self.nr;
            self.isr *= log_scale.exp();
            // Silicon built-in potential at T, referenced to the model's
            // nominal VJ. Only the extended diode model enables this law.
            let nominal = crate::solver::TEMP_C + 273.15;
            let band_gap = |t: f64| 1.16 - 7.02e-4 * t * t / (t + 1108.);
            let old = self.junction.potential;
            let vj = band_gap(c + 273.15) + ratio * (old - band_gap(nominal))
                - 3. * self.vt * ratio.ln();
            if !self.isr.is_finite() || self.isr <= 0. || !vj.is_finite() || vj <= 0. {
                return Err("diode recombination outside representable temperature range".into());
            }
            self.junction.potential = vj;
        }
        Ok(self)
    }
}
