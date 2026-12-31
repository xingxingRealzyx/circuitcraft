//! Independent current and voltage generators evaluated at the DC operating point.
use super::{BTreeSet, C, Generator, Kind, Solver};
use crate::circuit::Flicker;

const TWO_Q: f64 = 2. * 1.602_176_634e-19;

fn flicker(model: Flicker, current: f64) -> f64 {
    if model.kf == 0. {
        0.
    } else {
        model.kf * current.abs().powf(model.af)
    }
}

impl Solver<'_> {
    pub(super) fn generators(
        &self,
        bias: &[C],
        warnings: &mut BTreeSet<&'static str>,
    ) -> Result<Vec<Generator<'_>>, String> {
        let mut sources = Vec::new();
        let four_kt = 4. * 1.380_649e-23 * (self.circuit.temperature_c + 273.15);
        for (e, &k) in self.circuit.elements.iter().zip(&self.branches) {
            let mut add = |port, mechanism, power_at_1hz: f64, exponent| {
                if power_at_1hz != 0. {
                    sources.push(Generator {
                        element: e.name.strip_prefix("@Rs:").unwrap_or(&e.name),
                        mechanism,
                        port,
                        power_at_1hz,
                        exponent,
                        previous: 0.,
                        output_power: 0.,
                    });
                }
            };
            let port = (e.p, e.n);
            match e.kind {
                Kind::S { plus, minus, model } => {
                    let g = model.conductance((bias[plus] - bias[minus]).re).0;
                    add(port, "thermal", four_kt * g, 0.);
                }
                Kind::G { .. }
                | Kind::Behavior { .. }
                | Kind::Initial(_)
                | Kind::T { .. }
                | Kind::CurrentControlled { .. } => {}
                Kind::R(r) => add(
                    port,
                    if e.name.starts_with("@Rs:") {
                        "series_thermal"
                    } else {
                        "thermal"
                    },
                    four_kt / r,
                    0.,
                ),
                Kind::D(model) => {
                    let i = e.flows(bias)?.0.current();
                    add(port, "shot", TWO_Q * i.abs(), 0.);
                    add(port, "flicker", flicker(model.flicker, i), 1.);
                }
                Kind::Q { base, model } => {
                    let (ic, ib) = e.flows(bias)?;
                    let ib = ib.ok_or("missing BJT base current")?.current();
                    add(port, "collector_shot", TWO_Q * ic.current().abs(), 0.);
                    add((base, e.n), "base_shot", TWO_Q * ib.abs(), 0.);
                    add(
                        (base, e.n),
                        "flicker",
                        flicker(model.forward.flicker, ib),
                        1.,
                    );
                }
                Kind::M { gate, model, .. } => {
                    let flow = e.flows(bias)?.0;
                    let gm = flow.transconductance().abs();
                    add(port, "channel_thermal", four_kt * (2. / 3.) * gm, 0.);
                    // The long-channel saturation noise law is only an
                    // approximation when the channel is in its linear region.
                    let overdrive_at =
                        |pin: usize| model.sign * (bias[gate] - bias[pin]).re - model.threshold;
                    let source = overdrive_at(e.n);
                    let drain = if model.nfactor > 0. {
                        source - model.nfactor * model.sign * (bias[e.p] - bias[e.n]).re
                    } else {
                        overdrive_at(e.p)
                    };
                    if source.min(drain) > 0. {
                        warnings.insert("mos_triode_approximation");
                    }
                    if model.nfactor > 0. && source.max(drain) <= 0. {
                        warnings.insert("mos_weak_inversion_noise_approximation");
                    }
                    let f = model.flicker;
                    if model.nlev == 2 {
                        add(port, "flicker", f.kf * gm * gm, f.af);
                    } else {
                        add(port, "flicker", flicker(f, flow.current()), 1.);
                    }
                }
                Kind::A {
                    plus,
                    minus,
                    high,
                    low,
                    model,
                } => {
                    let pole = k + 1;
                    if model.en == 0. && model.input_noise == 0. {
                        warnings.insert("opamp_noise_unspecified");
                    }
                    if bias[pole].re > bias[high].re || bias[pole].re < bias[low].re {
                        warnings.insert("opamp_saturated");
                    }
                    // The pole equation is (1 + s*tau)*P = AOL*(V+ - V- + en).
                    let white = (model.gain * model.en).powi(2);
                    add((pole, 0), "voltage_white", white, 0.);
                    add((pole, 0), "voltage_flicker", white * model.corner, 1.);
                    add((plus, 0), "plus_current", model.input_noise.powi(2), 0.);
                    add((minus, 0), "minus_current", model.input_noise.powi(2), 0.);
                }
                Kind::V(_)
                | Kind::I(_)
                | Kind::E { .. }
                | Kind::L(_)
                | Kind::Saturable(_)
                | Kind::C(_) => {}
            }
        }
        Ok(sources)
    }
}
