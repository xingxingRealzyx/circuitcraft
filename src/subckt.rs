//! Expand a closed set of top-level definitions before parsing the flat deck.
//! Names are case-insensitive and the spelling of each instance is preserved.
use crate::{
    MAX_INPUT_BYTES,
    parser::{
        identifier,
        models::{Model, element, parse_model},
    },
};
use std::{
    borrow::Cow,
    collections::{BTreeMap, HashMap, HashSet},
};

mod behavioral;
mod expression;
mod parameters;
mod statements;
use expression::Expression;
use parameters::{Budget, Frame, Parameters, Values};

const MAX_DEPTH: usize = 32;
const MAX_LINES: usize = 32_768;
const MAX_NAME: usize = 1024;
const MAX_PINS: usize = 256;

type Res<T> = Result<T, String>;

struct Line<'a> {
    number: usize,
    words: Vec<&'a str>,
    expr: Vec<(usize, Expression)>,
    assignments: Parameters,
    behavioral: Option<behavioral::Template<'a>>,
}

impl Line<'_> {
    fn error(&self, message: impl std::fmt::Display) -> String {
        format!("line {}: {message}", self.number)
    }

    fn prefix(&self) -> u8 {
        self.words[0].as_bytes()[0].to_ascii_lowercase()
    }

    fn control_index(&self) -> Option<usize> {
        match self.prefix() {
            b'h' | b'f' => Some(3),
            b'e' | b'g' if self.words.len() == 8 && self.words[3..6] == ["VALUE", "I", "("] => {
                Some(6)
            }
            _ => None,
        }
    }

    // The model token, when present, immediately follows the terminal list.
    fn shape(&self) -> (usize, bool) {
        match self.prefix() {
            b'd' => (2, true),
            b'q' => (3, true),
            b'm' | b's' => (4, true),
            b'a' => (5, true),
            b'e' | b'g' if self.behavioral.is_some() || self.control_index().is_some() => {
                (2, false)
            }
            b'e' | b'g' | b't' => (4, false),
            _ => (2, false),
        }
    }
}

#[derive(Default)]
struct Scope<'a> {
    name: &'a str,
    builtin: bool,
    pins: Vec<&'a str>,
    lines: Vec<Line<'a>>,
    models: HashMap<String, Model>,
    parameters: Parameters,
    defaults: Values,
    names: HashSet<String>,
}

type Definitions<'a> = BTreeMap<String, Scope<'a>>;

fn valid_name(s: &str) -> bool {
    // Reserve ':' for the expanded namespace. For example, a hand-written
    // XA:mid could otherwise silently short a top-level net to an internal one.
    s.len() <= MAX_NAME && identifier(s) && !s.contains(':')
}

impl<'a> Scope<'a> {
    fn definition(line: Line<'a>, builtin: bool) -> Res<Self> {
        let [_, name, pins @ ..] = line.words.as_slice() else {
            return Err(line.error("expected .subckt name pins"));
        };
        if !valid_name(name) || !(1..=MAX_PINS).contains(&pins.len()) {
            return Err(line.error("expected .subckt name and 1 to 256 pins"));
        }
        let mut unique = HashSet::new();
        for &pin in pins {
            if !valid_name(pin) || pin == "0" || !unique.insert(pin.to_ascii_lowercase()) {
                return Err(line.error(format!("invalid or duplicate subcircuit pin {pin}")));
            }
        }
        Ok(Self {
            name,
            builtin,
            pins: pins.to_vec(),
            parameters: line.assignments,
            ..Self::default()
        })
    }

    fn push(&mut self, line: Line<'a>, hierarchical: bool) -> Res<()> {
        let name = line.words[0];
        if line.prefix() == b'.' {
            if !self.name.is_empty()
                && !name.eq_ignore_ascii_case(".model")
                && !name.eq_ignore_ascii_case(".ic")
            {
                return Err(line.error(format!("unsupported subcircuit directive {name}")));
            }
        } else {
            let valid = if hierarchical { valid_name } else { identifier };
            if !valid(name) || !self.names.insert(name.to_ascii_lowercase()) {
                return Err(line.error(format!("invalid or duplicate element {name}")));
            }
            if line.prefix() == b'x'
                && (line.words.len() < 3 || line.words[1..].iter().any(|s| !valid_name(s)))
            {
                return Err(line.error("expected Xname nodes subcircuit [PARAMS: key=value]"));
            }
        }
        self.lines.push(line);
        Ok(())
    }

