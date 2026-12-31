//! Spectra and harmonic distortion of uniform voltage or current records.
mod quality;
use crate::{
    Analysis, Backend, MatrixInfo, Solver, StepControl,
    axis::MAX_POINTS,
    matrix::{Cache, Matrix},
    study::Probe,
};
use num_complex::Complex64 as C;
pub use quality::{BandQuality, Intermodulation, Product, Quality};
use quality::{QualityRequest, TwoTone};
use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};
use std::f64::consts::{PI, TAU};

pub const MAX_REQUEST_BYTES: usize = 3 * crate::MAX_INPUT_BYTES;

#[derive(Clone, Copy, Debug, Default, Deserialize, Serialize)]
#[serde(rename_all = "lowercase")]
pub enum Window {
    #[default]
    Rectangular,
    Hann,
}

#[derive(Debug, Serialize)]
#[serde(tag = "kind", rename_all = "lowercase")]
pub enum Origin {
    Samples,
    Transient {
        netlist_sha256: String,
        matrix: MatrixInfo,
        temperature_c: f64,
        target: String,
        reference: Option<String>,
        extra_breakpoints: usize,
        #[serde(skip_serializing_if = "unit_stride")]
        stride: usize,
    },
}

#[derive(Debug, Serialize)]
pub struct Report {
    pub format: &'static str,
    pub version: &'static str,
    pub input_sha256: String,
    pub source: Origin,
    pub probe: Probe,
    pub unit: &'static str,
    pub samples: usize,
    pub start_s: f64,
    pub sample_rate_hz: f64,
    pub bin_hz: f64,
    pub window: Window,
    pub coherent_gain: f64,
    pub mean: f64,
    pub rms: f64,
    pub bins: Vec<Tone>,
    pub harmonics: Option<Harmonics>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub quality: Option<Quality>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub intermodulation: Option<Intermodulation>,
    pub warnings: Vec<String>,
}

#[derive(Debug, Serialize)]
pub struct Tone {
    pub frequency_hz: f64,
    pub peak: f64,
    pub phase_deg: Option<f64>,
}

#[derive(Debug, Serialize)]
pub struct Harmonics {
    pub fundamental_hz: f64,
    pub cycles: f64,
    pub coherent: bool,
    pub dc: f64,
    pub orders: Vec<Tone>,
    pub thd_percent: f64,
    pub residual_rms: f64,
}

/// Analyze a JSON request using automatic transient solver selection.
pub fn solve(input: &str) -> Result<Report, String> {
    solve_with_backend(input, Backend::Auto)
}

