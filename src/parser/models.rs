use super::*;

#[derive(Debug, Clone, Copy)]
pub(crate) enum Model {
    D(Diode),
    S(Switch),
    M {
        channel: Mos,
        // Overlap per unit width (GS, GD) and effective length (GB), F/m.
        cgso: f64,
        cgdo: f64,
        cgbo: f64,
        tox: Option<f64>,
        // Bottom-wall capacitance density in F/m², if CBD was not supplied.
        cj: f64,
        js: f64, // bulk saturation current density, A/m²
    },
    Q(Bipolar),
    A(OpAmp),
}

pub(crate) fn element(
    words: &[&str],
    models: &HashMap<String, Model>,
    node: impl FnMut(&str) -> Parsed<usize>,
) -> Parsed<(usize, usize, Kind)> {
    element_at(words, models, node, crate::solver::TEMP_C)
}

pub(super) fn element_at(
    words: &[&str],
    models: &HashMap<String, Model>,
    mut node: impl FnMut(&str) -> Parsed<usize>,
    temperature: f64,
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
    let passives = |value: &str, args: &[&str]| -> Parsed<f64> {
        let nominal = positive(value)?;
        // C and L device ICs apply only with .tran UIC. Without UIC
        // the bias solution determines capacitor voltage and coil current.
        let allowed: &[&str] = if name.starts_with(['C', 'c', 'L', 'l']) {
            &["tc1", "tc2", "ic"]
        } else {
            &["tc1", "tc2"]
        };
        let coeff = parameters(args, allowed)?;
        let dt = temperature - crate::solver::TEMP_C;
        let value = nominal
            * (1.
                + dt * (coeff.get("tc1").copied().unwrap_or(0.)
                    + dt * coeff.get("tc2").copied().unwrap_or(0.)));
        if !value.is_finite() || value <= 0. {
            return Err(format!("{name} invalid passive at {temperature} C"));
        }
        Ok(value)
    };
    let kind = match (name.as_bytes()[0].to_ascii_lowercase(), args) {
        (b'r', [value, tc @ ..]) => Kind::R(passives(value, tc)?),
        (b'c', [value, tc @ ..]) => {
            // 1F still means one femtofarad. Only strip an explicit unit
            // after a scale suffix, e.g. 1nF.
            let literal = if number(value).is_err() {
                value.strip_suffix(['f', 'F']).unwrap_or(value)
            } else {
                value
            };
            Kind::C(passives(literal, tc)?)
        }
        (b'l', [value, tc @ ..])
            if tc
                .iter()
                .any(|s| s.eq_ignore_ascii_case("iknee") || s.eq_ignore_ascii_case("lratio")) =>
        {
            let terms = parameters(tc, &["iknee", "lratio", "tc1", "tc2", "ic"])?;
            let (&knee, &floor) = (
                terms.get("iknee").ok_or("missing IKNEE")?,
                terms.get("lratio").ok_or("missing LRATIO")?,
            );
            let dt = temperature - crate::solver::TEMP_C;
            let l0 = positive(value)?
                * (1.
                    + dt * (terms.get("tc1").copied().unwrap_or(0.)
                        + dt * terms.get("tc2").copied().unwrap_or(0.)));
            if !(knee > 0.
                && floor > 0.
                && floor < 1.
                && l0 * floor > 0.
                && l0.is_finite()
                && (knee * l0).is_finite())
            {
                return Err("expected IKNEE>0, 0<LRATIO<1 and finite positive inductance".into());
            }
            Kind::Saturable(crate::circuit::Core { l0, knee, floor })
        }
        (b'l', [value, tc @ ..]) => Kind::L(passives(value, tc)?),
        (b'd', [id]) => {
            let Model::D(model) = get(id)? else {
                return Err(format!("{name} requires a D model"));
            };
            Kind::D(model.at_temperature(temperature)?)
        }
        (b'v', _) => Kind::V(source(args, 'v')?),
        (b'i', _) => Kind::I(source(args, 'a')?),
        (kind @ (b'e' | b'g'), ["VALUE", "I", "(", control, ")"])
            if control.starts_with(['v', 'V']) && identifier(control) =>
        {
            Kind::CurrentControlled {
                voltage: kind == b'e',
                control: control.to_string(),
                index: 0,
                gain: 1.,
            }
        }
        (b'g', [plus, minus, gain]) => Kind::G {
            plus: node(plus)?,
            minus: node(minus)?,
            gain: number(gain)?,
        },
        (b's', [plus, minus, id]) => {
            let Model::S(model) = get(id)? else {
                return Err(format!("{name} requires SW or VSWITCH"));
            };
            Kind::S {
                plus: node(plus)?,
                minus: node(minus)?,
                model,
            }
        }
        (kind @ (b'f' | b'h'), [control, gain])
            if control.starts_with(['v', 'V']) && identifier(control) =>
        {
            Kind::CurrentControlled {
                voltage: kind == b'h',
                control: control.to_string(),
                index: 0,
                gain: number(gain)?,
            }
        }
        (b't', [p2, n2, tail @ ..]) => {
            let spec = parameters(tail, &["z0", "td"])?;
            let z = *spec.get("z0").ok_or("T requires Z0")?;
            let delay = *spec.get("td").ok_or("T requires TD")?;
            if z <= 0. || delay <= 0. {
                return Err("Z0 and TD must be positive".into());
            }
            Kind::T {
                p2: node(p2)?,
                n2: node(n2)?,
                z,
                delay,
            }
        }
        (b'e', [plus, minus, gain]) => Kind::E {
            plus: node(plus)?,
            minus: node(minus)?,
            gain: number(gain)?,
        },
        (b'q', [emitter, id]) => {
            let Model::Q(model) = get(id)? else {
                return Err(format!("{name} requires NPN or PNP"));
            };
            let mut model = model;
            model.forward = model.forward.at_temperature(temperature)?;
            model.reverse = model.reverse.at_temperature(temperature)?;
            return Ok((p, node(emitter)?, Kind::Q { base: n, model }));
        }
        (b'm', [source, bulk, id, tail @ ..]) => {
            let Model::M {
                channel: mut model,
                cgso,
                cgdo,
                cgbo,
                tox,
                cj,
                js,
            } = get(id)?
            else {
                return Err(format!("{name} requires NMOS or PMOS"));
            };
            if !bulk.eq_ignore_ascii_case(source) {
                return Err("LEVEL=1 subset requires bulk tied to source".into());
            }
            let params = parameters(tail, &["w", "l", "ad", "as"])?;
            if (cgso > 0. || cgdo > 0. || cgbo > 0. || tox.is_some())
                && !(params.contains_key("w") && params.contains_key("l"))
            {
                return Err(format!("{name} requires explicit W and L for gate charge"));
            }
            let w = params.get("w").copied().unwrap_or(1.);
            let l = params.get("l").copied().unwrap_or(1.);
            model.beta *= w / l;
            if !(w > 0. && l > 0. && model.beta > 0. && model.beta.is_finite()) {
                return Err("expected positive finite W, L and KP*W/L".into());
            }
            // No lateral diffusion parameter in this subset, so Leff = L.
            let cgs = scaled_capacitance(name, "gate overlap", cgso, w)?
                + scaled_capacitance(name, "gate overlap", cgbo, l)?;
            let cgd = scaled_capacitance(name, "gate overlap", cgdo, w)?;
            if !cgs.is_finite() {
                return Err(format!("{name} gate overlap capacitance out of range"));
            }
            if let Some(tox) = tox {
                const EPS_OX: f64 = 3.9 * 8.854_187_812_8e-12;
                model.cox_wl = scaled_capacitance(name, "oxide", EPS_OX, w * (l / tox))?;
                if model.flicker.kf > 0. {
                    model.flicker.kf /= if model.nlev == 0 {
                        EPS_OX * (l / tox) * l
                    } else {
                        model.cox_wl
                    };
                    if !model.flicker.kf.is_finite() || model.flicker.kf == 0. {
                        return Err(format!("{name} flicker coefficient out of range"));
                    }
                }
            }
            let ad = params.get("ad").copied().unwrap_or(0.);
            let source_area = params.get("as").copied().unwrap_or(0.);
            if ad < 0. || source_area < 0. {
                return Err(format!("{name} requires nonnegative AD and AS"));
            }
            // MOS1 falls back to the lumped IS unless BOTH areas are nonzero.
            // The B-S junction itself is shorted by this subset's B=S constraint.
            if js > 0. && ad > 0. && source_area > 0. {
                model.body.is = js * ad;
                if !model.body.is.is_finite() || model.body.is == 0. {
                    return Err(format!("{name} JS*AD saturation current out of range"));
                }
            }
            if model.body.junction.transit > 0. && model.body.is == 0. {
                return Err(format!("{name} requires a conducting body junction for TT"));
            }
            model.body = model.body.at_temperature(temperature)?;
            if cj > 0. && ad > 0. {
                model.body.junction.c0 = scaled_capacitance(name, "drain junction", cj, ad)?;
            }
            return Ok((
                p,
                node(source)?,
                Kind::M {
                    gate: n,
                    model,
                    cgs,
                    cgd,
                },
            ));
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

fn scaled_capacitance(name: &str, what: &str, factor: f64, scale: f64) -> Parsed<f64> {
    let value = factor * scale;
    if value.is_finite() && (factor == 0. || value > 0.) {
        Ok(value)
    } else {
        Err(format!("{name} {what} capacitance out of range"))
    }
}

fn parameters(mut args: &[&str], allowed: &[&str]) -> Parsed<HashMap<String, f64>> {
    let mut params = HashMap::new();
    while !args.is_empty() {
        let [key, "=", value, rest @ ..] = args else {
            return Err("expected parameter=value".into());
        };
        let mut k = key.to_ascii_lowercase();
        let mut rest = rest;
        if k == "tc" && allowed.contains(&"tc1") {
            k = "tc1".into();
            if let [",", second, tail @ ..] = rest
                && !tail.starts_with(&["="])
            {
                if params.insert("tc2".into(), number(second)?).is_some() {
                    return Err("duplicate parameter TC2".into());
                }
                rest = tail;
            }
        }
        let token = if matches!(k.as_str(), "von" | "voff" | "vt" | "vh") {
            value
                .strip_suffix('v')
                .or_else(|| value.strip_suffix('V'))
                .unwrap_or(value)
        } else {
            value
        };
        if !allowed.contains(&k.as_str()) || params.insert(k, number(token)?).is_some() {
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
        _ => tail,
    };
    let kind = kind.to_ascii_lowercase();
    let allowed: &[&str] = match kind.as_str() {
        "vswitch" => &["ron", "roff", "von", "voff"],
        "sw" => &["ron", "roff", "vt", "vh"],
        "d" => &[
            "rs", "eg", "xti", "is", "n", "cjo", "vj", "m", "fc", "tt", "kf", "af", "isr", "nr",
            "ikf",
        ],
        "npn" | "pnp" => &[
            "is", "bf", "br", "nf", "nr", "cje", "vje", "mje", "cjc", "vjc", "mjc", "fc", "tf",
            "tr", "kf", "af", "ikf", "ikr", "vaf", "var",
        ],
        "nmos" | "pmos" => &[
            "level", "kp", "vto", "lambda", "cgso", "cgdo", "cgbo", "tox", "cbd", "cj", "pb", "mj",
            "fc", "kf", "af", "nlev", "is", "js", "nfactor", "n", "tt",
        ],
        "opamp" => &["aol", "rout", "gbw", "en", "in", "fcorner"],
        _ => return Err(format!("unsupported model type {kind}")),
    };
    let params = parameters(body, allowed)?;
    let get = |key: &str, default: f64| params.get(key).copied().unwrap_or(default);
    for (key, &value) in &params {
        let ok = match key.as_str() {
            "level" => value == 1.,
            "is" | "js" if matches!(kind.as_str(), "nmos" | "pmos") => value >= 0.,
            "nlev" => matches!(value, 0. | 1. | 2.),
            "lambda" | "rout" | "cgso" | "cgdo" | "cgbo" | "cjo" | "tt" | "cje" | "cjc" | "tf"
            | "tr" | "cbd" | "cj" | "kf" | "en" | "in" | "fcorner" => value >= 0.,
            "m" | "mje" | "mjc" | "mj" | "fc" => (0.0..1.0).contains(&value),
            "vto" | "vt" | "von" | "voff" | "xti" => true,
            "rs" | "isr" => value >= 0.,
            "ikf" if kind == "d" && value != 0. => {
                return Err("only IKF=0 is supported for diodes".into());
            }
            "ikf" | "ikr" | "vaf" | "var" => {
                value == 0. || (value > 0. && value.recip().is_finite())
            }
            "nfactor" => (1.0..=10.).contains(&value),
            "vh" => value == 0.,
            _ => value > 0.,
        };
        if !ok {
            return Err(format!("invalid {kind} parameter {key}={value}"));
        }
    }
    let flicker = Flicker {
        kf: get("kf", 0.),
        af: get("af", 1.),
    };
    let fc = get("fc", 0.5);
    let model = match kind.as_str() {
        "sw" | "vswitch" => {
            let (off, on) = if kind == "sw" {
                let t = get("vt", 0.);
                (t, t)
            } else {
                let a = get("voff", 0.);
                let b = get("von", 1.);
                if a == b || !(b - a).is_finite() {
                    return Err("VSWITCH needs distinct VON and VOFF".into());
                }
                (a, b)
            };
            let ron = get("ron", 1.);
            let roff = get("roff", if kind == "sw" { 1e12 } else { 1e6 });
            if !(1. / ron).is_finite() || !(1. / roff).is_finite() {
                return Err("invalid switch conductance".into());
            }
            Model::S(Switch { ron, roff, off, on })
        }
        "d" => Model::D(Diode {
            vt: crate::solver::VT,
            rs: get("rs", 0.),
            eg: get("eg", 1.11),
            xti: get("xti", 3.),
            flicker,
            is: get("is", 1e-14),
            n: get("n", 1.),
            isr: get("isr", 0.),
            nr: get("nr", 2.),
            junction: Junction {
                c0: get("cjo", 0.),
                potential: get("vj", 1.),
                grading: get("m", 0.5),
                fc,
                transit: get("tt", 0.),
            },
        }),
        "npn" | "pnp" => {
            let is = get("is", 1e-16);
            let junction = |cap, potential, grading, time| Junction {
                c0: get(cap, 0.),
                potential: get(potential, 0.75),
                grading: get(grading, 0.33),
                fc,
                transit: get(time, 0.),
            };
            Model::Q(Bipolar {
                sign: if kind == "npn" { 1. } else { -1. },
                forward: Diode {
                    vt: crate::solver::VT,
                    rs: 0.,
                    eg: 1.11,
                    xti: 3.,
                    flicker,
                    is,
                    n: get("nf", 1.),
                    isr: 0.,
                    nr: 2.,
                    junction: junction("cje", "vje", "mje", "tf"),
                },
                reverse: Diode {
                    vt: crate::solver::VT,
                    rs: 0.,
                    eg: 1.11,
                    xti: 3.,
                    flicker,
                    is,
                    n: get("nr", 1.),
                    isr: 0.,
                    nr: 2.,
                    junction: junction("cjc", "vjc", "mjc", "tr"),
                },
                bf: get("bf", 100.),
                br: get("br", 1.),
                ikf: get("ikf", 0.),
                ikr: get("ikr", 0.),
                vaf: get("vaf", 0.),
                var: get("var", 0.),
            })
        }
        "nmos" | "pmos" => {
            if flicker.kf > 0. && !params.contains_key("tox") {
                return Err("MOS flicker noise requires explicit TOX, W and L".into());
            }
            let sign = if kind == "nmos" { 1. } else { -1. };
            Model::M {
                channel: Mos {
                    flicker,
                    nlev: get("nlev", 2.) as u8,
                    nfactor: get("nfactor", 0.),
                    sign,
                    threshold: sign * get("vto", 0.),
                    beta: get("kp", 2e-5),
                    lambda: get("lambda", 0.),
                    cox_wl: 0.,
                    body: Diode {
                        vt: crate::solver::VT,
                        rs: 0.,
                        eg: 1.11,
                        xti: 3.,
                        // Preserve the channel-only DC law of legacy decks.
                        // Explicit JS enables the MOS1 default lumped fallback.
                        is: get("is", if params.contains_key("js") { 1e-14 } else { 0. }),
                        n: get("n", 1.),
                        isr: 0.,
                        nr: 2.,
                        flicker: Flicker { kf: 0., af: 1. },
                        junction: Junction {
                            c0: get("cbd", 0.),
                            potential: get("pb", 0.8),
                            grading: get("mj", 0.5),
                            fc,
                            transit: get("tt", 0.),
                        },
                    },
                },
                cgso: get("cgso", 0.),
                cgdo: get("cgdo", 0.),
                cgbo: get("cgbo", 0.),
                tox: params.get("tox").copied(),
                js: get("js", 0.),
                // Explicit CBD (even zero) takes priority over CJ × AD.
                cj: if params.contains_key("cbd") {
                    0.
                } else {
                    get("cj", 0.)
                },
            }
        }
        "opamp" => {
            let gain = get("aol", 100_000.);
            let tau = (gain / get("gbw", 1e6)) / std::f64::consts::TAU;
            if !tau.is_finite() || tau <= 0. {
                return Err("OPAMP time constant out of range".into());
            }
            if get("fcorner", 0.) > 0. && get("en", 0.) == 0. {
                return Err("OPAMP FCORNER requires positive EN".into());
            }
            Model::A(OpAmp {
                en: get("en", 0.),
                input_noise: get("in", 0.),
                corner: get("fcorner", 0.),
                gain,
                rout: get("rout", 10.),
                tau,
            })
        }
        _ => unreachable!(),
    };
    Ok((name.to_ascii_lowercase(), model))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn inactive_junctions_use_device_defaults() {
        let c = parse(
            "defaults
D0 d 0 diode
Q0 c b 0 np
M0 d g s s nf
.model diode D
.model np NPN
.model nf NMOS
.op
.end",
        )
        .unwrap();
        let Kind::D(d) = c.elements[0].kind else {
            panic!()
        };
        let Kind::Q { model: q, .. } = c.elements[1].kind else {
            panic!()
        };
        let Kind::M { model: m, .. } = c.elements[2].kind else {
            panic!()
        };
        assert_eq!(m.cox_wl, 0.);
        for (j, v, grading) in [
            (d.junction, 1., 0.5),
            (q.forward.junction, 0.75, 0.33),
            (q.reverse.junction, 0.75, 0.33),
            (m.body.junction, 0.8, 0.5),
        ] {
            assert!(!j.enabled());
            assert_eq!((j.potential, j.grading, j.fc), (v, grading, 0.5));
        }
    }

    #[test]
    fn junction_and_oxide_geometry_are_instance_specific() {
        let c = parse(
            "geometry
M1 d g s s a W=5u L=1u AD=3p
M2 d g s s a W=5u L=2u AD=6p
M3 d g s s a W=5u L=1u
M4 d g s s d AD=3p
M5 d g s s z AD=3p
.model a NMOS(CJ=2m TOX=10n)
.model d PMOS(CBD=4f CJ=2m)
.model z PMOS(CBD=0 CJ=2m)
.op
.end",
        )
        .unwrap();
        let oxide = 3.9 * 8.854_187_812_8e-12 * 5e-12 / 10e-9;
        for (e, (drain, gate)) in c.elements.iter().zip([
            (6e-15, oxide),
            (12e-15, 2. * oxide),
            (0., oxide),
            (4e-15, 0.),
            (0., 0.),
        ]) {
            let Kind::M { model, .. } = e.kind else {
                panic!()
            };
            assert!((model.cox_wl - gate).abs() < 1e-28);
            assert!((model.body.junction.c0 - drain).abs() < 1e-28);
        }
    }

    #[test]
    fn rejects_nonphysical_charge_parameters_and_geometry() {
        for (kind, keys) in [
            ("D", "M=-1 CJO=-1p VJ=0 TT=-1p FC=1 CJO=1e400"),
            (
                "NPN",
                "MJC=1 MJE=-1 VJE=0 VJC=0 CJE=-1 CJC=-1 TF=-1 TR=-1 FC=-1",
            ),
            ("PMOS", "CJ=-1 CBD=-1 PB=0 MJ=1 FC=1 TOX=0"),
        ] {
            for field in keys.split_whitespace() {
                let err = parse(&format!(
                    "test\n.model x {kind}({field})\nR1 a 0 1\n.op\n.end"
                ))
                .unwrap_err();
                assert!(err.starts_with("line 2:"), "{field} {err}");
            }
        }
        for (params, geometry, reason) in [
            ("TOX=1n", "W=1u", "explicit"),
            ("TOX=1n", "L=1u", "explicit"),
            ("TOX=1n", "W=1e190 L=1e190", "out of range"),
            ("TOX=1n", "W=1e-190 L=1e-190", "out of range"),
            ("CJ=1", "AD=-1p", "AD"),
            ("CJ=1e-300", "AD=1e-40", "out of range"),
            ("CJ=1e300", "AD=1e40", "out of range"),
        ] {
            let deck =
                format!("test\nM1 d g s s nf {geometry}\n.model nf NMOS({params})\n.op\n.end");
            let err = parse(&deck).unwrap_err();
            assert!(err.starts_with("line 2:") && err.contains(reason), "{err}");
        }
    }
}