    fn local_model(&self, name: &str) -> bool {
        self.models.contains_key(&name.to_ascii_lowercase())
    }

    // Parse default model cards even in unused definitions. Actual instances
    // are parsed again by the flat parser after their overrides are applied.
    fn collect_models(
        &mut self,
        frame: &Frame<'_>,
        budget: &mut Budget,
        hierarchical: bool,
    ) -> Res<()> {
        for line in self
            .lines
            .iter()
            .filter(|l| l.words[0].eq_ignore_ascii_case(".model"))
        {
            let mut storage = Vec::new();
            let w = line.rendered(frame, budget, &mut storage)?;
            let (id, model) = parse_model(&w[1..]).map_err(|e| line.error(e))?;
            if (hierarchical && !valid_name(&id)) || self.models.insert(id.clone(), model).is_some()
            {
                return Err(line.error(format!("invalid or duplicate model {id}")));
            }
        }
        Ok(())
    }

    // Reuse the flat parser even for unused definitions. Simulated terminal
    // indices only have to preserve equality within this primitive.
    fn validate(
        &self,
        defs: &Definitions<'_>,
        global: &Self,
        frame: &Frame<'_>,
        budget: &mut Budget,
        hierarchical: bool,
    ) -> Res<()> {
        for line in &self.lines {
            if line.prefix() == b'.' && !line.words[0].eq_ignore_ascii_case(".ic") {
                continue;
            }
            let mut storage = Vec::new();
            let w = line.rendered(frame, budget, &mut storage)?;
            if line.prefix() == b'x' {
                let target = w.last().unwrap();
                let sub = defs
                    .get(&target.to_ascii_lowercase())
                    .ok_or_else(|| line.error(format!("unknown subcircuit {target}")))?;
                let overrides = line
                    .assignments
                    .overrides(&sub.parameters, frame, budget)
                    .map_err(|e| line.error(e))?;
                if sub.builtin {
                    let values = sub
                        .parameters
                        .resolve(frame.globals, overrides, budget)
                        .map_err(|e| line.error(e))?;
                    validate_analog(sub.name, &values).map_err(|e| line.error(e))?;
                }
                if w.len() - 2 != sub.pins.len() {
                    return Err(line.error(format!(
                        "{} expects {} pins",
                        sub.name,
                        sub.pins.len()
                    )));
                }
                continue;
            }
            let valid = if hierarchical { valid_name } else { identifier };
            if line.prefix() == b'.' {
                if !matches!(w.as_ref(),[_,v,"(",pin,")",value] | [_,v,"(",pin,")","=",value]
                    if v.eq_ignore_ascii_case("v") && valid(pin) && *pin!="0" && crate::parser::number(value).is_ok())
                {
                    return Err(line.error("expected .ic V(node) [=] voltage"));
                }
                continue;
            }
            if let Some(i) = line.control_index()
                && (w.len() != i + 2
                    || !w[i].starts_with(['v', 'V'])
                    || !valid(w[i])
                    || !self.names.contains(&w[i].to_ascii_lowercase()))
            {
                return Err(
                    line.error("F/H requires an independent voltage source in the same scope")
                );
            }
            let (count, modeled) = line.shape();
            if w.len() <= count || !w[1..=count].iter().all(|s| valid(s)) {
                return Err(line.error("invalid or missing terminals"));
            }
            if let Some(template) = &line.behavioral {
                let raw = template
                    .render(frame, budget, str::to_owned, hierarchical, "")
                    .map_err(|e| line.error(e))?;
                let mut nodes = HashMap::new();
                // Check even unused definitions and inactive IF branches.
                // The flat parser binds the actual element index later.
                let source = |name: &str| {
                    if self.names.contains(&name.to_ascii_lowercase()) {
                        Ok(0)
                    } else {
                        Err(format!(
                            "I({name}) requires an independent voltage source in the same scope"
                        ))
                    }
                };
                crate::behavior::parse(
                    &raw,
                    w[3] == "TABLE",
                    |n| {
                        let index = nodes.len() + 1;
                        Ok(*nodes.entry(n.to_ascii_lowercase()).or_insert(index))
                    },
                    source,
                )
                .map_err(|e| line.error(e))?;
                continue;
            }
            let local = modeled && w.get(count + 1).is_some_and(|m| self.local_model(m));
            let models = if local { &self.models } else { &global.models };
            element(&w, models, |n| {
                w[1..=count]
                    .iter()
                    .position(|s| s.eq_ignore_ascii_case(n))
                    .ok_or_else(|| format!("invalid terminal {n}"))
            })
            .map_err(|e| line.error(e))?;
        }
        Ok(())
    }

