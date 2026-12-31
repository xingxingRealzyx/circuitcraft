//! Read logical lines while retaining original physical line numbers. Protect
//! numeric fields so a substituted number can never change the wiring.
use super::{
    Line, MAX_LINES, Res,
    expression::Expression,
    parameters::{Budget, Frame, Parameters, split_header},
};
use crate::parser::tokens;
use std::borrow::Cow;

pub(super) fn logical_lines<'a>(
    lines: impl Iterator<Item = &'a str>,
) -> Res<Vec<(usize, Cow<'a, str>)>> {
    let mut result: Vec<(usize, Cow<'a, str>)> = Vec::new();
    for (i, raw) in lines.enumerate() {
        let number = i + 2;
        let raw = crate::parser::statement(raw);
        if raw.is_empty() || raw.starts_with('*') {
            continue;
        }
        if let Some(more) = raw.strip_prefix('+') {
            let Some((_, body)) = result.last_mut() else {
                return Err(format!("line {number}: unexpected continuation"));
            };
            if more.trim().is_empty() {
                return Err(format!("line {number}: empty continuation"));
            }
            let text = body.to_mut();
            text.push(' ');
            text.push_str(more.trim());
        } else {
            if result.len() >= MAX_LINES {
                return Err(format!(
                    "line {number}: hierarchical netlist exceeds 32768 statements"
                ));
            }
            result.push((number, Cow::Borrowed(raw)));
        }
    }
    Ok(result)
}

impl<'a> Line<'a> {
    pub(super) fn parse(raw: &'a str, number: usize) -> Res<Self> {
        let field = raw.split_whitespace().next().unwrap();
        let (head, tail) = if field.starts_with(['x', 'X']) || field.eq_ignore_ascii_case(".subckt")
        {
            split_header(raw)
        } else {
            (raw, None)
        };
        if field.starts_with(['E', 'e', 'G', 'g'])
            && let Some((prefix, _)) = head.split_once('{')
        {
            let mut w = tokens(prefix.trim());
            if matches!(w.as_slice(), [_,_,_,keyword]|[_,_,_,keyword,"="] if keyword.eq_ignore_ascii_case("value") || keyword.eq_ignore_ascii_case("table"))
            {
                w.truncate(4);
                let table = w[3].eq_ignore_ascii_case("table");
                w[3] = if table { "TABLE" } else { "VALUE" };
                // A direct current probe has the exact same MNA row as a
                // unity-gain H/F. Retain the user-facing E/G branch name.
                if !table
                    && let Some(probe) = head[prefix.len() + 1..].strip_suffix('}')
                    && let [op, "(", source, ")"] = tokens(probe.trim()).as_slice()
                    && op.eq_ignore_ascii_case("i")
                    && source.starts_with(['V', 'v'])
                {
                    w.extend(["I", "(", *source, ")"]);
                    return Ok(Self {
                        number,
                        words: w,
                        expr: vec![],
                        assignments: Parameters::default(),
                        behavioral: None,
                    });
                }
                let template = super::behavioral::Template::parse(&head[prefix.len()..], table)?;
                return Ok(Self {
                    number,
                    words: w,
                    expr: vec![],
                    assignments: Parameters::default(),
                    behavioral: Some(template),
                });
            }
        }
        let mut assignments = Parameters::default();
        if let Some(tail) = tail
            && !(tail.is_empty() && field.starts_with(['X', 'x']))
        {
            assignments.add(tail, number, true)?;
        }
        let mut words = Vec::new();
        let mut expr = Vec::new();
        let mut rest = head;
        while let Some(i) = rest.find(['{', '}']) {
            if rest.as_bytes()[i] == b'}' {
                return Err("unexpected '}' in parameter expression".into());
            }
            let before = &rest[..i];
            if !before.ends_with(|c: char| c.is_whitespace() || "(,=".contains(c)) {
                return Err("an expression must occupy a complete numeric field".into());
            }
            words.extend(tokens(before.trim()));
            let mut depth = 0;
            let n = rest[i..]
                .char_indices()
                .find_map(|(offset, ch)| {
                    if ch == '{' {
                        depth += 1;
                    }
                    if ch == '}' {
                        depth -= 1;
                    }
                    (depth == 0).then_some(i + offset)
                })
                .ok_or("missing '}' in parameter expression")?;
            let tail = &rest[n + 1..];
            if !tail.is_empty()
                && !tail.starts_with(|c: char| c.is_whitespace() || "),".contains(c))
            {
                return Err("an expression must occupy a complete numeric field".into());
            }
            expr.push((words.len(), Expression::parse(&rest[i + 1..n])?));
            words.push(&rest[i..=n]);
            rest = tail;
        }
        words.extend(tokens(rest.trim()));
        if words.is_empty() {
            return Err("missing statement".into());
        }
        if field.starts_with(['E', 'e', 'G', 'g'])
            && let [_, _, _, keyword, "(", "2", ")", rest @ ..] = words.as_slice()
            && keyword.eq_ignore_ascii_case("poly")
        {
            let (pins, coeff) = match rest {
                ["(", a, ",", b, ")", "(", c, ",", d, ")", coeff @ ..]
                | [a, b, c, d, coeff @ ..] => ([*a, *b, *c, *d], coeff),
                _ => return Err("POLY(2) requires two input pairs".into()),
            };
            let template = super::behavioral::Template::poly2(pins, coeff)?;
            words.truncate(4);
            words[3] = "VALUE";
            return Ok(Self {
                number,
                words,
                expr: vec![],
                assignments,
                behavioral: Some(template),
            });
        }
        let line = Self {
            number,
            words,
            expr,
            assignments,
            behavioral: None,
        };
        for &(index, _) in &line.expr {
            if !line.numeric(index) {
                return Err("parameter expressions require a numeric value position".into());
            }
        }
        Ok(line)
    }

    fn numeric(&self, index: usize) -> bool {
        let assigned = index > 0 && self.words[index - 1] == "=";
        match self.prefix() {
            b'v' | b'i' => index >= 3,
            b'r' | b'l' | b'c' => index == 3 || (index > 4 && assigned),
            b'm' | b't' => index > 5 && assigned,
            b'f' | b'h' => index == 4,
            b'e' | b'g' => index == 5,
            b'.' => match self.words[0].to_ascii_lowercase().as_str() {
                ".model" => index > 3 && assigned,
                ".dc" | ".ac" => index >= 2,
                ".ic" => index == 5 || (index == 6 && assigned),
                ".temp" | ".tran" => index >= 1,
                ".noise" => self
                    .words
                    .iter()
                    .position(|s| *s == ")")
                    .is_some_and(|i| index >= i + 3),
                _ => false,
            },
            _ => false,
        }
    }

    pub(super) fn rendered<'s>(
        &'s self,
        frame: &Frame<'_>,
        budget: &mut Budget,
        storage: &'s mut Vec<String>,
    ) -> Res<Cow<'s, [&'s str]>> {
        if self.expr.is_empty() {
            return Ok(Cow::Borrowed(&self.words));
        }
        let mut words = self.words.clone();
        for (_, expr) in &self.expr {
            let value = frame.eval(expr, budget).map_err(|e| self.error(e))?;
            // Avoid expanding a subnormal into hundreds of zeroes. Positive
            // integral AC point counts must stay readable as integers.
            storage.push(if value == 0. || (1e-6..1e16).contains(&value.abs()) {
                value.to_string()
            } else {
                format!("{value:e}")
            });
        }
        for ((index, _), s) in self.expr.iter().zip(storage.iter()) {
            words[*index] = s;
        }
        Ok(Cow::Owned(words))
    }
}
