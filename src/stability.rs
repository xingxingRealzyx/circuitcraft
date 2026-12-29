//! Return ratio and classical Bode margins on a caller-supplied broken loop.
//! No automatic loop breaking, extrapolation or closed-loop pass/fail claim.
use crate::{Analysis, AnalysisResult, Backend, Kind, MatrixInfo, StepControl, Traces};
use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};

pub const MAX_REQUEST_BYTES: usize = 2 * crate::MAX_INPUT_BYTES;
const EPS: f64 = 1e-9;

#[derive(Clone, Copy, Debug, Deserialize, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum Polarity {
    AsMeasured,
    Negated,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Request {
    netlist: String,
    injection: String,
    returned: String,
    polarity: Polarity,
}

#[derive(Clone, Copy, Debug, Serialize)]
pub struct Point {
    pub frequency_hz: f64,
    pub gain_db: f64,
    pub phase_deg: f64,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum Direction {
    Rising,
    Falling,
    Touch,
    Endpoint,
    Plateau,
}

#[derive(Debug, Serialize)]
pub struct Crossing {
    #[serde(flatten)]
    pub point: Point,
    /// Only present for an interval lying on the level. Such a segment does
    /// not identify one crossover frequency or one margin.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub end_hz: Option<f64>,
    pub direction: Direction,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub phase_margin_deg: Option<f64>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub gain_margin_db: Option<f64>,
}

#[derive(Debug, Serialize)]
pub struct Report {
    pub format: &'static str,
    pub version: &'static str,
    pub input_sha256: String,
    pub netlist_sha256: String,
    pub matrix: MatrixInfo,
    pub temperature_c: f64,
    pub injection: String,
    pub returned: String,
    pub polarity: Polarity,
    pub points: Vec<Point>,
    pub unity_gain_crossings: Vec<Crossing>,
    pub phase_crossings: Vec<Crossing>,
    pub minimum_phase_margin_deg: Option<f64>,
    pub minimum_gain_margin_db: Option<f64>,
    pub status: &'static str,
    pub warnings: Vec<&'static str>,
}

pub fn solve(request: &str) -> Result<Report, String> {
    solve_with_backend(request, Backend::Auto)
}

pub fn solve_with_backend(request: &str, backend: Backend) -> Result<Report, String> {
    if request.len() > MAX_REQUEST_BYTES {
        return Err("stability request exceeds 4 MiB".into());
    }
    let spec: Request =
        serde_json::from_str(request).map_err(|e| format!("stability request: {e}"))?;
    let circuit = crate::parse_deck(&spec.netlist)?;
    if !matches!(circuit.analyses.as_slice(), [Analysis::Ac { .. }]) {
        return Err("stability needs exactly one .ac analysis".into());
    }
    let active = circuit
        .elements
        .iter()
        .filter(
            |element| matches!(&element.kind, Kind::V(v) | Kind::I(v) if v.ac.re != 0. || v.ac.im != 0.),
        )
        .count();
    if active != 1 {
        return Err(
            "stability requires exactly one independent source with nonzero AC drive".into(),
        );
    }
    if spec.returned.eq_ignore_ascii_case(&spec.injection) {
        return Err("injection and returned probes must be distinct".into());
    }
    for name in [&spec.injection, &spec.returned] {
        if !circuit
            .nodes
            .iter()
            .skip(1)
            .any(|node| !node.starts_with('@') && node.eq_ignore_ascii_case(name))
        {
            return Err(format!("unknown or ground stability voltage probe {name}"));
        }
    }
    let (mut result, matrix) = crate::analyze(&circuit, &mut StepControl::new(), backend)?;
    let Some(AnalysisResult::Ac { frequency_hz, data }) = result.pop() else {
        unreachable!()
    };
    let (injection, inject) = probe(&data, &spec.injection)?;
    let (returned, feedback) = probe(&data, &spec.returned)?;
    let mut warnings = Vec::new();
    let points = bode(
        &frequency_hz,
        inject,
        feedback,
        spec.polarity,
        &mut warnings,
    )?;
    let unity_gain_crossings = crossings(&points, Axis::Gain);
    let phase_crossings = crossings(&points, Axis::Phase);
    let minimum_phase_margin_deg = unity_gain_crossings
        .iter()
        .filter_map(|c| c.phase_margin_deg)
        .reduce(f64::min);
    let minimum_gain_margin_db = phase_crossings
        .iter()
        .filter_map(|c| c.gain_margin_db)
        .reduce(f64::min);
    if minimum_phase_margin_deg.is_none() {
        warnings.push("No bracketed 0 dB crossing. Phase margin is undetermined in this sweep.");
    }
    if minimum_gain_margin_db.is_none() {
        warnings.push(
            "No bracketed odd 180 degree crossing. Gain margin is undetermined in this sweep.",
        );
    }
    if unity_gain_crossings.len() > 1 || phase_crossings.len() > 1 {
        warnings.push("Multiple crossings. Review every crossing and the full return ratio.");
    }
    if unity_gain_crossings
        .iter()
        .chain(&phase_crossings)
        .any(|c| !matches!(c.direction, Direction::Rising | Direction::Falling))
    {
        warnings.push("A threshold was touched or reached at a boundary or plateau. Extend or refine the sweep.");
    }
    if minimum_phase_margin_deg.is_some_and(|m| m <= EPS)
        || minimum_gain_margin_db.is_some_and(|m| m <= EPS)
    {
        warnings.push(
            "A sampled crossing has a nonpositive margin. Review the loop and feedback polarity.",
        );
    }
    let status = if minimum_phase_margin_deg.is_none() || minimum_gain_margin_db.is_none() {
        "incomplete"
    } else if warnings.is_empty() {
        "margins_available"
    } else {
        "review"
    };
    Ok(Report {
        format: "circuitcraft.stability/1",
        version: env!("CARGO_PKG_VERSION"),
        input_sha256: format!("{:x}", Sha256::digest(request)),
        netlist_sha256: format!("{:x}", Sha256::digest(spec.netlist)),
        matrix,
        temperature_c: circuit.temperature_c,
        injection: injection.to_owned(),
        returned: returned.to_owned(),
        polarity: spec.polarity,
        points,
        unity_gain_crossings,
        phase_crossings,
        minimum_phase_margin_deg,
        minimum_gain_margin_db,
        status,
        warnings,
    })
}

fn probe<'a>(data: &'a Traces<[f64; 2]>, name: &str) -> Result<(&'a str, &'a [[f64; 2]]), String> {
    data.voltages_v
        .iter()
        .find(|(node, _)| node.eq_ignore_ascii_case(name))
        .map(|(node, v)| (node.as_str(), v.as_slice()))
        .ok_or_else(|| format!("unknown or ground stability voltage probe {name}"))
}