    fn depth(
        &self,
        defs: &Definitions<'_>,
        active: &mut HashSet<String>,
        depths: &mut HashMap<String, usize>,
    ) -> Res<usize> {
        let key = self.name.to_ascii_lowercase();
        if let Some(&d) = depths.get(&key) {
            return Ok(d);
        }
        if !active.insert(key.clone()) {
            return Err(format!("recursive subcircuit {}", self.name));
        }
        if active.len() > MAX_DEPTH {
            return Err("subcircuit nesting exceeds 32 levels".into());
        }
        let mut height = 1;
        for line in self.lines.iter().filter(|l| l.prefix() == b'x') {
            let sub = &defs[&line.words.last().unwrap().to_ascii_lowercase()];
            height = height.max(1 + sub.depth(defs, active, depths)?);
            if height > MAX_DEPTH {
                return Err(line.error("subcircuit nesting exceeds 32 levels"));
            }
        }
        active.remove(&key);
        depths.insert(key, height);
        Ok(height)
    }
}

#[derive(Default)]
struct Output {
    deck: String,
    visits: usize,
    binding_bytes: usize,
    budget: Budget,
}

impl Output {
    fn write(&mut self, s: &str) -> Res<()> {
        if self.deck.len() + s.len() > MAX_INPUT_BYTES {
            return Err("expanded netlist exceeds 2 MiB".into());
        }
        self.deck.push_str(s);
        Ok(())
    }

