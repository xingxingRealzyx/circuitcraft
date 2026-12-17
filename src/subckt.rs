//! Expand a closed set of top-level definitions before parsing the flat deck.
//! Names are case-insensitive and the spelling of each instance is preserved.
use crate::{
    MAX_INPUT_BYTES,
    parser::{
        identifier,
        models::{Model, element, parse_model},
        tokens,
    },
};
use std::{
    borrow::Cow,
    collections::{BTreeMap, HashMap, HashSet},
};

const MAX_DEPTH: usize = 32;
const MAX_LINES: usize = 32_768;
const MAX_NAME: usize = 1024;
const MAX_PINS: usize = 256;

type Res<T> = Result<T, String>;

struct Line<'a> {
    number: usize,
    words: Vec<&'a str>,
}

impl Line<'_> {
    fn error(&self, message: impl std::fmt::Display) -> String {
        format!("line {}: {message}", self.number)
    }

    fn prefix(&self) -> u8 {
        self.words[0].as_bytes()[0].to_ascii_lowercase()
    }

    // The model token, when present, immediately follows the terminal list.
    fn shape(&self) -> (usize, bool) {
        match self.prefix() {
            b'd' => (2, true),
            b'q' => (3, true),
            b'm' => (4, true),
            b'a' => (5, true),
            b'e' => (4, false),
            _ => (2, false),
        }
    }
}

#[derive(Default)]
struct Scope<'a> {
    name: &'a str,
    pins: Vec<&'a str>,
    lines: Vec<Line<'a>>,
    models: HashMap<String, Model>,
    names: HashSet<String>,
}

type Definitions<'a> = BTreeMap<String, Scope<'a>>;

fn valid_name(s: &str) -> bool {
    // Reserve ':' for the expanded namespace. For example, a hand-written
    // XA:mid could otherwise silently short a top-level net to an internal one.
    s.len() <= MAX_NAME && identifier(s) && !s.contains(':')
}

impl<'a> Scope<'a> {
    fn definition(line: &Line<'a>) -> Res<Self> {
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
            pins: pins.to_vec(),
            ..Self::default()
        })
    }

    fn push(&mut self, line: Line<'a>) -> Res<()> {
        let name = line.words[0];
        if name.eq_ignore_ascii_case(".model") {
            let (id, model) = parse_model(&line.words[1..]).map_err(|e| line.error(e))?;
            if !valid_name(&id) || self.models.insert(id.clone(), model).is_some() {
                return Err(line.error(format!("invalid or duplicate model {id}")));
            }
        } else if line.prefix() == b'.' {
            if !self.name.is_empty() {
                return Err(line.error(format!("unsupported subcircuit directive {name}")));
            }
        } else {
            if !valid_name(name) || !self.names.insert(name.to_ascii_lowercase()) {
                return Err(line.error(format!("invalid or duplicate element {name}")));
            }
            if line.prefix() == b'x'
                && (line.words.len() < 3 || line.words[1..].iter().any(|s| !valid_name(s)))
            {
                return Err(line.error("expected Xname nodes subcircuit without parameters"));
            }
        }
        self.lines.push(line);
        Ok(())
    }

    fn local_model(&self, name: &str) -> bool {
        self.models.contains_key(&name.to_ascii_lowercase())
    }

    // Reuse the flat parser even for unused definitions. Simulated terminal
    // indices only have to preserve equality within this primitive.
    fn validate(&self, defs: &Definitions<'_>, global: &Self) -> Res<()> {
        for line in &self.lines {
            let w = &line.words;
            match line.prefix() {
                b'.' => continue,
                b'x' => {
                    let target = w.last().unwrap();
                    let sub = defs
                        .get(&target.to_ascii_lowercase())
                        .ok_or_else(|| line.error(format!("unknown subcircuit {target}")))?;
                    if w.len() - 2 != sub.pins.len() {
                        return Err(line.error(format!(
                            "{} expects {} pins",
                            sub.name,
                            sub.pins.len()
                        )));
                    }
                    continue;
                }
                _ => {}
            }
            let (count, modeled) = line.shape();
            if w.len() <= count || !w[1..=count].iter().all(|s| valid_name(s)) {
                return Err(line.error("invalid or missing terminals"));
            }
            let local = modeled && w.get(count + 1).is_some_and(|m| self.local_model(m));
            let models = if local { &self.models } else { &global.models };
            element(w, models, |n| {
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
            let w = &line.words;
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
                self.emit(defs, sub, &child_path, &pins)?;
                continue;
            }
            self.write("\n")?;
            let (count, modeled) = line.shape();
            for (i, &word) in w.iter().enumerate() {
                if i != 0 {
                    self.write(" ")?;
                }
                if path.is_empty() {
                    self.write(word)?;
                } else if line.prefix() == b'.' {
                    // .model is the only directive allowed inside a definition.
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
                    if modeled && i == count + 1 && scope.local_model(word) {
                        self.write(path)?;
                    }
                    self.write(word)?;
                }
            }
        }
        Ok(())
    }
}

pub(crate) fn expand(text: &str) -> Res<Cow<'_, str>> {
    let mut lines = text.lines();
    let title = lines.next().unwrap_or("");
    if !lines.clone().any(|raw| {
        let s = raw.trim_start();
        s.starts_with(['x', 'X'])
            || s.get(..5).is_some_and(|w| w.eq_ignore_ascii_case(".ends"))
            || s.get(..7)
                .is_some_and(|w| w.eq_ignore_ascii_case(".subckt"))
    }) {
        return Ok(Cow::Borrowed(text));
    }

    let mut root = Scope::default();
    let mut current: Option<Scope<'_>> = None;
    let mut defs = Definitions::new();
    let mut ended = false;
    let mut count = 0;
    for (i, raw) in lines.enumerate() {
        let raw = raw.trim();
        if raw.is_empty() || raw.starts_with('*') {
            continue;
        }
        count += 1;
        let line = Line {
            number: i + 2,
            words: tokens(raw),
        };
        if count > MAX_LINES {
            return Err(line.error("hierarchical netlist exceeds 32768 statements"));
        }
        if ended {
            return Err(line.error("unexpected data after .end"));
        }
        match line.words[0].to_ascii_lowercase().as_str() {
            ".subckt" => {
                if current.is_some() {
                    return Err(line.error("nested .subckt definitions are unsupported"));
                }
                current = Some(Scope::definition(&line)?);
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
                current.as_mut().unwrap_or(&mut root).push(line)?;
            }
        }
    }
    if let Some(sub) = current {
        return Err(format!("missing .ends for {}", sub.name));
    }
    for scope in std::iter::once(&root).chain(defs.values()) {
        scope.validate(&defs, &root)?;
    }
    let mut depths = HashMap::new();
    for scope in defs.values() {
        scope.depth(&defs, &mut HashSet::new(), &mut depths)?;
    }
    let mut output = Output::default();
    output.write(title)?;
    output.emit(&defs, &root, "", &HashMap::new())?;
    Ok(Cow::Owned(output.deck))
}
