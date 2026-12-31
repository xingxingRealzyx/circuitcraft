//! Compile constant expressions to bounded postfix programs. There is no
//! access to circuit state, files, a scripting engine or a host environment.
use super::Res;
use crate::parser::number;

const MAX_NESTING: usize = 32;
const MAX_TERMS: usize = 256;

pub(super) fn valid_name(name: &str) -> bool {
    name.len() <= 64
        && name
            .as_bytes()
            .first()
            .is_some_and(|c| c.is_ascii_alphabetic() || *c == b'_')
        && name.bytes().all(|c| c.is_ascii_alphanumeric() || c == b'_')
}

#[derive(Debug)]
enum Term {
    Number(f64),
    Name(String),
    Operation(String, usize),
}

#[derive(Debug)]
pub(super) struct Expression(Vec<Term>);

struct Parser<'a> {
    rest: &'a str,
    terms: Vec<Term>,
}

impl Expression {
    pub(super) fn parse(text: &str) -> Res<Self> {
        let mut parser = Parser {
            rest: text,
            terms: vec![],
        };
        parser.expr(0, 0)?;
        if !parser.rest.trim().is_empty() {
            return Err("unexpected text after constant parameter expression".into());
        }
        Ok(Self(parser.terms))
    }

    pub(super) fn cost(&self) -> usize {
        self.0.len()
    }

    pub(super) fn eval(&self, mut lookup: impl FnMut(&str) -> Res<f64>) -> Res<f64> {
        let mut stack = Vec::new();
        for term in &self.0 {
            let v = match term {
                Term::Number(v) => *v,
                Term::Name(k) => lookup(k)?,
                Term::Operation(name, count) => {
                    let start = stack.len() - count;
                    let v = operation(name, &stack[start..])?;
                    stack.truncate(start);
                    v
                }
            };
            if !v.is_finite() {
                return Err("non-finite parameter result".into());
            }
            stack.push(v);
        }
        Ok(stack[0])
    }
}

fn operation(name: &str, args: &[f64]) -> Res<f64> {
    let boolean = |v: bool| if v { 1. } else { 0. };
    let v = match (name, args) {
        ("+", [x]) => *x,
        ("-", [x]) => -*x,
        ("+", [x, y]) => x + y,
        ("-", [x, y]) => x - y,
        ("*", [x, y]) => x * y,
        ("/", [_, 0.]) => return Err("division by zero in parameter expression".into()),
        ("/", [x, y]) => x / y,
        ("**" | "^" | "pow", [x, y]) => x.powf(*y),
        ("abs", [x]) => x.abs(),
        ("sqrt", [x]) => x.sqrt(),
        ("exp", [x]) => x.exp(),
        ("ln" | "log", [x]) => x.ln(),
        ("log10", [x]) => x.log10(),
        ("sin", [x]) => x.sin(),
        ("cos", [x]) => x.cos(),
        ("tan", [x]) => x.tan(),
        ("floor", [x]) => x.floor(),
        ("ceil", [x]) => x.ceil(),
        ("max", [x, y]) => x.max(*y),
        ("min", [x, y]) => x.min(*y),
        ("limit", [x, a, b]) => x.max(a.min(*b)).min(a.max(*b)),
        ("if", [test, a, b]) => {
            if *test != 0. {
                *a
            } else {
                *b
            }
        }
        ("<", [x, y]) => boolean(x < y),
        ("<=", [x, y]) => boolean(x <= y),
        (">", [x, y]) => boolean(x > y),
        (">=", [x, y]) => boolean(x >= y),
        ("==", [x, y]) => boolean(x == y),
        ("!=", [x, y]) => boolean(x != y),
        _ => {
            return Err(format!(
                "unsupported constant function or arity {name}/{}",
                args.len()
            ));
        }
    };
    let nonzero = match (name, args) {
        ("exp", _) => true,
        ("*", [a, b]) => *a != 0. && *b != 0.,
        ("/" | "**" | "^" | "pow", [a, _]) => *a != 0.,
        _ => false,
    };
    if v == 0. && nonzero {
        return Err("parameter result underflow".into());
    }
    Ok(v)
}