// Principal angular displacement in (-180, 180]. The same wrap maps the
// distance from the nearest odd multiple of 180 to a signed phase margin.
fn wrap(delta: f64) -> f64 {
    let r = delta.rem_euclid(360.);
    if r > 180. { r - 360. } else { r }
}

fn bode(
    axis: &[f64],
    injection: &[[f64; 2]],
    returned: &[[f64; 2]],
    polarity: Polarity,
    warnings: &mut Vec<&'static str>,
) -> Result<Vec<Point>, String> {
    if axis.len() < 3 {
        return Err("stability requires at least three AC frequency samples".into());
    }
    let sign = if matches!(polarity, Polarity::Negated) {
        -1.
    } else {
        1.
    };
    let mut points: Vec<Point> = Vec::with_capacity(axis.len());
    let mut coarse = false;
    let mut abrupt = false;
    for (i, &frequency_hz) in axis.iter().enumerate() {
        if !frequency_hz.is_finite() || frequency_hz <= 0. || i > 0 && frequency_hz <= axis[i - 1] {
            return Err("stability needs positive, strictly increasing finite frequencies".into());
        }
        let [a, b] = injection[i];
        let [x, y] = returned[i];
        let input = a.hypot(b);
        let output = x.hypot(y);
        for (m, probe) in [(input, "injection"), (output, "returned")] {
            if !m.is_finite() || m == 0. {
                return Err(format!(
                    "zero or non-finite {probe} voltage at {frequency_hz} Hz; return ratio or phase is undefined"
                ));
            }
        }
        // Subtract log magnitudes and angles so the complex quotient cannot
        // overflow simply because both absolute probe scales are very large.
        let gain_db = 20. * (output.log10() - input.log10());
        let angle = ((sign * y).atan2(sign * x) - b.atan2(a)).to_degrees();
        let phase_deg = if let Some(last) = points.last() {
            let step = wrap(angle - last.phase_deg);
            abrupt |= step.abs() >= 90.;
            coarse |= frequency_hz.log10() - last.frequency_hz.log10() > 0.1 + EPS;
            last.phase_deg + step
        } else {
            wrap(angle)
        };
        points.push(Point {
            frequency_hz,
            gain_db,
            phase_deg,
        });
    }
    if points[0].phase_deg.abs() >= 90. - EPS {
        warnings.push(
            "Low-frequency phase is far from 0 degrees. Check polarity and lower the sweep start.",
        );
    }
    if points[0].gain_db <= EPS || points.last().unwrap().gain_db >= -EPS {
        warnings
            .push("Sweep does not start above and end below 0 dB. Check the range and loop setup.");
    }
    if coarse {
        warnings.push("Some intervals span over 0.1 decade. Increase the AC sweep density.");
    }
    if abrupt {
        warnings.push("Adjacent phase changes reach 90 degrees. Phase unwrapping and crossing counts may be ambiguous.");
    }
    Ok(points)
}

