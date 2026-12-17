//! A closed subset of SPICE. No file access, expressions or command interpreter.
use crate::circuit::*;
use num_complex::Complex64;
use std::collections::HashMap;

type Parsed<T> = Result<T, String>;

pub(crate) fn parse(text: &str) -> Parsed<Circuit> {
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
        nodes: vec!["0".into()],
        elements: Vec::new(),
        analyses: Vec::new(),
        models: HashMap::new(),
    };
    let mut nodes = HashMap::from([("0".to_string(), 0)]);
    let mut names = HashMap::new();
    let mut directives = Vec::new();
    let mut ended = false;
    let mut line = 1;
    for raw in lines {
        line += 1;
        let raw = raw.trim();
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
            ".op" | ".tran" | ".ac" | ".dc" => directives.push((line, words)),
            ".model" => {
                let (model, diode) = diode_model(&words[1..]).map_err(at)?;
                if c.models.insert(model.clone(), diode).is_some() {
                    return Err(at(format!("duplicate model {model}")));
                }
            }
            _ if key.starts_with('.') => return Err(at(format!("unsupported directive {name}"))),
            _ => {
                let [_, p, n, args @ ..] = words.as_slice() else {
                    return Err(at(format!("missing terminals for {name}")));
                };
                if ![name, p, n].into_iter().all(identifier) {
                    return Err(at("invalid element or node name".into()));
                }
                let kind = element(key.as_bytes()[0], args).map_err(at)?;
                if names.insert(key, c.elements.len()).is_some() {
                    return Err(at(format!("duplicate element {name}")));
                }
                let mut node = |s: &str| {
                    *nodes.entry(s.to_ascii_lowercase()).or_insert_with(|| {
                        c.nodes.push(s.to_owned());
                        c.nodes.len() - 1
                    })
                };
                c.elements.push(Element {
                    name: name.to_owned(),
                    p: node(p),
                    n: node(n),
                    kind,
                    line,
                });
            }
        }
    }
    if !ended {
        return Err(format!("line {line}: missing .end"));
    }
    if c.elements.is_empty() || directives.is_empty() {
        return Err(format!(
            "line {line}: at least one element and one analysis are required"
        ));
    }
    // Both models and swept sources may be defined after their first use.
    for e in &c.elements {
        if let Kind::D(model) = &e.kind
            && !c.models.contains_key(model)
        {
            return Err(format!("line {}: unknown diode model {model}", e.line));
        }
    }
    for (line, words) in directives {
        let a = analysis(&words, &names, &c.elements).map_err(|e| format!("line {line}: {e}"))?;
        c.analyses.push(a);
    }
    Ok(c)
}

fn identifier(s: &str) -> bool {
    !s.is_empty()
        && s.bytes()
            .all(|b| b.is_ascii_alphanumeric() || b"_.:/+-[]#".contains(&b))
}

fn tokens(mut s: &str) -> Vec<&str> {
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

fn number(token: &str) -> Parsed<f64> {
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

fn element(prefix: u8, args: &[&str]) -> Parsed<Kind> {
    match (prefix, args) {
        (b'r', [value]) => Ok(Kind::R(positive(value)?)),
        (b'c', [value]) => Ok(Kind::C(positive(value)?)),
        (b'l', [value]) => Ok(Kind::L(positive(value)?)),
        (b'd', [name]) if identifier(name) => Ok(Kind::D(name.to_ascii_lowercase())),
        (b'v', _) => source(args).map(Kind::V),
        (b'i', _) => source(args).map(Kind::I),
        _ => Err("unsupported element or invalid parameters".into()),
    }
}

fn diode_model(args: &[&str]) -> Parsed<(String, Diode)> {
    let [name, kind, tail @ ..] = args else {
        return Err("expected .model name D(...)".into());
    };
    if !identifier(name) || !kind.eq_ignore_ascii_case("d") {
        return Err("only named D models are supported".into());
    }
    let mut args = match tail {
        [] => &[][..],
        ["(", body @ .., ")"] => body,
        _ => return Err("expected parenthesized diode parameters".into()),
    };
    let (mut is, mut n) = (None, None);
    while !args.is_empty() {
        let [key, "=", value, rest @ ..] = args else {
            return Err("expected diode parameter=value".into());
        };
        match key.to_ascii_lowercase().as_str() {
            "is" if is.is_none() => is = Some(positive(value)?),
            "n" if n.is_none() => n = Some(positive(value)?),
            _ => return Err(format!("unknown or duplicate diode parameter {key}")),
        }
        args = match rest {
            [","] => return Err("trailing comma in diode parameters".into()),
            [",", more @ ..] => more,
            _ => rest,
        };
    }
    Ok((
        name.to_ascii_lowercase(),
        Diode {
            is: is.unwrap_or(1e-14),
            n: n.unwrap_or(1.0),
        },
    ))
}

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

fn source(mut args: &[&str]) -> Parsed<Source> {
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
                        if !deg.eq_ignore_ascii_case("dc") && !deg.eq_ignore_ascii_case("pwl") =>
                    {
                        (number(deg)?.to_radians(), more)
                    }
                    _ => (0.0, tail),
                };
                ac = Some(Complex64::from_polar(number(mag)?, phase));
                tail
            }
            "pwl" if src.pwl.is_empty() => {
                let ["(", values @ ..] = rest else {
                    return Err("expected PWL(...)".into());
                };
                let end = values
                    .iter()
                    .position(|&w| w == ")")
                    .ok_or("missing ')' in PWL")?;
                src.pwl = pwl(&values[..end])?;
                &values[end + 1..]
            }
            _ if dc.is_none() && ac.is_none() && src.pwl.is_empty() => {
                dc = Some(number(key)?);
                rest
            }
            _ => return Err(format!("unsupported or duplicate source field '{key}'")),
        };
    }
    src.dc = dc.unwrap_or_else(|| src.pwl.first().map_or(0.0, |v| v.1));
    src.ac = ac.unwrap_or_default();
    Ok(src)
}

fn analysis(
    words: &[&str],
    names: &HashMap<String, usize>,
    elements: &[Element],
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
        (".ac", [mode, count, start, stop]) => {
            let scale = match mode.to_ascii_lowercase().as_str() {
                "lin" => Scale::Lin,
                "dec" => Scale::Dec,
                _ => return Err("expected AC lin or dec".into()),
            };
            let count = count.parse().map_err(|_| "expected integer AC count")?;
            Ok(Analysis::Ac {
                scale,
                count,
                start: positive(start)?,
                stop: positive(stop)?,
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
        assert_eq!(c.models["mod"].is, 2e-12);
        assert_eq!(c.models["mod"].n, 1.5);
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
            ".model x D(RS=100)",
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
