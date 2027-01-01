//! Keep the behavioral expression intact while binding static fields and
//! preserving instance-local node and voltage-source names.
use super::{Budget, Expression, Frame, MAX_INPUT_BYTES, Res, valid_name};
use crate::parser::identifier;

pub(super) struct Template<'a> {
    parts: Vec<Part<'a>>,
    suffix: &'a str,
}
enum Part<'a> {
    Text(&'a str),
    Node(&'a str),
    Current(&'a str),
    Constant(Expression),
}

fn is_word(c: u8) -> bool {
    c.is_ascii_alphanumeric() || c == b'_'
}

fn probe(s: &str, i: usize) -> bool {
    let bytes = s.as_bytes();
    matches!(bytes[i], b'v' | b'V' | b'i' | b'I')
        && (i == 0 || !is_word(bytes[i - 1]))
        && s[i + 1..].trim_start().starts_with('(')
}

fn is_dynamic(s: &str) -> bool {
    s.match_indices(['v', 'V', 'i', 'I'])
        .any(|(i, _)| probe(s, i))
}

fn matching(text: &str) -> Res<usize> {
    let mut depth = 1;
    for (i, c) in text.char_indices() {
        match c {
            '{' => {
                depth += 1;
                if depth > 32 {
                    return Err("VALUE brace nesting exceeds 32 levels".into());
                }
            }
            '}' => {
                depth -= 1;
                if depth == 0 {
                    return Ok(i);
                }
            }
            _ => {}
        }
    }
    Err("missing '}' in behavioral VALUE expression".into())
}

impl<'a> Template<'a> {
    pub fn parse(raw: &'a str, table: bool) -> Res<Self> {
        if raw.len() > 65_536 {
            return Err("VALUE expression exceeds 64 KiB".into());
        }
        let inner = raw.strip_prefix('{').ok_or("expected VALUE {expression}")?;
        let end = matching(inner)?;
        if !table && end + 1 != inner.len() {
            return Err("unexpected text after behavioral VALUE expression".into());
        }
        let mut template = Self {
            parts: vec![],
            suffix: &inner[end + 1..],
        };
        template.segment(&inner[..end])?;
        Ok(template)
    }

    // Lower the two-input quadratic to ordinary voltage products before
    // node binding. A fresh probe per factor keeps the expression a tree.
    pub fn poly2(input: [&'a str; 4], coeff: &[&'a str]) -> Res<Self> {
        if !input.iter().all(|pin| identifier(pin)) || !(1..=6).contains(&coeff.len()) {
            return Err("POLY(2) requires four nodes and 1..6 coefficients".into());
        }
        let mut parts = Vec::new();
        for (i, (&c, factors)) in coeff
            .iter()
            .zip([&[][..], &[0], &[2], &[0, 0], &[0, 2], &[2, 2]])
            .enumerate()
        {
            if i > 0 {
                parts.push(Part::Text("+"));
            }
            parts.push(Part::Constant(Expression::parse(c)?));
            for &k in factors {
                parts.extend([
                    Part::Text("*V("),
                    Part::Node(input[k]),
                    Part::Text(","),
                    Part::Node(input[k + 1]),
                    Part::Text(")"),
                ]);
            }
        }
        Ok(Self { parts, suffix: "" })
    }

    // Outside V(...) and I(...) probes, a bare identifier can be a scoped parameter.
    // Consume a whole alphanumeric run so suffixes and exponents stay intact.
    fn text(&mut self, text: &'a str) -> Res<()> {
        let bytes = text.as_bytes();
        let mut start = 0;
        let mut i = 0;
        while i < bytes.len() {
            if !is_word(bytes[i]) {
                i += 1;
                continue;
            }
            let left = i;
            while i < bytes.len() && is_word(bytes[i]) {
                i += 1;
            }
            if bytes[left].is_ascii_digit()
                || (left > 0 && bytes[left - 1] == b'.')
                || text[i..].trim_start().starts_with('(')
            {
                continue;
            }
            self.parts.push(Part::Text(&text[start..left]));
            self.parts
                .push(Part::Constant(Expression::parse(&text[left..i])?));
            start = i;
        }
        self.parts.push(Part::Text(&text[start..]));
        Ok(())
    }

    fn segment(&mut self, mut input: &'a str) -> Res<()> {
        while let Some(i) = input
            .match_indices(['{', 'v', 'V', 'i', 'I'])
            .find_map(|(i, c)| (c == "{" || probe(input, i)).then_some(i))
        {
            if i > 0 {
                self.text(&input[..i])?;
            }
            let remaining = &input[i + 1..];
            if input.as_bytes()[i] == b'{' {
                let end = matching(remaining)?;
                let inner = &remaining[..end];
                if is_dynamic(inner) {
                    self.parts.push(Part::Text("("));
                    self.segment(inner)?;
                    self.parts.push(Part::Text(")"));
                } else {
                    self.parts.push(Part::Constant(Expression::parse(inner)?));
                }
                input = &remaining[end + 1..];
            } else {
                let pins = remaining.trim_start().strip_prefix('(').unwrap();
                let (args, rest) = pins.split_once(')').ok_or("missing ')' in VALUE probe")?;
                if matches!(input.as_bytes()[i], b'i' | b'I') {
                    let source = args.trim();
                    if !identifier(source) || !source.starts_with(['v', 'V']) {
                        return Err(
                            "expected I(Vsource) with one independent voltage source".into()
                        );
                    }
                    self.parts.push(Part::Current(source));
                    input = rest;
                    continue;
                }
                self.parts.push(Part::Text("V("));
                for (n, pin) in args.split(',').enumerate() {
                    if n >= 2 || !identifier(pin.trim()) {
                        return Err("expected V(node) or V(node,reference)".into());
                    }
                    if n == 1 {
                        self.parts.push(Part::Text(","));
                    }
                    self.parts.push(Part::Node(pin.trim()));
                }
                self.parts.push(Part::Text(")"));
                input = rest;
            }
        }
        if !input.is_empty() {
            self.text(input)?;
        }
        Ok(())
    }

    pub fn render(
        &self,
        frame: &Frame<'_>,
        budget: &mut Budget,
        node: impl Fn(&str) -> String,
        hierarchical: bool,
        path: &str,
    ) -> Res<String> {
        let mut raw = String::from("{");
        for part in &self.parts {
            match part {
                Part::Text(s) => raw.push_str(s),
                Part::Node(s) => {
                    if hierarchical && !valid_name(s) {
                        return Err(format!("invalid VALUE probe {s}"));
                    }
                    raw.push_str(&node(s));
                }
                Part::Current(source) => {
                    // This names a component, never a formal pin. The flattened
                    // spelling must match the independent source in this instance.
                    if hierarchical && !valid_name(source) {
                        return Err(format!("invalid current probe {source}"));
                    }
                    raw.push_str("I(");
                    if !path.is_empty() {
                        raw.push_str("V:");
                        raw.push_str(path);
                    }
                    raw.push_str(source);
                    raw.push(')');
                }
                Part::Constant(e) => {
                    raw.push_str(&format!("({:e})", frame.eval(e, budget)?));
                }
            }
            if raw.len() >= MAX_INPUT_BYTES {
                return Err("expanded VALUE expression exceeds 2 MiB".into());
            }
        }
        raw.push('}');
        raw.push_str(self.suffix);
        Ok(raw)
    }
}