    fn emit(
        &mut self,
        defs: &Definitions<'_>,
        scope: &Scope<'_>,
        path: &str,
        pins: &HashMap<String, String>,
        frame: &Frame<'_>,
    ) -> Res<()> {
        let node = |s: &str| {
            if s == "0" || path.is_empty() {
                s.to_owned()
            } else {
                pins.get(&s.to_ascii_lowercase())
                    .cloned()
                    .unwrap_or_else(|| format!("{path}{s}"))
            }
        };
        for line in &scope.lines {
            self.visits += 1;
            if self.visits > MAX_LINES {
                return Err(line.error("subcircuit expansion exceeds 32768 statements"));
            }
            let mut storage = Vec::new();
            let w = line.rendered(frame, &mut self.budget, &mut storage)?;
            if line.prefix() == b'x' {
                let sub = &defs[&w.last().unwrap().to_ascii_lowercase()];
                let child_path = format!("{path}{}:", w[0]);
                if child_path.len() > MAX_NAME {
                    return Err(line.error("subcircuit path exceeds 1024 bytes"));
                }
                // A wide fan-out can spend most of its work forwarding long
                // pin names even if the final primitives use only one of them.
                let mut pins = HashMap::new();
                for (formal, actual) in sub.pins.iter().zip(&w[1..]) {
                    let net = node(actual);
                    self.binding_bytes += formal.len() + net.len();
                    if self.binding_bytes > 2 * MAX_INPUT_BYTES {
                        return Err(line.error("subcircuit pin bindings exceed 4 MiB"));
                    }
                    pins.insert(formal.to_ascii_lowercase(), net);
                }
                let overrides = line
                    .assignments
                    .overrides(&sub.parameters, frame, &mut self.budget)
                    .map_err(|e| line.error(e))?;
                let locals = sub
                    .parameters
                    .resolve(frame.globals, overrides, &mut self.budget)
                    .map_err(|e| line.error(e))?;
                if sub.builtin {
                    validate_analog(sub.name, &locals).map_err(|e| line.error(e))?;
                }
                self.emit(
                    defs,
                    sub,
                    &child_path,
                    &pins,
                    &Frame {
                        globals: frame.globals,
                        locals: &locals,
                    },
                )?;
                continue;
            }
            self.write("\n")?;
            if w[0].eq_ignore_ascii_case(".ic") {
                self.write(".ic V(")?;
                self.write(&node(w[3]))?;
                self.write(") = ")?;
                self.write(w.last().unwrap())?;
                continue;
            }
            let (count, modeled) = line.shape();
            for (i, &word) in w.iter().enumerate() {
                if i != 0 {
                    self.write(" ")?;
                }
                if path.is_empty() {
                    self.write(word)?;
                } else if line.prefix() == b'.' {
                    // .ic has already been emitted above. Only .model remains.
                    if i == 1 {
                        self.write(path)?;
                    }
                    self.write(word)?;
                } else if i == 0 {
                    self.write(&word[..1])?;
                    self.write(":")?;
                    self.write(path)?;
                    self.write(word)?;
                } else if i <= count {
                    self.write(&node(word))?;
                } else {
                    if line.control_index() == Some(i) {
                        self.write("V:")?;
                        self.write(path)?;
                    }
                    if modeled && i == count + 1 && scope.local_model(word) {
                        self.write(path)?;
                    }
                    self.write(word)?;
                }
            }
            if let Some(template) = &line.behavioral {
                let expr = template
                    .render(frame, &mut self.budget, node, !path.is_empty(), path)
                    .map_err(|e| line.error(e))?;
                self.write(" ")?;
                self.write(&expr)?;
            }
        }
        Ok(())
    }
}

fn validate_analog(name: &str, values: &Values) -> Res<()> {
    for (key, &v) in values {
        let valid = match key.as_str() {
            "vos" | "voff" | "von" => true,
            "head" | "hyst" => v >= 0.,
            "mismatch" => v > -1.,
            _ => v > 0.,
        };
        if !valid {
            return Err(format!("{name} invalid parameter {key}"));
        }
    }
    if name == "CC_TRACK" && (values["ron"] >= values["roff"] || values["von"] <= values["voff"]) {
        return Err("CC_TRACK requires RON < ROFF and VON > VOFF".into());
    }
    Ok(())
}

