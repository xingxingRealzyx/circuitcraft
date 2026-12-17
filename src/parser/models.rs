use super::*;

#[derive(Debug, Clone, Copy)]
pub(crate) enum Model {
    D(Diode),
    M(Mos),
    Q(Bipolar),
    A(OpAmp),
}

pub(crate) fn element(
    words: &[&str],
    models: &HashMap<String, Model>,
    mut node: impl FnMut(&str) -> Parsed<usize>,
) -> Parsed<(usize, usize, Kind)> {
    let [name, p, n, args @ ..] = words else {
        return Err("missing terminals".into());
    };
    let p = node(p)?;
    let n = node(n)?;
    let get = |s: &str| {
        models
            .get(&s.to_ascii_lowercase())
            .copied()
            .ok_or_else(|| format!("unknown model {s} for {name}"))
    };
    let kind = match (name.as_bytes()[0].to_ascii_lowercase(), args) {
        (b'r', [value]) => Kind::R(positive(value)?),
        (b'c', [value]) => Kind::C(positive(value)?),
        (b'l', [value]) => Kind::L(positive(value)?),
        (b'd', [id]) => {
            let Model::D(model) = get(id)? else {
                return Err(format!("{name} requires a D model"));
            };
            Kind::D(model)
        }
        (b'v', _) => Kind::V(source(args)?),
        (b'i', _) => Kind::I(source(args)?),
        (b'e', [plus, minus, gain]) => Kind::E {
            plus: node(plus)?,
            minus: node(minus)?,
            gain: number(gain)?,
        },
        (b'q', [emitter, id]) => {
            let Model::Q(model) = get(id)? else {
                return Err(format!("{name} requires NPN or PNP"));
            };
            return Ok((p, node(emitter)?, Kind::Q { base: n, model }));
        }
        (b'm', [source, bulk, id, tail @ ..]) => {
            let Model::M(mut model) = get(id)? else {
                return Err(format!("{name} requires NMOS or PMOS"));
            };
            if !bulk.eq_ignore_ascii_case(source) {
                return Err("LEVEL=1 subset requires bulk tied to source".into());
            }
            let params = parameters(tail, &["w", "l"])?;
            let w = params.get("w").copied().unwrap_or(1.);
            let l = params.get("l").copied().unwrap_or(1.);
            model.beta *= w / l;
            if !(w > 0. && l > 0. && model.beta > 0. && model.beta.is_finite()) {
                return Err("expected positive finite W, L and KP*W/L".into());
            }
            return Ok((p, node(source)?, Kind::M { gate: n, model }));
        }
        (b'a', [minus, high, low, id]) => {
            let Model::A(model) = get(id)? else {
                return Err(format!("{name} requires OPAMP"));
            };
            let (high, low) = (node(high)?, node(low)?);
            if high == low {
                return Err("OPAMP requires distinct supply nodes".into());
            }
            return Ok((
                p,
                0,
                Kind::A {
                    plus: n,
                    minus: node(minus)?,
                    high,
                    low,
                    model,
                },
            ));
        }
        _ => return Err("unsupported element or invalid parameters".into()),
    };
    Ok((p, n, kind))
}

fn parameters(mut args: &[&str], allowed: &[&str]) -> Parsed<HashMap<String, f64>> {
    let mut params = HashMap::new();
    while !args.is_empty() {
        let [key, "=", value, rest @ ..] = args else {
            return Err("expected parameter=value".into());
        };
        let k = key.to_ascii_lowercase();
        if !allowed.contains(&k.as_str()) || params.insert(k, number(value)?).is_some() {
            return Err(format!("unknown or duplicate parameter {key}"));
        }
        args = match rest {
            [","] => return Err("trailing comma in parameters".into()),
            [",", tail @ ..] => tail,
            _ => rest,
        };
    }
    Ok(params)
}

pub(crate) fn parse_model(args: &[&str]) -> Parsed<(String, Model)> {
    let [name, kind, tail @ ..] = args else {
        return Err("expected .model name type(...)".into());
    };
    if !identifier(name) {
        return Err("invalid model name".into());
    }
    let body = match tail {
        [] => &[][..],
        ["(", body @ .., ")"] => body,
        _ => return Err("expected parenthesized model parameters".into()),
    };
    let kind = kind.to_ascii_lowercase();
    let allowed: &[&str] = match kind.as_str() {
        "d" => &["is", "n"],
        "npn" | "pnp" => &["is", "bf", "br", "nf", "nr"],
        "nmos" | "pmos" => &["level", "kp", "vto", "lambda"],
        "opamp" => &["aol", "rout", "gbw"],
        _ => return Err(format!("unsupported model type {kind}")),
    };
    let params = parameters(body, allowed)?;
    let get = |key: &str, default: f64| params.get(key).copied().unwrap_or(default);
    for (key, &value) in &params {
        let ok = match key.as_str() {
            "level" => value == 1.,
            "lambda" | "rout" => value >= 0.,
            "vto" => true,
            _ => value > 0.,
        };
        if !ok {
            return Err(format!("invalid {kind} parameter {key}={value}"));
        }
    }
    let model = match kind.as_str() {
        "d" => Model::D(Diode {
            is: get("is", 1e-14),
            n: get("n", 1.),
        }),
        "npn" | "pnp" => {
            let is = get("is", 1e-16);
            Model::Q(Bipolar {
                sign: if kind == "npn" { 1. } else { -1. },
                forward: Diode {
                    is,
                    n: get("nf", 1.),
                },
                reverse: Diode {
                    is,
                    n: get("nr", 1.),
                },
                bf: get("bf", 100.),
                br: get("br", 1.),
            })
        }
        "nmos" | "pmos" => {
            let sign = if kind == "nmos" { 1. } else { -1. };
            Model::M(Mos {
                sign,
                threshold: sign * get("vto", 0.),
                beta: get("kp", 2e-5),
                lambda: get("lambda", 0.),
            })
        }
        "opamp" => {
            let gain = get("aol", 100_000.);
            let tau = (gain / get("gbw", 1e6)) / std::f64::consts::TAU;
            if !tau.is_finite() || tau <= 0. {
                return Err("OPAMP time constant out of range".into());
            }
            Model::A(OpAmp {
                gain,
                rout: get("rout", 10.),
                tau,
            })
        }
        _ => unreachable!(),
    };
    Ok((name.to_ascii_lowercase(), model))
}
