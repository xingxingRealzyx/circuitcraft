//! Flat SPICE decks after static expansion. No file access or command interpreter.
use crate::circuit::*;
use num_complex::Complex64;
use std::collections::HashMap;

type Parsed<T> = Result<T, String>;

pub(crate) fn parse(text: &str) -> Parsed<Circuit> {
    parse_at(text, None)
}

pub(crate) fn parse_at(text: &str, override_c: Option<f64>) -> Parsed<Circuit> {
    let mut lines = text.lines();
    let title = lines
        .next()
        .unwrap_or("")
        .trim_start_matches('\u{feff}')
        .trim();
    if title.is_empty() || title.starts_with('.') {
        return Err("line 1: expected a SPICE title".into());
    }
    let mut c = Circuit {
        title: title.to_owned(),
        temperature_c: crate::solver::TEMP_C,
        nodes: vec!["0".into()],
        elements: Vec::new(),
        analyses: Vec::new(),
    };
    let mut temperature = None;
    let mut models = HashMap::new();
    let mut pending = vec![];
    let mut nodes = HashMap::from([("0".to_string(), 0)]);
    let mut names = HashMap::new();
    let mut directives = Vec::new();
    let mut initial = Vec::new();
    let mut ended = false;
    let mut line = 1;
    for raw in lines {
        line += 1;
        let raw = statement(raw);
        if raw.is_empty() || raw.starts_with('*') {
            continue;
        }
        let at = |e: String| format!("line {line}: {e}");
        if ended {
            return Err(at("unexpected data after .end".into()));
        }
        let words = tokens(raw);
        let name = words[0];
        let key = name.to_ascii_lowercase();
        match key.as_str() {
            ".end" if words.len() == 1 => ended = true,
            ".op" | ".tran" | ".ac" | ".dc" | ".noise" => directives.push((line, words)),
            ".ic" => {
                let [_, v, "(", name, ")", tail @ ..] = words.as_slice() else {
                    return Err(at("expected .ic V(node)=value".into()));
                };
                let [value] = tail.strip_prefix(&["="]).unwrap_or(tail) else {
                    return Err(at("expected one .ic value".into()));
                };
                if !v.eq_ignore_ascii_case("v") || *name == "0" {
                    return Err(at("expected .ic V(non-ground node)".into()));
                }
                initial.push((line, name.to_ascii_lowercase(), number(value).map_err(at)?));
            }
            ".temp" => {
                if temperature.is_some() || words.len() != 2 {
                    return Err(at("expected a single .temp in degrees Celsius".into()));
                }
                let t = number(words[1]).map_err(at)?;
                if !(-100.0..=300.0).contains(&t) {
                    return Err(at("temperature must be within -100..300 C".into()));
                }
                temperature = Some(t);
            }
            ".model" => {
                let (model, data) = parse_model(&words[1..]).map_err(at)?;
                if models.insert(model.clone(), data).is_some() {
                    return Err(at(format!("duplicate model {model}")));
                }
            }
            _ if key.starts_with('.') => return Err(at(format!("unsupported directive {name}"))),
            _ => {
                if !identifier(name) {
                    return Err(at("invalid element name".into()));
                }
                if names.insert(key, pending.len()).is_some() {
                    return Err(at(format!("duplicate element {name}")));
                }
                pending.push((line, words, raw));
            }
        }
    }
    if !ended {
        return Err(format!("line {line}: missing .end"));
    }
    if pending.is_empty() || directives.is_empty() {
        return Err(format!(
            "line {line}: at least one element and one analysis are required"
        ));
    }
    c.temperature_c = override_c.or(temperature).unwrap_or(crate::solver::TEMP_C);
    // Both models and swept sources may be defined after their first use.
    for (line, words, raw) in pending {
        let mut node = |s: &str| {
            if !identifier(s) {
                return Err(format!("invalid node name {s}"));
            }
            Ok(*nodes.entry(s.to_ascii_lowercase()).or_insert_with(|| {
                c.nodes.push(s.to_owned());
                c.nodes.len() - 1
            }))
        };
        let at = |e: String| format!("line {line}: {e}");
        let (p, n, kind) = if words[0].starts_with(['E', 'e', 'G', 'g'])
            && words
                .get(3)
                .is_some_and(|w| w.eq_ignore_ascii_case("value") || w.eq_ignore_ascii_case("table"))
            && raw.contains('{')
        {
            let index = raw.find('{').unwrap();
            let intro = tokens(raw[..index].trim());
            if intro.len() != 4 && !(intro.len() == 5 && intro[4] == "=") {
                return Err(at("expected VALUE {expression}".into()));
            }
            let p = node(words[1]).map_err(at)?;
            let n = node(words[2]).map_err(at)?;
            let expr = crate::behavior::parse(
                &raw[index..],
                words[3].eq_ignore_ascii_case("table"),
                node,
                |source| {
                    names
                        .get(&source.to_ascii_lowercase())
                        .copied()
                        .ok_or_else(|| format!("unknown sensing voltage source {source}"))
                },
            )
            .map_err(at)?;
            (
                p,
                n,
                Kind::Behavior {
                    voltage: words[0].starts_with(['E', 'e']),
                    expr,
                },
            )
        } else {
            element_at(&words, &models, node, c.temperature_c).map_err(at)?
        };
        c.elements.push(Element {
            name: words[0].to_owned(),
            p,
            n,
            kind,
            line,
        });
    }
    // Auxiliary RS branches come last so the original directive/source indices hold.
    // @ is reserved and cannot collide with an input or a subcircuit path.
    let mut extra = Vec::new();
    for e in &mut c.elements {
        if let Kind::CurrentControlled { control, index, .. } = &mut e.kind {
            *index = *names.get(&control.to_ascii_lowercase()).ok_or_else(|| {
                format!("line {}: unknown sensing voltage source {control}", e.line)
            })?;
        }
        if let Kind::D(d) = &mut e.kind
            && d.rs > 0.
        {
            let id = c.nodes.len();
            c.nodes.push(format!("@junction:{}", e.name));
            extra.push(Element {
                name: format!("@Rs:{}", e.name),
                p: e.p,
                n: id,
                kind: Kind::R(d.rs),
                line: e.line,
            });
            e.p = id;
        }
    }
    if !initial.is_empty()
        && directives
            .iter()
            .any(|(_, w)| !w[0].eq_ignore_ascii_case(".tran"))
    {
        return Err(".ic is for transient analysis only".into());
    }
    let mut constrained = std::collections::HashSet::new();
    for (line, name, value) in initial {
        let p = *nodes
            .get(&name)
            .ok_or_else(|| format!("line {line}: unknown .ic node {name}"))?;
        if !constrained.insert(p) {
            return Err(format!("line {line}: duplicate .ic on {name}"));
        }
        extra.push(Element {
            name: format!("@ic:{name}"),
            p,
            n: 0,
            kind: Kind::Initial(value),
            line,
        });
    }
    c.elements.extend(extra);
    for (line, words) in directives {
        let a = analysis(&words, &names, &c.elements, &nodes)
            .map_err(|e| format!("line {line}: {e}"))?;
        c.analyses.push(a);
    }
    Ok(c)
}

