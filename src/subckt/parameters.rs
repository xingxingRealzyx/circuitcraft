//! A declaration belongs to the top level or a single definition. An X
//! assignment is evaluated in its caller, then installed as a numeric override.
use super::{
    Res,
    expression::{Expression, valid_name},
};
use std::collections::{BTreeMap, HashMap, HashSet};

pub(super) type Values = HashMap<String, f64>;
const MAX_PARAMETERS: usize = 128;
const MAX_DEPENDENCIES: usize = 32;

pub(super) struct Budget(usize);

impl Default for Budget {
    fn default() -> Self {
        Self(1_000_000)
    }
}

impl Budget {
    fn charge(&mut self, n: usize) -> Res<()> {
        self.0 = self
            .0
            .checked_sub(n)
            .ok_or("parameter expansion exceeds 1000000 terms")?;
        Ok(())
    }
}

pub(super) struct Frame<'a> {
    pub globals: &'a Values,
    pub locals: &'a Values,
}

impl Frame<'_> {
    pub fn eval(&self, value: &Expression, budget: &mut Budget) -> Res<f64> {
        budget.charge(value.cost())?;
        value.eval(|name| {
            self.locals
                .get(name)
                .copied()
                .map_or_else(|| global(self.globals, name), Ok)
        })
    }
}

fn global(values: &Values, name: &str) -> Res<f64> {
    if name == "pi" {
        return Ok(std::f64::consts::PI);
    }
    values
        .get(name)
        .copied()
        .ok_or_else(|| format!("unknown parameter {name}"))
}

struct Binding {
    expression: Expression,
    line: usize,
    overridable: bool,
}

#[derive(Default)]
pub(super) struct Parameters(BTreeMap<String, Binding>);

impl Parameters {
    pub fn add(&mut self, mut text: &str, line: usize, overridable: bool) -> Res<()> {
        loop {
            let (left, right) = text
                .split_once('=')
                .ok_or("expected parameter assignment")?;
            let left = left.trim();
            if !valid_name(left) || left.eq_ignore_ascii_case("pi") {
                return Err(format!("invalid or reserved parameter name {left}"));
            }
            let key = left.to_ascii_lowercase();
            if self.0.len() >= MAX_PARAMETERS {
                return Err("more than 128 parameters in one scope".into());
            }
            if self.0.contains_key(&key) {
                return Err(format!("duplicate parameter {key}"));
            }
            let (expr, rest) = assignment_value(right.trim_start())?;
            let expression = Expression::parse(expr)?;
            self.0.insert(
                key,
                Binding {
                    expression,
                    line,
                    overridable,
                },
            );
            if rest.is_empty() {
                return Ok(());
            }
            text = rest;
        }
    }

    pub fn overrides(&self, target: &Self, caller: &Frame<'_>, budget: &mut Budget) -> Res<Values> {
        let mut values = Values::new();
        for (key, v) in &self.0 {
            if !target.0.get(key).is_some_and(|decl| decl.overridable) {
                return Err(format!("unknown or private parameter {key}"));
            }
            values.insert(key.clone(), caller.eval(&v.expression, budget)?);
        }
        Ok(values)
    }

    pub fn resolve(
        &self,
        globals: &Values,
        mut overrides: Values,
        budget: &mut Budget,
    ) -> Res<Values> {
        let mut active = HashSet::new();
        for key in self.0.keys() {
            self.lookup(key, globals, &mut overrides, &mut active, budget)?;
        }
        Ok(overrides)
    }

    fn lookup(
        &self,
        key: &str,
        globals: &Values,
        values: &mut Values,
        active: &mut HashSet<String>,
        budget: &mut Budget,
    ) -> Res<f64> {
        if let Some(v) = values.get(key) {
            return Ok(*v);
        }
        let Some(binding) = self.0.get(key) else {
            return global(globals, key);
        };
        if !active.insert(key.to_owned()) {
            return Err(format!("cyclic parameter reference {key}"));
        }
        if active.len() > MAX_DEPENDENCIES {
            return Err("parameter dependencies exceed 32 levels".into());
        }
        budget.charge(binding.expression.cost())?;
        let v = binding
            .expression
            .eval(|name| self.lookup(name, globals, values, active, budget))
            .map_err(|e| format!("line {}: parameter {key}: {e}", binding.line))?;
        active.remove(key);
        values.insert(key.to_owned(), v);
        Ok(v)
    }
}

// Groups may contain spaces and function arguments. Outside a group, a comma
// or the next 'name =' starts a new assignment. '==' remains a comparison.
fn assignment_value(text: &str) -> Res<(&str, &str)> {
    let mut depth = 0usize;
    let mut prev_ws = false;
    for (i, ch) in text.char_indices() {
        match ch {
            '(' | '{' => depth += 1,
            ')' | '}' => depth = depth.saturating_sub(1),
            ',' if depth == 0 => {
                let rest = text[i + 1..].trim_start();
                if rest.is_empty() {
                    return Err("trailing comma in parameter list".into());
                }
                return Ok((&text[..i], rest));
            }
            _ if depth == 0 && prev_ws && !ch.is_whitespace() => {
                let tail = &text[i..];
                let n = tail
                    .bytes()
                    .take_while(|b| b.is_ascii_alphanumeric() || *b == b'_')
                    .count();
                let op = tail[n..].trim_start();
                if n != 0 && op.starts_with('=') && !op.starts_with("==") {
                    return Ok((&text[..i], tail));
                }
            }
            _ => {}
        }
        prev_ws = ch.is_whitespace();
    }
    Ok((text, ""))
}

// Only X and .subckt have an optional assignment tail. A bare first assignment
// is accepted as well as PARAMS:, including PARAMS:key=... without whitespace.
pub(super) fn split_header(text: &str) -> (&str, Option<&str>) {
    let mut rest = text;
    let mut last = 0;
    for word in text.split_whitespace() {
        rest = rest.trim_start();
        let index = text.len() - rest.len();
        if word
            .get(..7)
            .is_some_and(|s| s.eq_ignore_ascii_case("params:"))
        {
            let tail = text[index + 7..].trim();
            // Some exported X statements repeat the marker before the
            // first assignment. Never discard text inside an assignment.
            let tail = if text.trim_start().starts_with(['X', 'x'])
                && tail
                    .get(..7)
                    .is_some_and(|s| s.eq_ignore_ascii_case("params:"))
                && tail[7..].starts_with(char::is_whitespace)
            {
                tail[7..].trim_start()
            } else {
                tail
            };
            return (text[..index].trim_end(), Some(tail));
        }
        if word.contains('=') {
            let offset = if word.starts_with('=') { last } else { index };
            return (text[..offset].trim_end(), Some(text[offset..].trim()));
        }
        last = index;
        rest = &rest[word.len()..];
    }
    (text, None)
}
