//! Compare on identical sample coordinates. No interpolation of a discontinuity
//! and no magnitude-only comparison of complex transfer functions.
use super::{AnalysisResult as A, Check, NoiseSpectrum, Traces};

trait Sample: Copy {
    fn diff(self, other: Self) -> f64;
    fn scale(self) -> f64;
}
impl Sample for f64 {
    fn diff(self, other: Self) -> f64 {
        (self - other).abs()
    }
    fn scale(self) -> f64 {
        self.abs()
    }
}
impl Sample for [f64; 2] {
    fn diff(self, other: Self) -> f64 {
        (self[0] - other[0]).hypot(self[1] - other[1])
    }
    fn scale(self) -> f64 {
        self[0].hypot(self[1])
    }
}

fn compare<T: Sample>(a: &Traces<T>, b: &Traces<T>, step: bool) -> Vec<Check> {
    let mut checks = Vec::new();
    for (first, second, mut check) in [
        (
            &a.voltages_v,
            &b.voltages_v,
            if step {
                Check::new("refinement_voltage", "V", 1e-6, 1e-4)
            } else {
                Check::new("backend_voltage", "V", 1e-8, 1e-6)
            },
        ),
        (
            &a.currents_a,
            &b.currents_a,
            if step {
                Check::new("refinement_current", "A", 1e-8, 1e-4)
            } else {
                Check::new("backend_current", "A", 1e-10, 1e-6)
            },
        ),
    ] {
        if first.keys().ne(second.keys()) {
            return vec![incompatible()];
        }
        for (name, values) in first {
            let other = &second[name];
            if other.len() != values.len() {
                return vec![incompatible()];
            }
            for (k, (&x, &y)) in values.iter().zip(other).enumerate() {
                check.observe(name, k, x.diff(y), x.scale().max(y.scale()));
            }
        }
        if check.checked > 0 {
            checks.push(check);
        }
    }
    checks
}

fn incompatible() -> Check {
    let mut c = Check::new("matching_probes_and_axes", "count", 0.5, 0.);
    c.observe("report", 0, 1., 0.);
    c
}

pub(super) fn backend(first: &A, second: &A) -> Vec<Check> {
    match (first, second) {
        (A::Op { data: a }, A::Op { data: b }) => compare(a, b, false),
        (
            A::Dc {
                values: x, data: a, ..
            },
            A::Dc {
                values: y, data: b, ..
            },
        ) if x == y => compare(a, b, false),
        (
            A::Ac {
                frequency_hz: x,
                data: a,
            },
            A::Ac {
                frequency_hz: y,
                data: b,
            },
        ) if x == y => compare(a, b, false),
        (A::Tran { time_s: x, data: a }, A::Tran { time_s: y, data: b }) if x == y => {
            compare(a, b, false)
        }
        (A::Noise(a), A::Noise(b)) if a.frequency_hz == b.frequency_hz => noise_pair(a, b),
        _ => vec![incompatible()],
    }
}

fn noise_pair(a: &NoiseSpectrum, b: &NoiseSpectrum) -> Vec<Check> {
    let mut gain = Check::new(
        "backend_gain",
        if a.input_unit == "A" { "V/A" } else { "V/V" },
        1e-10,
        1e-6,
    );
    let mut out = Check::new("backend_output_density", "V/sqrt(Hz)", 1e-17, 1e-6);
    let mut input = Check::new(
        "backend_input_density",
        if a.input_unit == "A" {
            "A/sqrt(Hz)"
        } else {
            "V/sqrt(Hz)"
        },
        1e-19,
        1e-6,
    );
    for k in 0..a.frequency_hz.len() {
        let (x, y) = (a.output_v_per_sqrt_hz[k], b.output_v_per_sqrt_hz[k]);
        out.observe(&a.output, k, (x - y).abs(), x.max(y));
        let (x, y) = (a.gain[k], b.gain[k]);
        gain.observe(&a.source, k, (x - y).abs(), x.max(y));
        match (a.input_per_sqrt_hz[k], b.input_per_sqrt_hz[k]) {
            (Some(x), Some(y)) => input.observe(&a.source, k, (x - y).abs(), x.max(y)),
            (None, None) => input.skip(1, "zero_gain"),
            _ => return vec![incompatible()],
        }
    }
    vec![gain, out, input]
}

pub(super) fn noise(n: &NoiseSpectrum) -> Vec<Check> {
    let mut input = Check::new("input_referred_noise", "V/sqrt(Hz)", 1e-17, 1e-8);
    for (k, x) in n.input_per_sqrt_hz.iter().enumerate() {
        if let Some(x) = x {
            let out = n.output_v_per_sqrt_hz[k];
            input.observe(&n.source, k, (x * n.gain[k] - out).abs(), out);
        } else {
            input.skip(1, "zero_gain");
        }
    }
    let mut power = Check::new("noise_contributions_rms", "V", 1e-16, 1e-8);
    if n.contributions.is_empty() {
        power.skip(1, "no_noise_generators");
    } else if n.frequency_hz.len() < 2 {
        power.skip(1, "zero_bandwidth");
    } else {
        let rss = n
            .contributions
            .iter()
            .fold(0.0_f64, |s, c| s.hypot(c.output_rms_v));
        power.observe(
            &n.output,
            n.frequency_hz.len() - 1,
            (rss - n.output_rms_v).abs(),
            n.output_rms_v,
        );
    }
    vec![input, power]
}

pub(super) fn refined(base: &Traces<f64>, fine: &Traces<f64>) -> Vec<Check> {
    compare(base, fine, true)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::verify::Status;
    #[test]
    fn equal_magnitude_with_wrong_phase_fails() {
        let mut a = Traces::default();
        a.voltages_v.insert("a".into(), vec![[0., 1.]]);
        let mut b = Traces::default();
        b.voltages_v.insert("a".into(), vec![[0., -1.]]);
        let checks = compare(&a, &b, false);
        assert_eq!(checks[0].status, Status::Fail);
        assert_eq!(checks[0].max_absolute_error, 2.);
        b.voltages_v.clear();
        assert_eq!(compare(&a, &b, false)[0].status, Status::Fail);
    }
}