pub(crate) fn statement(raw: &str) -> &str {
    raw.split_once(';').map_or(raw, |(s, _)| s).trim()
}

pub(crate) fn identifier(s: &str) -> bool {
    !s.is_empty()
        && s.bytes()
            .all(|b| b.is_ascii_alphanumeric() || b"_.:/+-[]#".contains(&b))
}

pub(crate) fn tokens(mut s: &str) -> Vec<&str> {
    let mut words = Vec::new();
    while !s.is_empty() {
        let end = s
            .find(|ch: char| ch.is_whitespace() || "(),=".contains(ch))
            .unwrap_or(s.len());
        let (word, rest) = s.split_at(end.max(1));
        words.push(word);
        s = rest.trim_start();
    }
    words
}

pub(crate) fn number(token: &str) -> Parsed<f64> {
    let end = token
        .find(|c: char| !c.is_ascii_digit() && !"+-.eE".contains(c))
        .unwrap_or(token.len());
    let (numeric, suffix) = token.split_at(end);
    let scale = match suffix.to_ascii_lowercase().as_str() {
        "" => 1.0,
        "t" => 1e12,
        "g" => 1e9,
        "meg" => 1e6,
        "k" => 1e3,
        "m" => 1e-3,
        "u" => 1e-6,
        "n" => 1e-9,
        "p" => 1e-12,
        "f" => 1e-15,
        _ => return Err(format!("unsupported number or suffix '{token}'")),
    };
    let value = numeric
        .parse::<f64>()
        .map_err(|_| format!("invalid number '{token}'"))?
        * scale;
    // An underflowed source or breakpoint must not silently become zero.
    let mantissa = numeric.split(['e', 'E']).next().unwrap();
    let underflow = value == 0.0 && mantissa.bytes().any(|b| matches!(b, b'1'..=b'9'));
    if !value.is_finite() || underflow {
        return Err(format!("number out of range '{token}'"));
    }
    Ok(value)
}

