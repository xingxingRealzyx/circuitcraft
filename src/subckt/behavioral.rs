//! Keep the behavioral expression intact while binding static fields and
//! preserving the same node namespace as the terminals of the driving source.
use super::{Budget, Expression, Frame, MAX_INPUT_BYTES, Res, valid_name};
use crate::parser::identifier;

pub(super) struct Template<'a>(Vec<Part<'a>>);
enum Part<'a> {
    Text(&'a str),
    Node(&'a str),
    Constant(Expression),
}

fn is_word(c: u8) -> bool {
    c.is_ascii_alphanumeric() || c == b'_'
}

fn voltage(s: &str, i: usize) -> bool {
    let bytes = s.as_bytes();
    matches!(bytes[i], b'v' | b'V')
        && (i == 0 || !is_word(bytes[i - 1]))
        && s[i + 1..].trim_start().starts_with('(')
}

fn is_dynamic(s: &str) -> bool {
    s.match_indices(['v', 'V']).any(|(i, _)| voltage(s, i))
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
    pub fn parse(raw: &'a str) -> Res<Self> {
        if raw.len() > 65_536 {
            return Err("VALUE expression exceeds 64 KiB".into());
        }
        let inner = raw.strip_prefix('{').ok_or("expected VALUE {expression}")?;
        let end = matching(inner)?;
        if end + 1 != inner.len() {
            return Err("unexpected text after behavioral VALUE expression".into());
        }
        let mut template = Self(vec![]);
        template.segment(&inner[..end])?;
        Ok(template)
    }

    fn segment(&mut self, mut input: &'a str) -> Res<()> {
        while let Some(i) = input
            .match_indices(['{', 'v', 'V'])
            .find_map(|(i, c)| (c == "{" || voltage(input, i)).then_some(i))
        {
            if i > 0 {
                self.0.push(Part::Text(&input[..i]));
            }
            let remaining = &input[i + 1..];
            if input.as_bytes()[i] == b'{' {
                let end = matching(remaining)?;
                let inner = &remaining[..end];
                if is_dynamic(inner) {
                    self.0.push(Part::Text("("));
                    self.segment(inner)?;
                    self.0.push(Part::Text(")"));
                } else {
                    self.0.push(Part::Constant(Expression::parse(inner)?));
                }
                input = &remaining[end + 1..];
            } else {
                let pins = remaining.trim_start().strip_prefix('(').unwrap();
                let (args, rest) = pins
                    .split_once(')')
                    .ok_or("missing ')' in VALUE voltage probe")?;
                self.0.push(Part::Text("V("));
                for (n, pin) in args.split(',').enumerate() {
                    if n >= 2 || !identifier(pin.trim()) {
                        return Err("expected V(node) or V(node,reference)".into());
                    }
                    if n == 1 {
                        self.0.push(Part::Text(","));
                    }
                    self.0.push(Part::Node(pin.trim()));
                }
                self.0.push(Part::Text(")"));
                input = rest;
            }
        }
        if !input.is_empty() {
            self.0.push(Part::Text(input));
        }
        Ok(())
    }

    pub fn render(
        &self,
        frame: &Frame<'_>,
        budget: &mut Budget,
        node: impl Fn(&str) -> String,
        hierarchical: bool,
    ) -> Res<String> {
        let mut raw = String::from("{");
        for part in &self.0 {
            match part {
                Part::Text(s) => raw.push_str(s),
                Part::Node(s) => {
                    if hierarchical && !valid_name(s) {
                        return Err(format!("invalid VALUE probe {s}"));
                    }
                    raw.push_str(&node(s));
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
        Ok(raw)
    }
}
