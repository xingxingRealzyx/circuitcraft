//! Full-band and in-band single-tone quality and two-tone measurements.
//! Fits operate on the uniform, unwindowed record, independently of FFT bins.
use super::{Backend, C, Cache, Matrix, MatrixInfo, TAU, Tone, fft, tone};
use serde::{Deserialize, Serialize};
use std::f64::consts::SQRT_2;

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(super) struct QualityRequest {
    fundamental_hz: f64,
    full_scale_peak: Option<f64>,
    midscale: Option<f64>,
    quantizer_bits: Option<u8>,
    band_hz: Option<[f64; 2]>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(super) struct TwoTone {
    lower_hz: f64,
    upper_hz: f64,
}

#[derive(Serialize, Debug)]
pub struct Quality {
    pub fundamental: Tone,
    pub coherent: bool,
    pub dc: f64,
    pub signal_rms: f64,
    pub noise_distortion_rms: f64,
    pub thdn_percent: Option<f64>,
    pub thdn_db: Option<f64>,
    pub sinad_db: Option<f64>,
    pub enob_bits: Option<f64>,
    pub full_scale_peak: Option<f64>,
    pub midscale: Option<f64>,
    pub quantizer_bits: Option<u8>,
    pub lsb: Option<f64>,
    pub overrange_samples: Option<usize>,
    pub below_resolution: bool,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub in_band: Option<BandQuality>,
}

#[derive(Serialize, Debug)]
pub struct BandQuality {
    pub band_hz: [f64; 2],
    pub first_bin_hz: f64,
    pub last_bin_hz: f64,
    pub noise_distortion_rms: f64,
    pub thdn_percent: Option<f64>,
    pub thdn_db: Option<f64>,
    pub sinad_db: Option<f64>,
}

#[derive(Serialize, Debug)]
pub struct Product {
    pub name: &'static str,
    pub order: usize,
    pub tone: Tone,
    pub dbc: Option<f64>,
}

#[derive(Serialize, Debug)]
pub struct Intermodulation {
    pub coherent: bool,
    pub dc: f64,
    pub lower: Tone,
    pub upper: Tone,
    pub products: Vec<Product>,
    pub imd2_percent: Option<f64>,
    pub imd3_percent: Option<f64>,
    pub imd_percent: Option<f64>,
    pub worst_close_in_im3_dbc: Option<f64>,
    pub residual_rms: f64,
}

struct Fit {
    dc: f64,
    phasors: Vec<C>,
    residual: f64,
    errors: Vec<C>,
    floor: f64,
    coherent: bool,
}

// Fixed count of frequencies (one or twelve). The columns are DC, cosine
// and sine at each tone. Bin guards keep the normal equations well scaled.
fn fit(
    x: &[f64],
    cycles: &[f64],
    keep_errors: bool,
    warnings: &mut Vec<String>,
) -> Result<Fit, String> {
    let n = x.len() as f64;
    let size = 1 + 2 * cycles.len();
    let max_cycles = cycles.iter().copied().fold(0., f64::max);
    if x.len() <= size || max_cycles >= n / 2. - 0.05 {
        return Err("insufficient samples or requested tone at or above the Nyquist guard".into());
    }
    for (i, &c) in cycles.iter().enumerate() {
        if !c.is_finite()
            || c < 1. - 1e-10
            || cycles[..i]
                .iter()
                .any(|other| (other - c).abs() < 1. - 1e-10)
        {
            return Err(
                "separate DC, carriers, harmonics and intermodulation products by at least one bin"
                    .into(),
            );
        }
    }
    let coherent = cycles.iter().all(|c| (c - c.round()).abs() <= 1e-8);
    if !coherent {
        warnings.push("Non-coherent record. A fixed-frequency fit is used. Repeat with more cycles to check leakage and frequency error.".into());
    }
    let mut gram = vec![0.; size * size];
    let mut rhs = vec![0.; size];
    let mut row = vec![1.; size];
    let mean = x.iter().sum::<f64>() / n;
    let basis = |i: usize, row: &mut [f64]| {
        for (pair, &c) in row[1..].chunks_exact_mut(2).zip(cycles) {
            let (sin, cos) = (TAU * (c * (i as f64 / n)).fract()).sin_cos();
            pair[0] = cos;
            pair[1] = sin;
        }
    };
    for (i, &v) in x.iter().enumerate() {
        basis(i, &mut row);
        for (j, g) in gram.chunks_exact_mut(size).enumerate() {
            rhs[j] += row[j] * (v - mean);
            for (s, &a) in g[..=j].iter_mut().zip(&row) {
                *s += row[j] * a;
            }
        }
    }
    let mut matrix = Matrix::new(MatrixInfo::resolve(size + 1, Backend::Dense)?);
    for j in 0..size {
        matrix.rhs(j + 1, rhs[j]);
        for k in 0..size {
            matrix.add(j + 1, k + 1, gram[j.max(k) * size + j.min(k)]);
        }
    }
    let labels: Vec<_> = (0..=size)
        .map(|i| format!("spectral coefficient {i}"))
        .collect();
    let solution = matrix.solve(&labels, &Cache::default())?;
    let a = &solution[1..];
    let mut sum = 0.;
    let mut errors = if keep_errors {
        Vec::with_capacity(x.len())
    } else {
        Vec::new()
    };
    for (i, &v) in x.iter().enumerate() {
        basis(i, &mut row);
        let error = row
            .iter()
            .zip(a)
            .fold(v - mean, |acc, (r, c)| acc - r * c.re);
        sum += error * error;
        if keep_errors {
            errors.push(C::from(error));
        }
    }
    let phasors = a[1..]
        .chunks_exact(2)
        .map(|p| C::new(p[0].re, -p[1].re))
        .collect();
    // The error floor includes phase evaluation at the largest cycle count.
    let floor = (32. * f64::EPSILON * max_cycles).max(1e-12);
    Ok(Fit {
        dc: mean + a[0].re,
        phasors,
        residual: (sum / n).sqrt(),
        errors,
        floor,
        coherent,
    })
}

impl BandQuality {
    // Parseval's identity on the residual after removing only DC and the
    // fundamental. The real Nyquist bin has no distinct conjugate.
    fn measure([low, high]: [f64; 2], bin: f64, fit: &mut Fit, scale: f64) -> Result<Self, String> {
        let n = fit.errors.len();
        if !fit.coherent || high / bin > n as f64 / 2. + 1e-8 {
            return Err(
                "band_hz requires a coherent fundamental and upper edge at or below Nyquist".into(),
            );
        }
        let start = ((low / bin - 1e-8).ceil() as usize).max(1);
        let end = ((high / bin + 1e-8).floor() as usize).min(n / 2);
        if start >= end {
            return Err("band_hz must contain the fundamental and another non-DC bin".into());
        }
        let spectrum = fft(std::mem::take(&mut fit.errors));
        let energy = (start..=end)
            .map(|k| {
                let copies = if 2 * k == n { 1. } else { 2. };
                copies * spectrum[k].norm_sqr()
            })
            .sum::<f64>();
        let rms = energy.sqrt() / n as f64;
        let noise_distortion_rms = scale_value(rms, scale)?;
        let ratio = (rms > fit.floor && noise_distortion_rms > 0.)
            .then(|| rms * SQRT_2 / fit.phasors[0].norm());
        let thdn_db = ratio.map(|r| 20. * r.log10());
        Ok(Self {
            band_hz: [low, high],
            first_bin_hz: start as f64 * bin,
            last_bin_hz: end as f64 * bin,
            noise_distortion_rms,
            thdn_percent: ratio.map(|r| 100. * r),
            thdn_db,
            sinad_db: thdn_db.map(|d| -d),
        })
    }
}

fn scale_value(v: f64, scale: f64) -> Result<f64, String> {
    let value = v * scale;
    if !value.is_finite() {
        return Err("spectral measurement overflow".into());
    }
    Ok(value)
}

impl QualityRequest {
    pub(super) fn check(&self, harmonic_hz: Option<f64>) -> Result<(), String> {
        if self.fundamental_hz <= 0. || harmonic_hz.is_some_and(|f| f != self.fundamental_hz) {
            return Err("quality needs a positive fundamental_hz matching harmonics".into());
        }
        if self.quantizer_bits.is_some_and(|b| !(2..=24).contains(&b)) {
            return Err("quantizer_bits must be an integer in 2..24".into());
        }
        if self.band_hz.is_some_and(|[a, b]| {
            a < 0. || a > b || a > self.fundamental_hz || b < self.fundamental_hz
        }) {
            return Err("band_hz must be nonnegative and include the fundamental".into());
        }
        match self.full_scale_peak {
            None if self.midscale.is_some() || self.quantizer_bits.is_some() => {
                return Err("midscale and quantizer_bits require full_scale_peak".into());
            }
            Some(peak) => {
                let mid = self.midscale.unwrap_or_default();
                if !peak.is_normal()
                    || peak <= 0.
                    || !(mid.abs() + peak).is_finite()
                    || mid - peak >= mid
                    || mid + peak <= mid
                {
                    return Err("invalid ADC full-scale range".into());
                }
            }
            None => {}
        }
        Ok(())
    }

    // Count excursions before saturation. Input and reconstructed code
    // centers use the same engineering units as the original probe.
    pub(super) fn sample(&self, x: &mut [f64]) -> Result<Option<usize>, String> {
        let Some(fs) = self.full_scale_peak else {
            return Ok(None);
        };
        let mid = self.midscale.unwrap_or_default();
        let mut count = 0;
        if let Some(bits) = self.quantizer_bits {
            let half = (1u32 << (bits - 1)) as f64;
            let step = fs / half;
            if !step.is_normal() || step <= (mid.abs() + fs) * f64::EPSILON {
                return Err("ADC quantization step below numerical resolution".into());
            }
        }
        for value in x {
            if *value < mid - fs || *value > mid + fs {
                count += 1;
            }
            if let Some(bits) = self.quantizer_bits {
                let half = (1u32 << (bits - 1)) as f64;
                let step = fs / half;
                let code = ((*value - mid) / step).floor().clamp(-half, half - 1.);
                *value = mid + (code + 0.5) * step;
            }
        }
        Ok(Some(count))
    }

    pub(super) fn measure(
        self,
        x: &[f64],
        scale: f64,
        bin: f64,
        overrange: Option<usize>,
        warnings: &mut Vec<String>,
    ) -> Result<Quality, String> {
        let cycles = self.fundamental_hz / bin;
        if cycles * 4. >= x.len() as f64 - 1e-8 {
            return Err("quality needs more than four samples per fundamental cycle".into());
        }
        if cycles * 6. >= x.len() as f64 {
            warnings.push("Third harmonic reaches Nyquist. Aliased products can bias the residual. Repeat at a higher rate.".into());
        }
        let mut fit = fit(x, &[cycles], self.band_hz.is_some(), warnings)?;
        let peak = fit.phasors[0].norm();
        if peak <= fit.floor {
            return Err(
                "quality undefined: fundamental absent or below numerical resolution".into(),
            );
        }
        let fundamental = tone(fit.phasors[0], scale, self.fundamental_hz)?;
        let signal_rms = scale_value(peak / SQRT_2, scale)?;
        let noise_distortion_rms = scale_value(fit.residual, scale)?;
        if signal_rms == 0. {
            return Err("quality signal underflow".into());
        }
        let below_resolution = fit.residual <= fit.floor || noise_distortion_rms == 0.;
        if below_resolution {
            warnings.push("Full-band residual below numerical resolution. THD+N, SINAD and ENOB are unavailable.".into());
        }
        let overload = overrange.is_some_and(|n| n > 0);
        if overload {
            warnings.push("Input exceeds the specified ADC span. ENOB is unavailable.".into());
        }
        let ratio = (!below_resolution).then(|| fit.residual * SQRT_2 / peak);
        let thdn_db = ratio.map(|r| 20. * r.log10());
        // log2(full-scale span / (sqrt(12) * residual RMS)). This also
        // corrects for a sine that was recorded below ADC full scale.
        let enob_bits = (!overload && !below_resolution).then(|| {
            self.full_scale_peak.unwrap_or(fundamental.peak).log2()
                - noise_distortion_rms.log2()
                - 0.5 * 3_f64.log2()
        });
        let in_band = self
            .band_hz
            .map(|band| BandQuality::measure(band, bin, &mut fit, scale))
            .transpose()?;
        if in_band.as_ref().is_some_and(|band| band.thdn_db.is_none()) {
            warnings.push("In-band residual below numerical resolution.".into());
        }
        Ok(Quality {
            fundamental,
            coherent: fit.coherent,
            dc: scale_value(fit.dc, scale)?,
            signal_rms,
            noise_distortion_rms,
            thdn_percent: ratio.map(|r| 100. * r),
            thdn_db,
            sinad_db: thdn_db.map(|v| -v),
            enob_bits,
            full_scale_peak: self.full_scale_peak,
            midscale: self
                .full_scale_peak
                .map(|_| self.midscale.unwrap_or_default()),
            quantizer_bits: self.quantizer_bits,
            lsb: self
                .quantizer_bits
                .zip(self.full_scale_peak)
                .map(|(b, fs)| fs / (1u32 << (b - 1)) as f64),
            overrange_samples: overrange,
            below_resolution,
            in_band,
        })
    }
}

impl TwoTone {
    pub(super) fn measure(
        self,
        x: &[f64],
        scale: f64,
        bin: f64,
        warnings: &mut Vec<String>,
    ) -> Result<Intermodulation, String> {
        let (a, b) = (self.lower_hz, self.upper_hz);
        if !(a > 0. && b > a) {
            return Err("intermodulation requires 0 < lower_hz < upper_hz".into());
        }
        // Fit the pure harmonics as nuisance components even though only
        // the cross-products contribute to the intermodulation metric.
        let targets = [
            ("f2-f1", 2, b - a),
            ("f1+f2", 2, a + b),
            ("abs(2f1-f2)", 3, (2. * a - b).abs()),
            ("2f2-f1", 3, 2. * b - a),
            ("2f1+f2", 3, 2. * a + b),
            ("2f2+f1", 3, 2. * b + a),
        ];
        let mut cycles = vec![
            a / bin,
            b / bin,
            2. * a / bin,
            2. * b / bin,
            3. * a / bin,
            3. * b / bin,
        ];
        cycles.extend(targets.iter().map(|(_, _, hz)| hz / bin));
        let fit = fit(x, &cycles, false, warnings)?;
        let p = &fit.phasors;
        let (left, right) = (p[0].norm(), p[1].norm());
        if left.min(right) <= fit.floor {
            return Err("intermodulation needs two observable carriers".into());
        }
        if 3. * b / bin > x.len() as f64 / 4. {
            warnings.push("Fewer than four samples per third harmonic. Repeat at a higher rate to check aliasing.".into());
        }
        let carrier = left.hypot(right);
        let reference = left.max(right);
        let products = targets
            .into_iter()
            .zip(&p[6..])
            .map(|((name, order, hz), &z)| {
                Ok(Product {
                    name,
                    order,
                    tone: tone(z, scale, hz)?,
                    dbc: (z.norm() > fit.floor).then(|| 20. * (z.norm() / reference).log10()),
                })
            })
            .collect::<Result<Vec<_>, String>>()?;
        let worst_close_in_im3_dbc = products[2..4]
            .iter()
            .filter_map(|item| item.dbc)
            .reduce(f64::max);
        let percent = |terms: &[C]| {
            let mag = terms.iter().map(|c| c.norm()).fold(0_f64, f64::hypot);
            terms
                .iter()
                .any(|c| c.norm() > fit.floor)
                .then_some(100. * mag / carrier)
        };
        Ok(Intermodulation {
            coherent: fit.coherent,
            dc: scale_value(fit.dc, scale)?,
            lower: tone(p[0], scale, a)?,
            upper: tone(p[1], scale, b)?,
            products,
            imd2_percent: percent(&p[6..8]),
            imd3_percent: percent(&p[8..]),
            imd_percent: percent(&p[6..]),
            worst_close_in_im3_dbc,
            residual_rms: scale_value(fit.residual, scale)?,
        })
    }
}