fn positive(token: &str) -> Parsed<f64> {
    let value = number(token)?;
    if value <= 0.0 {
        return Err(format!("expected a positive value, got '{token}'"));
    }
    Ok(value)
}

pub(crate) mod models;
use models::{element_at, parse_model};
fn pwl(args: &[&str]) -> Parsed<Vec<(f64, f64)>> {
    let mut data = Vec::new();
    let mut time = None;
    for (i, token) in args.iter().enumerate() {
        if *token == "," {
            if i == 0 || i + 1 == args.len() || args[i - 1] == "," {
                return Err("empty PWL field".into());
            }
            continue;
        }
        let v = number(token)?;
        if let Some(t) = time.take() {
            data.push((t, v));
        } else {
            if v < 0.0 || data.last().is_some_and(|&(t, _)| v <= t) {
                return Err("PWL times must be nonnegative and strictly increasing".into());
            }
            time = Some(v);
        }
    }
    if time.is_some() || data.len() < 2 {
        return Err("expected at least two PWL time/value pairs".into());
    }
    Ok(data)
}

fn waveform(src: &mut Source, key: &str, args: &[&str]) -> Parsed<()> {
    let mut v = Vec::new();
    for (i, &word) in args.iter().enumerate() {
        if word == "," {
            if i == 0 || i + 1 == args.len() || args[i - 1] == "," {
                return Err(format!("empty {key} field"));
            }
        } else {
            v.push(number(word)?);
        }
    }
    if key.eq_ignore_ascii_case("pulse") {
        let [low, high, delay, rise, fall, width, period] = v[..] else {
            return Err("PULSE needs low high delay rise fall width period".into());
        };
        if delay < 0.
            || rise <= 0.
            || fall <= 0.
            || width <= 0.
            || period <= 0.
            || rise + width + fall > period * (1. + 8. * f64::EPSILON)
            || !(rise + width + fall).is_finite()
        {
            return Err("invalid PULSE durations or period".into());
        }
        src.pulse = Some(Pulse {
            low,
            high,
            delay,
            rise,
            fall,
            width,
            period,
        });
    } else {
        if !(3..=6).contains(&v.len()) {
            return Err("SIN needs offset amplitude frequency [delay [damping [phase]]]".into());
        }
        v.resize(6, 0.);
        let s = Sine {
            offset: v[0],
            amplitude: v[1],
            hz: v[2],
            delay: v[3],
            damping: v[4],
            phase: (v[5] % 360.).to_radians(),
        };
        if s.hz <= 0.
            || s.delay < 0.
            || s.damping < 0.
            || !(s.offset.abs() + s.amplitude.abs()).is_finite()
        {
            return Err("invalid SIN frequency, delay, damping or range".into());
        }
        src.sine = Some(s);
    }
    Ok(())
}