#[derive(Clone, Copy)]
enum Axis {
    Gain,
    Phase,
}
impl Axis {
    fn value(self, point: Point) -> f64 {
        match self {
            Self::Gain => point.gain_db,
            Self::Phase => point.phase_deg,
        }
    }
    fn level(self, x: f64) -> f64 {
        match self {
            Self::Gain => 0.,
            Self::Phase => 180. + 360. * ((x - 180.) / 360.).round(),
        }
    }

    fn crossing(self, p: Point, direction: Direction, end_hz: Option<f64>) -> Crossing {
        let bracketed = matches!(direction, Direction::Rising | Direction::Falling);
        Crossing {
            point: p,
            direction,
            end_hz,
            phase_margin_deg: (bracketed && matches!(self, Self::Gain))
                .then(|| wrap(p.phase_deg + 180.)),
            gain_margin_db: (bracketed && matches!(self, Self::Phase)).then_some(-p.gain_db),
        }
    }
}

fn direction(a: f64, b: f64) -> Direction {
    if a < 0. && b > 0. {
        Direction::Rising
    } else if a > 0. && b < 0. {
        Direction::Falling
    } else {
        Direction::Touch
    }
}

// Each unwrapped interval is at most 180 degrees, so there is at most one
// odd-180 target in it. Handle exact samples separately to avoid double counts.
fn crossings(points: &[Point], axis: Axis) -> Vec<Crossing> {
    let mut found = Vec::new();
    let mut i = 0;
    while i < points.len() {
        let a = points[i];
        let x = axis.value(a);
        let level = axis.level(x);
        if (x - level).abs() <= EPS {
            let first = i;
            while i + 1 < points.len() && (axis.value(points[i + 1]) - level).abs() <= EPS {
                i += 1;
            }
            let kind = if i > first {
                Direction::Plateau
            } else if i == 0 || i + 1 == points.len() {
                Direction::Endpoint
            } else {
                direction(
                    axis.value(points[i - 1]) - level,
                    axis.value(points[i + 1]) - level,
                )
            };
            found.push(axis.crossing(a, kind, (i > first).then_some(points[i].frequency_hz)));
        } else if let Some(&b) = points.get(i + 1) {
            let y = axis.value(b);
            let target = axis.level((x + y) * 0.5);
            let kind = direction(x - target, y - target);
            if kind != Direction::Touch && (y - target).abs() > EPS {
                let t = (target - x) / (y - x);
                let frequency_hz = 10f64
                    .powf(a.frequency_hz.log10() * (1. - t) + b.frequency_hz.log10() * t)
                    .clamp(a.frequency_hz, b.frequency_hz);
                let point = Point {
                    frequency_hz,
                    gain_db: a.gain_db + (b.gain_db - a.gain_db) * t,
                    phase_deg: a.phase_deg + (b.phase_deg - a.phase_deg) * t,
                };
                found.push(axis.crossing(point, kind, None));
            }
        }
        i += 1;
    }
    found
}