pub(crate) fn expand(text: &str) -> Res<Cow<'_, str>> {
    let mut lines = text.lines();
    let title = lines.next().unwrap_or("");
    let hierarchical = lines.clone().any(|raw| {
        let s = raw.trim_start();
        s.starts_with(['x', 'X'])
            || s.get(..4).is_some_and(|w| w.eq_ignore_ascii_case(".use"))
            || s.get(..5).is_some_and(|w| w.eq_ignore_ascii_case(".ends"))
            || s.get(..7)
                .is_some_and(|w| w.eq_ignore_ascii_case(".subckt"))
    });
    if !hierarchical
        && !lines.clone().any(|raw| {
            let s = raw.trim_start();
            !s.starts_with('*')
                && (s.starts_with('+')
                    || s.contains(['{', '}'])
                    || (s.starts_with(['E', 'e', 'G', 'g'])
                        && s.split_whitespace().nth(3).is_some_and(|w| {
                            w.get(..4).is_some_and(|t| t.eq_ignore_ascii_case("poly"))
                        }))
                    || s.get(..6).is_some_and(|w| w.eq_ignore_ascii_case(".param")))
        })
    {
        return Ok(Cow::Borrowed(text));
    }
    let mut logical = statements::logical_lines(lines)?;
    // A single opt-in, compiled-in library. Never resolve user paths or
    // commands. The usual parser binds names, validates and budgets each X.
    let mut import_line = None;
    if let Some(i) = logical.iter().position(|(_, line)| {
        line.split_whitespace()
            .next()
            .is_some_and(|s| s.eq_ignore_ascii_case(".use"))
    }) {
        let (line, raw) = &logical[i];
        let mut fields = raw.split_whitespace().skip(1);
        if !fields
            .next()
            .is_some_and(|s| s.eq_ignore_ascii_case("analog"))
            || fields.next().is_some()
        {
            return Err(format!("line {line}: expected .use analog"));
        }
        let builtins = statements::logical_lines(include_str!("subckt/analog.cir").lines())?;
        let origin = *line;
        import_line = Some(origin);
        logical.splice(i..=i, builtins.into_iter().map(|(_, line)| (origin, line)));
    }
    let mut root = Scope::default();
    let mut current: Option<Scope<'_>> = None;
    let mut defs = Definitions::new();
    let mut ended = false;
    for (number, raw) in &logical {
        if raw
            .split_whitespace()
            .next()
            .is_some_and(|s| s.eq_ignore_ascii_case(".use"))
        {
            return Err(format!("line {number}: duplicate .use analog"));
        }
        if ended {
            return Err(format!("line {number}: unexpected data after .end"));
        }
        if raw
            .split_whitespace()
            .next()
            .unwrap()
            .eq_ignore_ascii_case(".param")
        {
            current
                .as_mut()
                .unwrap_or(&mut root)
                .parameters
                .add(&raw[6..], *number, false)
                .map_err(|e| format!("line {number}: {e}"))?;
            continue;
        }
        let line = Line::parse(raw, *number).map_err(|e| format!("line {number}: {e}"))?;
        match line.words[0].to_ascii_lowercase().as_str() {
            ".subckt" => {
                if current.is_some() {
                    return Err(line.error("nested .subckt definitions are unsupported"));
                }
                current = Some(Scope::definition(line, Some(*number) == import_line)?);
            }
            ".ends" => {
                let sub = current
                    .take()
                    .ok_or_else(|| line.error("unexpected .ends"))?;
                if line.words.len() > 2
                    || line
                        .words
                        .get(1)
                        .is_some_and(|n| !n.eq_ignore_ascii_case(sub.name))
                {
                    return Err(line.error(format!("expected .ends {}", sub.name)));
                }
                if sub.names.is_empty() {
                    return Err(line.error("empty subcircuit"));
                }
                let key = sub.name.to_ascii_lowercase();
                if defs.insert(key.clone(), sub).is_some() {
                    return Err(line.error(format!("duplicate subcircuit {key}")));
                }
            }
            key => {
                ended = key == ".end";
                current
                    .as_mut()
                    .unwrap_or(&mut root)
                    .push(line, hierarchical)?;
            }
        }
    }
    if let Some(sub) = current {
        return Err(format!("missing .ends for {}", sub.name));
    }
    let mut output = Output::default();
    let empty = Values::new();
    let globals = root
        .parameters
        .resolve(&empty, Values::new(), &mut output.budget)?;
    let root_frame = Frame {
        globals: &globals,
        locals: &empty,
    };
    root.collect_models(&root_frame, &mut output.budget, hierarchical)?;
    root.validate(&defs, &root, &root_frame, &mut output.budget, hierarchical)?;
    for sub in defs.values_mut() {
        let defaults = sub
            .parameters
            .resolve(&globals, Values::new(), &mut output.budget)?;
        sub.collect_models(
            &Frame {
                globals: &globals,
                locals: &defaults,
            },
            &mut output.budget,
            true,
        )?;
        sub.defaults = defaults;
    }
    for sub in defs.values() {
        sub.validate(
            &defs,
            &root,
            &Frame {
                globals: &globals,
                locals: &sub.defaults,
            },
            &mut output.budget,
            true,
        )?;
    }
    let mut depths = HashMap::new();
    for scope in defs.values() {
        scope.depth(&defs, &mut HashSet::new(), &mut depths)?;
    }
    output.write(title)?;
    output.emit(&defs, &root, "", &HashMap::new(), &root_frame)?;
    Ok(Cow::Owned(output.deck))
}