fn source(mut args: &[&str], unit: char) -> Parsed<Source> {
    let mut src = Source::default();
    let (mut dc, mut ac) = (None, None);
    if args.is_empty() {
        return Err("missing source value".into());
    }
    while let [key, rest @ ..] = args {
        args = match key.to_ascii_lowercase().as_str() {
            "dc" if dc.is_none() => {
                let [value, tail @ ..] = rest else {
                    return Err("missing DC value".into());
                };
                dc = Some(number(value)?);
                tail
            }
            "ac" if ac.is_none() => {
                let [mag, tail @ ..] = rest else {
                    return Err("missing AC magnitude".into());
                };
                let (phase, tail) = match tail {
                    [deg, more @ ..]
                        if !matches!(
                            deg.to_ascii_lowercase().as_str(),
                            "dc" | "pwl" | "sin" | "pulse"
                        ) =>
                    {
                        (number(deg)?.to_radians(), more)
                    }
                    _ => (0.0, tail),
                };
                ac = Some(Complex64::from_polar(number(mag)?, phase));
                tail
            }
            "pulse" if !src.has_waveform() && rest.first() != Some(&"(") && rest.len() >= 7 => {
                waveform(&mut src, key, &rest[..7])?;
                &rest[7..]
            }
            "pwl" | "pulse" | "sin" if !src.has_waveform() => {
                let ["(", values @ ..] = rest else {
                    return Err(format!("expected {key}(...)"));
                };
                let end = values
                    .iter()
                    .position(|&w| w == ")")
                    .ok_or_else(|| format!("missing closing parenthesis in {key}"))?;
                if key.eq_ignore_ascii_case("pwl") {
                    src.pwl = pwl(&values[..end])?;
                } else {
                    waveform(&mut src, key, &values[..end])?;
                }
                &values[end + 1..]
            }
            _ if dc.is_none() && ac.is_none() && !src.has_waveform() => {
                let normalized = key.to_ascii_lowercase();
                let literal = normalized
                    .strip_suffix(&format!("{unit}dc"))
                    .or_else(|| normalized.strip_suffix(unit))
                    .unwrap_or(key);
                dc = Some(number(literal)?);
                rest
            }
            _ => return Err(format!("unsupported or duplicate source field '{key}'")),
        };
    }
    src.dc = dc.unwrap_or_else(|| src.initial_value());
    src.ac = ac.unwrap_or_default();
    Ok(src)
}

fn frequency_args(args: &[&str]) -> Parsed<(Scale, usize, f64, f64)> {
    let [mode, count, start, stop] = args else {
        return Err("expected lin|dec count start stop".into());
    };
    let scale = match mode.to_ascii_lowercase().as_str() {
        "lin" => Scale::Lin,
        "dec" => Scale::Dec,
        _ => return Err("expected frequency scale lin or dec".into()),
    };
    let count = count
        .parse()
        .map_err(|_| "expected integer frequency count")?;
    Ok((scale, count, positive(start)?, positive(stop)?))
}