/// Select the circuit solver when using a transient as the source.
pub fn solve_with_backend(input: &str, backend: Backend) -> Result<Report, String> {
    if input.len() > MAX_REQUEST_BYTES {
        return Err("spectrum request exceeds 6 MiB".into());
    }
    let Request {
        source,
        window,
        harmonics,
        quality,
        intermodulation,
    } = serde_json::from_str(input).map_err(|e| format!("invalid spectrum request: {e}"))?;
    if intermodulation.is_some() && (harmonics.is_some() || quality.is_some()) {
        return Err("intermodulation needs a separate two-tone record".into());
    }
    if let Some(spec) = &quality {
        spec.check(harmonics.as_ref().map(|h| h.fundamental_hz))?;
    }
    if let Some(Fit {
        fundamental_hz,
        max_order,
    }) = &harmonics
        && (*fundamental_hz <= 0. || !(2..=32).contains(max_order))
    {
        return Err("harmonics needs positive fundamental_hz and max_order in 2..32".into());
    }
    let mut record = source.read(backend)?;
    let n = record.values.len();
    let bin_hz = record.rate / n as f64;
    if !bin_hz.is_normal() || !(1. / bin_hz).is_finite() {
        return Err("invalid sampling frequency or duration".into());
    }
    let mut warnings = Vec::new();
    if let Origin::Transient { stride, .. } = &record.origin
        && *stride > 1
    {
        warnings.push(format!("Transient samples use stride {stride} without a digital anti-alias filter. Check the analog bandwidth."));
    }
    if let Origin::Transient {
        extra_breakpoints, ..
    } = &record.origin
        && *extra_breakpoints != 0
    {
        warnings.push(format!(
            "{extra_breakpoints} off-grid source breakpoints excluded from the FFT. Reduce the transient output step to resolve fast edges."
        ));
    }
    // The FFT, harmonics and quality measurement use the same ADC codes.
    let adc = quality
        .as_ref()
        .map(|s| s.sample(&mut record.values))
        .transpose()?;
    // Keep both the FFT butterflies and sum-of-squares bounded on every input.
    let scale = record.values.iter().map(|x| x.abs()).fold(0., f64::max);
    if scale != 0. {
        for x in &mut record.values {
            *x /= scale;
        }
    }
    let x = &record.values;
    let mean = x.iter().sum::<f64>() / n as f64;
    let rms = (x.iter().map(|v| v * v).sum::<f64>() / n as f64).sqrt();
    let quality = quality
        .zip(adc)
        .map(|(s, a)| s.measure(x, scale, bin_hz, a, &mut warnings))
        .transpose()?;
    let intermodulation = intermodulation
        .map(|s| s.measure(x, scale, bin_hz, &mut warnings))
        .transpose()?;
    let harmonics = harmonics
        .map(|spec| fit(x, scale, mean, bin_hz, spec, &mut warnings))
        .transpose()?;
    let coherent_gain = match window {
        Window::Rectangular => 1.,
        Window::Hann => 0.5,
    };
    let mut signal = Vec::with_capacity(n);
    for (i, &sample) in x.iter().enumerate() {
        let w = match window {
            Window::Rectangular => 1.,
            Window::Hann => 0.5 - 0.5 * (TAU * i as f64 / n as f64).cos(),
        };
        signal.push(C::new(sample * w, 0.));
    }
    let mut bins = Vec::with_capacity(n / 2 + 1);
    for (k, z) in fft(signal).into_iter().take(n / 2 + 1).enumerate() {
        let copies = if k == 0 || k * 2 == n { 1. } else { 2. };
        let normalized = z * (copies / (n as f64 * coherent_gain));
        bins.push(tone(normalized, scale, k as f64 * bin_hz)?);
    }
    Ok(Report {
        format: "circuitcraft.spectrum/1",
        version: env!("CARGO_PKG_VERSION"),
        input_sha256: format!("{:x}", Sha256::digest(input.as_bytes())),
        source: record.origin,
        probe: record.probe,
        unit: match record.probe {
            Probe::Voltage => "V",
            Probe::Current => "A",
        },
        samples: n,
        start_s: record.start_s,
        sample_rate_hz: record.rate,
        bin_hz,
        window,
        coherent_gain,
        mean: mean * scale,
        rms: rms * scale,
        bins,
        harmonics,
        quality,
        intermodulation,
        warnings,
    })
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Request {
    source: Source,
    #[serde(default)]
    window: Window,
    harmonics: Option<Fit>,
    quality: Option<QualityRequest>,
    intermodulation: Option<TwoTone>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Fit {
    fundamental_hz: f64,
    max_order: usize,
}

#[derive(Deserialize)]
#[serde(tag = "kind", rename_all = "lowercase", deny_unknown_fields)]
enum Source {
    Samples {
        probe: Probe,
        values: Vec<f64>,
        sample_rate_hz: Option<f64>,
        time_s: Option<Vec<f64>>,
    },
    Transient {
        netlist: String,
        probe: Probe,
        target: String,
        reference: Option<String>,
        #[serde(default)]
        start_s: f64,
        stop_s: Option<f64>,
        #[serde(default = "default_stride")]
        stride: usize,
    },
}

fn default_stride() -> usize {
    1
}

fn unit_stride(stride: &usize) -> bool {
    *stride == 1
}

struct Record {
    origin: Origin,
    values: Vec<f64>,
    rate: f64,
    start_s: f64,
    probe: Probe,
}

fn sample_count(n: usize) -> Result<(), String> {
    if !(8..=MAX_POINTS).contains(&n) {
        return Err(format!("spectrum needs 8..{MAX_POINTS} uniform samples"));
    }
    Ok(())
}

impl Source {
    fn read(self, backend: Backend) -> Result<Record, String> {
        match self {
            Self::Samples {
                values,
                probe,
                sample_rate_hz,
                time_s,
            } => {
                sample_count(values.len())?;
                let (rate, start_s) = match (sample_rate_hz, time_s) {
                    (Some(rate), None) if rate > 0. => (rate, 0.),
                    (None, Some(t)) => {
                        if t.len() != values.len() {
                            return Err("time_s and values lengths differ".into());
                        }
                        let step = (t[t.len() - 1] - t[0]) / (t.len() - 1) as f64;
                        if !step.is_normal()
                            || step <= 0.
                            || t.windows(2).any(|pair| pair[1] <= pair[0])
                            || t.iter()
                                .enumerate()
                                .any(|(i, &time)| (((time - t[0]) / step) - i as f64).abs() > 1e-7)
                        {
                            return Err("time_s must be strictly increasing and uniform".into());
                        }
                        (step.recip(), t[0])
                    }
                    _ => return Err("supply either a positive sample_rate_hz or time_s".into()),
                };
                Ok(Record {
                    origin: Origin::Samples,
                    values,
                    rate,
                    start_s,
                    probe,
                })
            }
            Self::Transient {
                netlist,
                probe,
                target,
                reference,
                start_s,
                stop_s,
                stride,
            } => {
                let circuit = crate::parse_deck(&netlist)?;
                let [Analysis::Tran { step, stop }] = circuit.analyses.as_slice() else {
                    return Err("spectrum requires exactly one .tran analysis".into());
                };
                let (step, stop) = (*step, *stop);
                if !(step > 0. && stop > 0. && start_s >= 0.)
                    || stop_s.is_some_and(|t| t - stop > 16. * f64::EPSILON * stop)
                {
                    return Err("spectrum interval must lie inside the transient".into());
                }
                // The right endpoint is a periodic duplicate on a coherent record.
                let index = |time: f64| -> Result<usize, String> {
                    let i = time / step;
                    if !(0.0..=MAX_POINTS as f64).contains(&i) || (i - i.round()).abs() > 1e-8 {
                        return Err("spectrum bounds must be on the .tran output grid".into());
                    }
                    Ok(i.round() as usize)
                };
                let first = index(start_s)?;
                let end = index(stop_s.unwrap_or(stop))?;
                if stride == 0 {
                    return Err("spectrum stride must be a positive integer".into());
                }
                sample_count(end.saturating_sub(first).div_ceil(stride))?;
                let matches = |s: &&String| !s.starts_with('@') && s.eq_ignore_ascii_case(&target);
                let target = match probe {
                    Probe::Voltage => circuit.nodes.iter().skip(1).find(matches),
                    Probe::Current => circuit.elements.iter().map(|e| &e.name).find(matches),
                }
                .ok_or_else(|| format!("unknown or ground probe target {target}"))?
                .clone();
                let reference = match reference {
                    None => None,
                    Some(_) if matches!(probe, Probe::Current) => {
                        return Err("current probes cannot specify reference".into());
                    }
                    Some(node) => {
                        let name = circuit
                            .nodes
                            .iter()
                            .find(|n| !n.starts_with('@') && n.eq_ignore_ascii_case(&node))
                            .ok_or_else(|| format!("unknown reference node {node}"))?;
                        if *name == target {
                            return Err("target and reference must differ".into());
                        }
                        Some(name.clone())
                    }
                };
                let solver = Solver::new(&circuit, backend)?;
                solver.check_returns(false)?;
                let matrix = solver.matrix;
                let time_s = crate::axis::times(&circuit, step, stop)?;
                let node_index = |name: &str| {
                    circuit
                        .nodes
                        .iter()
                        .position(|n| n == name)
                        .expect("resolved probe")
                };
                let k = match probe {
                    Probe::Voltage => node_index(&target),
                    Probe::Current => circuit
                        .elements
                        .iter()
                        .position(|e| e.name == target)
                        .expect("resolved probe"),
                };
                let common = reference.as_deref().map(node_index).unwrap_or(0);
                let mut raw = Vec::with_capacity(time_s.len());
                solver.transient(&time_s, &mut StepControl::new(), |x, a| {
                    raw.push(match probe {
                        Probe::Voltage => x[k].re - x[common].re,
                        Probe::Current => a[k].re,
                    })
                })?;
                // Select actual solver samples. Never interpolate or treat the
                // inserted PWL/PULSE breakpoints as uniformly spaced points.
                let mut values = Vec::with_capacity(end - first);
                let mut count = 0;
                for (i, &t) in time_s.iter().enumerate() {
                    let pos = t / step;
                    let tol = 16. * f64::EPSILON * pos.max(1.);
                    if pos >= end as f64 - tol {
                        break;
                    }
                    if pos < first as f64 - tol {
                        continue;
                    }
                    count += 1;
                    let next = (first + values.len()) as f64;
                    if (pos - next).abs() <= tol {
                        let value = raw[i];
                        if !value.is_finite() {
                            return Err("non-finite transient probe value".into());
                        }
                        values.push(value);
                    }
                }
                if values.len() != end - first {
                    return Err("transient result is missing uniform grid samples".into());
                }
                let origin = Origin::Transient {
                    netlist_sha256: format!("{:x}", Sha256::digest(netlist.as_bytes())),
                    matrix,
                    temperature_c: circuit.temperature_c,
                    target,
                    reference,
                    extra_breakpoints: count - values.len(),
                    stride,
                };
                if stride > 1 {
                    values = values.into_iter().step_by(stride).collect();
                }
                Ok(Record {
                    values,
                    probe,
                    origin,
                    start_s: first as f64 * step,
                    rate: (step * stride as f64).recip(),
                })
            }
        }
    }
}

// Iterative radix 2 butterflies. Inverse transforms include the 1/n scale.
fn radix2(data: &mut [C], inverse: bool) {
    let n = data.len();
    debug_assert!(n.is_power_of_two() && n > 1);
    let shift = n.leading_zeros() + 1;
    for i in 0..n {
        let j = i.reverse_bits() >> shift;
        if i < j {
            data.swap(i, j);
        }
    }
    let sign = if inverse { 1. } else { -1. };
    let mut len = 2;
    while len <= n {
        let half = len / 2;
        for k in 0..half {
            let twiddle = C::cis(sign * TAU * k as f64 / len as f64);
            for pair in data.chunks_exact_mut(len) {
                let a = pair[k];
                let b = pair[k + half] * twiddle;
                pair[k] = a + b;
                pair[k + half] = a - b;
            }
        }
        len *= 2;
    }
    if inverse {
        for z in data {
            *z /= n as f64;
        }
    }
}

// Bluestein convolution handles odd and non-power-of-two record lengths.
// Reduce k² modulo 2n before converting to radians to preserve small phases.
fn fft(mut data: Vec<C>) -> Vec<C> {
    let n = data.len();
    if n.is_power_of_two() {
        radix2(&mut data, false);
        return data;
    }
    let m = (2 * n - 1).next_power_of_two();
    let chirp = |k: usize| {
        let k = k as u64;
        C::cis(PI * (k * k % (2 * n as u64)) as f64 / n as f64)
    };
    let mut kernel = vec![C::ZERO; m];
    kernel[0] = C::ONE;
    for k in 1..n {
        let phase = chirp(k);
        kernel[k] = phase;
        kernel[m - k] = phase;
        data[k] *= phase.conj();
    }
    data.resize(m, C::ZERO);
    radix2(&mut data, false);
    radix2(&mut kernel, false);
    for (z, w) in data.iter_mut().zip(kernel) {
        *z *= w;
    }
    radix2(&mut data, true);
    data.truncate(n);
    for (k, z) in data.iter_mut().enumerate() {
        *z *= chirp(k).conj();
    }
    data
}

fn tone(phasor: C, scale: f64, frequency_hz: f64) -> Result<Tone, String> {
    let amplitude = phasor.norm();
    let peak = amplitude * scale;
    if !peak.is_finite() || !frequency_hz.is_finite() {
        return Err("spectrum amplitude or frequency overflow".into());
    }
    Ok(Tone {
        frequency_hz,
        peak,
        phase_deg: (amplitude > 1e-12).then(|| phasor.arg().to_degrees()),
    })
}

// Unweighted least squares for DC and the +/- frequency pairs. The design
// columns are exp(j*k*angle), so each Gram entry depends only on k-l.
// Accumulate the first 2H Fourier moments in O(NH), then solve a small
// (2H+1) system using the existing pivoted dense solver with its ground row.
fn fit(
    x: &[f64],
    scale: f64,
    mean: f64,
    bin_hz: f64,
    spec: Fit,
    warnings: &mut Vec<String>,
) -> Result<Harmonics, String> {
    let Fit {
        fundamental_hz: hz,
        max_order: h,
    } = spec;
    if x.len() <= 2 * h + 1 {
        return Err("max_order needs 2..32 with at least 2*max_order+2 samples".into());
    }
    let n = x.len() as f64;
    let cycles = hz / bin_hz;
    if !cycles.is_finite() || cycles < 1. - 1e-10 {
        return Err("fundamental_hz must cover at least one cycle".into());
    }
    if cycles * h as f64 >= n / 2. - 0.05 {
        return Err("highest harmonic must lie more than 0.05 bin below Nyquist".into());
    }
    let coherent = (cycles - cycles.round()).abs() <= 1e-8;
    if !coherent {
        warnings.push("Non-integer cycles cause FFT leakage. Harmonic amplitudes use a joint sinusoidal fit at the requested frequency.".into());
    }
    if cycles * h as f64 > n / 4. {
        warnings.push("Fewer than four samples per highest harmonic cycle. Check aliasing with a higher sample rate.".into());
    }
    let d = 2 * h + 1;
    let mut gram = vec![C::ZERO; d];
    let mut rhs = vec![C::ZERO; h + 1];
    let rotation = |i: usize| C::cis(-TAU * (cycles * (i as f64 / n)).fract());
    for (i, &v) in x.iter().enumerate() {
        let step = rotation(i);
        let mut z = C::ONE;
        for (k, g) in gram.iter_mut().enumerate() {
            *g += z;
            if k <= h {
                rhs[k] += z * (v - mean);
            }
            z *= step;
        }
    }
    let mut normal = Matrix::new(MatrixInfo::resolve(d + 1, Backend::Dense)?);
    for r in 0..d {
        for c in 0..d {
            let g = gram[r.abs_diff(c)];
            normal.add(r + 1, c + 1, if r >= c { g } else { g.conj() });
        }
        let y = rhs[r.abs_diff(h)];
        normal.rhs(r + 1, if r >= h { y } else { y.conj() });
    }
    let labels: Vec<_> = (0..=d)
        .map(|i| format!("harmonic coefficient {i}"))
        .collect();
    let coeff = normal.solve(&labels, &Cache::default())?;
    let dc = (mean + coeff[h + 1].re) * scale;
    let positive = &coeff[h + 2..];
    let fundamental = positive[0].norm();
    if fundamental < 1e-12 {
        return Err("THD undefined: fundamental absent or below numerical resolution".into());
    }
    let higher = positive[1..].iter().fold(0_f64, |s, v| s.hypot(v.norm()));
    let thd_percent = 100. * higher / fundamental;
    let mut residual = 0.;
    for (i, &v) in x.iter().enumerate() {
        let step = rotation(i).conj();
        let mut z = step;
        let mut error = (v - mean) - coeff[h + 1].re;
        for c in positive {
            error -= 2. * (c * z).re;
            z *= step;
        }
        residual += error * error;
    }
    let residual_rms = (residual / n).sqrt() * scale;
    if !dc.is_finite() || !thd_percent.is_finite() || !residual_rms.is_finite() {
        return Err("harmonic fit overflow".into());
    }
    let orders = positive
        .iter()
        .enumerate()
        .map(|(i, c)| tone(c * 2., scale, hz * (i + 1) as f64))
        .collect::<Result<Vec<_>, _>>()?;
    if residual_rms > orders[0].peak * 0.01 {
        warnings.push("Fit residual exceeds 1% of fundamental peak. Check the fundamental, settling and unmodeled tones.".into());
    }
    Ok(Harmonics {
        fundamental_hz: hz,
        cycles,
        coherent,
        dc,
        orders,
        thd_percent,
        residual_rms,
    })
}