impl<'a> Parser<'a> {
    fn push(&mut self, term: Term) -> Res<()> {
        if self.terms.len() >= MAX_TERMS {
            return Err("parameter expression exceeds 256 terms".into());
        }
        self.terms.push(term);
        Ok(())
    }

    fn consume(&mut self, c: char) -> bool {
        self.rest = self.rest.trim_start();
        if let Some(tail) = self.rest.strip_prefix(c) {
            self.rest = tail;
            true
        } else {
            false
        }
    }

    fn close(&mut self, c: char) -> Res<()> {
        if self.consume(c) {
            Ok(())
        } else {
            Err(format!("missing '{c}' in parameter expression"))
        }
    }

    fn expr(&mut self, min: u8, depth: usize) -> Res<()> {
        if depth >= MAX_NESTING {
            return Err("parameter expression nesting exceeds 32 levels".into());
        }
        self.rest = self.rest.trim_start();
        match self.rest.as_bytes().first() {
            Some(b'+' | b'-') => {
                let sign = self.rest[..1].to_owned();
                self.rest = &self.rest[1..];
                self.expr(4, depth + 1)?;
                self.push(Term::Operation(sign, 1))?;
            }
            Some(b'(' | b'{') => {
                let end = if self.consume('(') {
                    ')'
                } else {
                    self.consume('{');
                    '}'
                };
                self.expr(0, depth + 1)?;
                self.close(end)?;
            }
            Some(b'0'..=b'9' | b'.') => self.scalar()?,
            Some(b'a'..=b'z' | b'A'..=b'Z' | b'_') => self.name(depth)?,
            _ => return Err("expected a number, parameter or constant function".into()),
        }
        loop {
            self.rest = self.rest.trim_start();
            let Some(op) = [
                "**", "<=", ">=", "==", "!=", "<", ">", "+", "-", "*", "/", "^",
            ]
            .into_iter()
            .find(|op| self.rest.starts_with(*op)) else {
                break;
            };
            let prec = match op {
                "**" | "^" => 4,
                "*" | "/" => 3,
                "+" | "-" => 2,
                _ => 1,
            };
            if prec < min {
                break;
            }
            self.rest = &self.rest[op.len()..];
            // Power associates right to left and binds tighter than unary minus.
            self.expr(if prec == 4 { prec } else { prec + 1 }, depth + 1)?;
            self.push(Term::Operation(op.to_owned(), 2))?;
        }
        Ok(())
    }

    fn name(&mut self, depth: usize) -> Res<()> {
        let n = self
            .rest
            .bytes()
            .take_while(|c| c.is_ascii_alphanumeric() || *c == b'_')
            .count();
        if n > 64 {
            return Err("parameter name exceeds 64 bytes".into());
        }
        let key = self.rest[..n].to_ascii_lowercase();
        self.rest = &self.rest[n..];
        if !self.consume('(') {
            return self.push(Term::Name(key));
        }
        let mut n = 0;
        loop {
            self.expr(0, depth + 1)?;
            n += 1;
            if !self.consume(',') {
                break;
            }
        }
        self.close(')')?;
        self.push(Term::Operation(key, n))
    }

    fn scalar(&mut self) -> Res<()> {
        let input = self.rest;
        let mut prev = 0;
        let mut n = 0;
        for c in input.bytes() {
            if !(c.is_ascii_alphanumeric()
                || c == b'.'
                || matches!(prev, b'e' | b'E') && matches!(c, b'+' | b'-'))
            {
                break;
            }
            prev = c;
            n += 1;
        }
        self.rest = &input[n..];
        // Model parameters often spell out the capacitance unit (e.g. 22pF).
        // A lone F remains the engineering prefix femto.
        let literal = &input[..n];
        let value = match literal.as_bytes() {
            [
                ..,
                b'f' | b'F' | b'p' | b'P' | b'n' | b'N' | b'u' | b'U' | b'm' | b'M',
                b'f' | b'F',
            ] => &literal[..n - 1],
            _ => literal,
        };
        self.push(Term::Number(number(value)?))
    }
}