fn analysis(
    words: &[&str],
    names: &HashMap<String, usize>,
    elements: &[Element],
    nodes: &HashMap<String, usize>,
) -> Parsed<Analysis> {
    match (words[0].to_ascii_lowercase().as_str(), &words[1..]) {
        (".op", []) => Ok(Analysis::Op),
        (".tran", [step, stop]) => Ok(Analysis::Tran {
            step: positive(step)?,
            stop: positive(stop)?,
        }),
        (".dc", [name, start, stop, step]) => {
            let Some(&index) = names.get(&name.to_ascii_lowercase()) else {
                return Err(format!("unknown DC source {name}"));
            };
            let e = &elements[index];
            if !matches!(e.kind, Kind::V(_) | Kind::I(_)) {
                return Err(format!("{name} is not an independent source"));
            }
            Ok(Analysis::Dc {
                source: e.name.clone(),
                start: number(start)?,
                stop: number(stop)?,
                step: number(step)?,
            })
        }
        (".ac", args) => {
            let (scale, count, start, stop) = frequency_args(args)?;
            Ok(Analysis::Ac {
                scale,
                count,
                start,
                stop,
            })
        }
        (".noise", [v, "(", args @ ..]) if v.eq_ignore_ascii_case("v") => {
            let (out, reference, name, freq) = match args {
                [out, ")", name, freq @ ..] => (*out, "0", *name, freq),
                [out, ",", reference, ")", name, freq @ ..] => (*out, *reference, *name, freq),
                _ => {
                    return Err(
                        "expected .noise V(out[,ref]) source lin|dec count start stop".into(),
                    );
                }
            };
            let node = |s: &str| {
                nodes
                    .get(&s.to_ascii_lowercase())
                    .copied()
                    .ok_or_else(|| format!("unknown noise output node {s}"))
            };
            let source = *names
                .get(&name.to_ascii_lowercase())
                .ok_or_else(|| format!("unknown noise input source {name}"))?;
            if !matches!(elements[source].kind, Kind::V(_) | Kind::I(_)) {
                return Err(format!("{name} is not an independent noise input source"));
            }
            let probe = NoiseProbe {
                output: node(out)?,
                reference: node(reference)?,
                source,
            };
            if probe.output == probe.reference {
                return Err("noise output requires two distinct nodes".into());
            }
            let (scale, count, start, stop) = frequency_args(freq)?;
            Ok(Analysis::Noise {
                probe,
                scale,
                count,
                start,
                stop,
            })
        }
        _ => Err(format!("invalid arguments for {}", words[0])),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn units_are_case_insensitive_including_milli() {
        assert_eq!(number("1M").unwrap(), 0.001);
        assert_eq!(number("2.5meg").unwrap(), 2.5e6);
        assert_eq!(number("-3.5E+2k").unwrap(), -350000.0);
        for bad in ["nan", "inf", "1e309", "1e-400", "42kfoo", "10uF", "--9"] {
            assert!(number(bad).is_err(), "{bad}");
        }
    }

    #[test]
    fn forward_references_retain_original_names() {
        let c = parse("Title\n* Notes\n.DC v1 0 2 0.5\nV1 Out 0 1\nd1 OUT 0 mod\n.model Mod d(Is = 2p, N=1.5)\n.end\n").unwrap();
        assert_eq!(c.nodes, ["0", "Out"]);
        assert_eq!(c.elements[1].p, 1);
        assert_eq!(c.elements[1].line, 5);
        let Kind::D(d) = c.elements[1].kind else {
            panic!()
        };
        assert_eq!(d.is, 2e-12);
        assert_eq!(d.n, 1.5);
        assert!(matches!(&c.analyses[0], Analysis::Dc {source, ..} if source == "V1"));
    }

    #[test]
    fn dc_ac_and_pwl_are_distinct() {
        let c = parse(
            "Title\nVs x 0 DC 3 AC 2 90 PWL(0 0, 1m 1)\nI1 x 0 pwl (0,-2, 1e-3,3) ac 1\n.op\n.end",
        )
        .unwrap();
        let Kind::V(v) = &c.elements[0].kind else {
            panic!()
        };
        assert_eq!(v.dc, 3.0);
        assert_eq!(v.pwl[1], (0.001, 1.0));
        assert!(v.ac.re.abs() < 1e-14 && v.ac.im == 2.0);
        let Kind::I(i) = &c.elements[1].kind else {
            panic!()
        };
        assert_eq!(i.dc, -2.0);
        assert_eq!(i.ac, Complex64::new(1.0, 0.0));
    }

    #[test]
    fn invalid_or_unsupported_input_reports_the_line() {
        for bad in [
            ".include other.cir",
            ".control",
            ".model x D(IS=0)",
            ".model x D(RS=-100)",
            ".model x D(N=2 n=1)",
            "D1 x 0 not_defined",
            "C1 x 0 -2u",
            "L1 x 0 0",
            "v1 x 0 4",
            "V2 x 0 AC 1 AC 2",
            "V2 x 0 DC 3garbage",
            "V2 x 0 PWL(0 1 0 3)",
            "V2 x 0 PWL(-1 0 1 2)",
            "V2 x 0 PWL(0 1 2)",
            "V2 x 0 PWL(0 1,, 1 2)",
            ".dc unknown 0 5 1",
            ".op extraneous",
            ".tran 0 1",
        ] {
            let err = parse(&format!("Title\nV1 in 0 1\n{bad}\n.op\n.end")).unwrap_err();
            assert!(err.starts_with("line 3:"), "{bad} => {err}");
        }
    }

    #[test]
    fn require_explicit_analysis_and_terminator() {
        assert!(parse("empty\n.end").is_err());
        assert!(parse("title\nR1 x 0 1\n.end").is_err());
        assert!(parse("title\nR1 x 0 1\n.op").is_err());
        assert!(parse("title\nR1 x 0 1\n.op\n.end\nR1 x 0 2").is_err());
    }
}
