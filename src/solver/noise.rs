//! Single-sided noise spectrum. One transposed small-signal solve gives the
//! transfer from every independent excitation to the selected output port.
mod sources;
use super::{C, Kind, Matrix, Mode, Solver};
use crate::circuit::NoiseProbe;
use serde::Serialize;
use std::collections::BTreeSet;

#[derive(Debug, Serialize)]
pub struct NoiseContribution {
    pub element: String,
    pub mechanism: &'static str,
    pub output_rms_v: f64,
}

#[derive(Debug, Serialize)]
pub struct NoiseSpectrum {
    pub output: String,
    pub reference: String,
    pub source: String,
    pub input_unit: &'static str,
    pub frequency_hz: Vec<f64>,
    pub gain: Vec<f64>,
    pub output_v_per_sqrt_hz: Vec<f64>,
    pub input_per_sqrt_hz: Vec<Option<f64>>,
    pub output_rms_v: f64,
    pub input_rms: Option<f64>,
    pub contributions: Vec<NoiseContribution>,
    pub warnings: Vec<&'static str>,
}

// A noise generator injects between two KCL rows, or into one branch or
// internal equation (the other row is then the fixed ground).
struct Generator<'a> {
    element: &'a str,
    mechanism: &'static str,
    port: (usize, usize),
    power_at_1hz: f64,
    exponent: f64,
    previous: f64,
    output_power: f64,
}

/// Integrate the power law through two PSD samples in log-log space.
/// f*S(f) is exponential in log(f). Using the larger endpoint avoids overflow
/// for steep roll-offs. The constant-product case includes exact 1/f noise.
fn integrate(lo: f64, hi: f64, left: f64, right: f64) -> f64 {
    if left == right {
        return (hi - lo) * left;
    }
    if left == 0. || right == 0. {
        return (hi - lo) * (0.5 * (left + right));
    }
    let log_width = ((hi - lo) / lo).ln_1p();
    let log_width = if log_width.is_finite() {
        log_width
    } else {
        hi.ln() - lo.ln()
    };
    let slope = (log_width + (right.ln() - left.ln())).abs();
    let mean = if slope == 0. {
        1.
    } else {
        -(-slope).exp_m1() / slope
    };
    (lo * left).max(hi * right) * (mean * log_width)
}

impl Solver<'_> {
    pub(crate) fn noise(
        &self,
        probe: NoiseProbe,
        bias: &[C],
        frequency_hz: Vec<f64>,
    ) -> Result<NoiseSpectrum, String> {
        let circuit = self.circuit;
        let drive = &circuit.elements[probe.source];
        let (input_unit, signal) = match drive.kind {
            Kind::V(_) => ("V", (self.branches[probe.source], 0)),
            Kind::I(_) => ("A", (drive.n, drive.p)),
            _ => return Err("expected independent noise input".into()),
        };
        let mut flags = BTreeSet::new();
        let mut generators = self.generators(bias, &mut flags)?;
        let count = frequency_hz.len();
        if count == 1 {
            flags.insert("single_point");
        }
        let mut gain = Vec::with_capacity(count);
        let mut output_v_per_sqrt_hz = Vec::with_capacity(count);
        let mut input_per_sqrt_hz = Vec::with_capacity(count);
        let mut input_power = Some(0.);
        let mut previous_gain = 0.;
        for (i, &hz) in frequency_hz.iter().enumerate() {
            let mut a = Matrix::adjoint(self.matrix, probe.output, probe.reference);
            self.stamp(
                &mut a,
                Mode::Ac(hz, bias),
                bias,
                false,
                false,
                super::BiasAssist::OFF,
            )?;
            let y = a
                .solve(&self.labels, &self.cache)
                .map_err(|e| format!("noise at {hz} Hz: {e}"))?;
            let transfer = |(p, n): (usize, usize)| (y[p] - y[n]).norm();
            let g = transfer(signal);
            if !g.is_finite() {
                return Err(format!("non-finite noise gain at {hz} Hz"));
            }
            let referred = g > 1e-15;
            if !referred {
                flags.insert("zero_gain");
                input_power = None;
            }
            let mut power = 0.;
            for source in &mut generators {
                let h = transfer(source.port);
                let psd = source.power_at_1hz * hz.powf(-source.exponent) * h * h;
                if !psd.is_finite() {
                    return Err(format!("non-finite noise in {} at {hz} Hz", source.element));
                }
                if i > 0 {
                    let lo = frequency_hz[i - 1];
                    source.output_power += integrate(lo, hz, source.previous, psd);
                    if let Some(sum) = input_power.as_mut() {
                        *sum += integrate(
                            lo,
                            hz,
                            source.previous / previous_gain / previous_gain,
                            psd / g / g,
                        );
                    }
                }
                source.previous = psd;
                power += psd;
            }
            previous_gain = g;
            let output = power.sqrt();
            let input = referred.then(|| output / g);
            if !output.is_finite() || input.is_some_and(|v| !v.is_finite()) {
                return Err(format!("noise density out of range at {hz} Hz"));
            }
            gain.push(g);
            output_v_per_sqrt_hz.push(output);
            input_per_sqrt_hz.push(input);
        }

        let output_power = generators.iter().map(|g| g.output_power).sum::<f64>();
        if !output_power.is_finite() || input_power.is_some_and(|v| !v.is_finite()) {
            return Err("integrated noise out of range".into());
        }
        let mut contributions = generators
            .into_iter()
            .map(|g| NoiseContribution {
                element: g.element.into(),
                mechanism: g.mechanism,
                output_rms_v: g.output_power.sqrt(),
            })
            .collect::<Vec<_>>();
        contributions.sort_by(|a, b| b.output_rms_v.total_cmp(&a.output_rms_v));
        Ok(NoiseSpectrum {
            output: circuit.nodes[probe.output].clone(),
            reference: circuit.nodes[probe.reference].clone(),
            source: drive.name.clone(),
            input_unit,
            frequency_hz,
            gain,
            output_v_per_sqrt_hz,
            input_per_sqrt_hz,
            output_rms_v: output_power.sqrt(),
            input_rms: input_power.map(f64::sqrt),
            contributions,
            warnings: flags.into_iter().collect(),
        })
    }
}
