//! Memoryless E/G expressions. The arena is in postorder and each
//! operand has exactly one parent. Only the selected IF arm is evaluated.
use crate::parser::{identifier, number};
use num_complex::Complex64;

const MAX_TERMS: usize = 256;
const MAX_DEPTH: usize = 32;
const MAX_BYTES: usize = 16 * 1024;

type Res<T> = Result<T, String>;
type Id = usize;
type Gradient = Vec<(usize, f64)>;

#[derive(Debug, Clone, Copy)]
enum Op {
    Add,
    Sub,
    Mul,
    Div,
    Pow,
    Min,
    Max,
    Lt,
    Le,
    Gt,
    Ge,
    Eq,
    Ne,
    And,
    Or,
    Xor,
}

#[derive(Debug, Clone, Copy)]
enum Term {
    Literal(f64),
    Voltage(usize),
    Current(usize), // element index, including forward references
    Neg(Id),
    Abs(Id),
    Exp(Id),
    Binary(Op, Id, Id),
    If(Id, Id, Id),
    Limit(Id, Id, Id),
}

#[derive(Debug, Clone)]
pub(crate) struct Expr {
    terms: Vec<Term>,
    table: Vec<(f64, f64)>,
}

struct Parser<'a, F, G> {
    rest: &'a str,
    node: F,
    source: G,
    terms: Vec<Term>,
}

/// Bind each voltage and current probe during parsing, including probes in inactive arms.
/// Numeric parameters must already have been expanded by the caller.
pub(crate) fn parse(
    raw: &str,
    table: bool,
    node: impl FnMut(&str) -> Res<usize>,
    source: impl FnMut(&str) -> Res<usize>,
) -> Res<Expr> {
    if raw.len() > MAX_BYTES || !raw.is_ascii() {
        return Err("VALUE needs at most 16384 ASCII bytes".into());
    }
    let mut p = Parser {
        rest: raw.trim(),
        node,
        source,
        terms: Vec::new(),
    };
    p.take("=");
    p.need("{")?;
    p.expr(1, 0)?;
    p.need("}")?;
    let table = if table {
        points(p.rest)?
    } else if !p.rest.is_empty() {
        return Err("unexpected text after VALUE expression".into());
    } else {
        Vec::new()
    };
    Ok(Expr {
        terms: p.terms,
        table,
    })
}

// A TABLE is an outer transfer function. The input may be any supported
// expression. Keep the points out of the expression arena so its size and
// derivative work don't grow with the number of intervals.
fn points(raw: &str) -> Res<Vec<(f64, f64)>> {
    let tokens = crate::parser::tokens(raw);
    let mut args = tokens.strip_prefix(&["="]).unwrap_or(&tokens);
    if args.starts_with(&["(", "("]) {
        args = args[1..]
            .strip_suffix(&[")"])
            .ok_or("missing ')' after TABLE")?;
    }
    let mut points: Vec<(f64, f64)> = Vec::new();
    // A single parenthesis group may contain a flat comma-separated
    // x,y,x,y,... list. Otherwise require a complete group for every pair.
    let flat = args.len() > 5
        && args.starts_with(&["("])
        && args.ends_with(&[")"])
        && !args[1..args.len() - 1]
            .iter()
            .any(|v| matches!(*v, "(" | ")"));
    if flat {
        args = &args[1..args.len() - 1];
    }
    loop {
        let (x, y, rest) = match (flat, args) {
            (false, ["(", x, ",", y, ")", rest @ ..] | ["(", x, y, ")", rest @ ..]) => (x, y, rest),
            (true, [x, ",", y]) => (x, y, &[][..]),
            (true, [x, ",", y, ",", rest @ ..]) if !rest.is_empty() => (x, y, rest),
            _ => return Err("expected TABLE (x,y) pairs".into()),
        };
        let (x, y) = (number(x)?, number(y)?);
        if let Some(&(a, b)) = points.last() {
            let width = x - a;
            if width <= 0. || !width.is_finite() || !((y - b) / width).is_finite() {
                return Err("TABLE requires increasing inputs and finite slopes".into());
            }
        }
        points.push((x, y));
        if rest.is_empty() {
            return Ok(points);
        }
        args = if flat {
            rest
        } else {
            rest.strip_prefix(&[","]).unwrap_or(rest)
        };
    }
}

fn transfer(table: &[(f64, f64)], x: f64) -> (f64, f64) {
    if table.is_empty() {
        return (x, 1.);
    }
    if x <= table[0].0 {
        return (table[0].1, 0.);
    }
    let i = table.partition_point(|&(t, _)| t <= x);
    let (a, b) = table[i - 1];
    if i == table.len() {
        return (b, 0.);
    }
    let (c, d) = table[i];
    let slope = (d - b) / (c - a);
    (b + (x - a) * slope, slope)
}

impl<'a, F: FnMut(&str) -> Res<usize>, G: FnMut(&str) -> Res<usize>> Parser<'a, F, G> {
    fn take(&mut self, token: &str) -> bool {
        if let Some(s) = self.rest.strip_prefix(token) {
            self.rest = s.trim_start();
            true
        } else {
            false
        }
    }

    fn need(&mut self, token: &str) -> Res<()> {
        if self.take(token) {
            Ok(())
        } else {
            Err(format!("expected '{token}' in VALUE expression"))
        }
    }

    fn push(&mut self, term: Term) -> Res<Id> {
        if self.terms.len() >= MAX_TERMS {
            return Err("VALUE expression exceeds term budget".into());
        }
        let id = self.terms.len();
        self.terms.push(term);
        Ok(id)
    }

    fn word(&mut self, len: usize) -> &'a str {
        let (word, tail) = self.rest.split_at(len);
        self.rest = tail.trim_start();
        word
    }

    // Numeric suffixes use the flat deck parser, with optional V or A units.
    fn literal(&mut self) -> Res<Id> {
        let mut it = self.rest.bytes().peekable();
        while it.next_if(|c| c.is_ascii_digit() || *c == b'.').is_some() {}
        if it.next_if(|c| matches!(c, b'e' | b'E')).is_some() {
            it.next_if(|c| matches!(c, b'+' | b'-'));
            while it.next_if(u8::is_ascii_digit).is_some() {}
        }
        while it.next_if(u8::is_ascii_alphabetic).is_some() {}
        let s = self.word(self.rest.len() - it.len());
        let value = number(s.strip_suffix(['v', 'V', 'a', 'A']).unwrap_or(s))?;
        self.push(Term::Literal(value))
    }

    fn probe_name(&mut self) -> Res<&'a str> {
        let len = self
            .rest
            .find(|c: char| c.is_ascii_whitespace() || matches!(c, ',' | ')'))
            .unwrap_or(self.rest.len());
        let name = self.word(len);
        if !identifier(name) || name.len() > 1024 {
            return Err("invalid VALUE probe name".into());
        }
        Ok(name)
    }

    fn voltage(&mut self) -> Res<Id> {
        let name = self.probe_name()?;
        let id = if name == "0" { 0 } else { (self.node)(name)? };
        self.push(Term::Voltage(id))
    }

    fn function(&mut self, depth: usize) -> Res<Id> {
        let len = self
            .rest
            .bytes()
            .take_while(u8::is_ascii_alphabetic)
            .count();
        let name = self.word(len).to_ascii_lowercase();
        self.need("(")?;
        if name == "i" {
            let source = self.probe_name()?;
            self.need(")")?;
            if !source.starts_with(['v', 'V']) {
                return Err("I(...) requires an independent voltage source".into());
            }
            let index = (self.source)(source)?;
            return self.push(Term::Current(index));
        }
        if name == "v" {
            let a = self.voltage()?;
            let v = if self.take(",") {
                let b = self.voltage()?;
                self.push(Term::Binary(Op::Sub, a, b))?
            } else {
                a
            };
            self.need(")")?;
            return Ok(v);
        }
        if name == "abs" || name == "exp" {
            let k = self.expr(1, depth + 1)?;
            self.need(")")?;
            return self.push(if name == "abs" {
                Term::Abs(k)
            } else {
                Term::Exp(k)
            });
        }
        if !matches!(name.as_str(), "if" | "limit" | "min" | "max") {
            return Err(format!("unsupported VALUE function '{name}'"));
        }
        let a = self.expr(1, depth + 1)?;
        self.need(",")?;
        let b = self.expr(1, depth + 1)?;
        let term = match name.as_str() {
            "min" => Term::Binary(Op::Min, a, b),
            "max" => Term::Binary(Op::Max, a, b),
            _ => {
                self.need(",")?;
                let c = self.expr(1, depth + 1)?;
                if name == "if" {
                    Term::If(a, b, c)
                } else {
                    Term::Limit(a, b, c)
                }
            }
        };
        self.need(")")?;
        self.push(term)
    }

    fn expr(&mut self, min_prec: u8, depth: usize) -> Res<Id> {
        if depth > MAX_DEPTH {
            return Err("VALUE expression nesting exceeds 32".into());
        }
        let mut lhs = match self.rest.as_bytes().first().copied() {
            Some(b'+' | b'-') => {
                let neg = self.word(1) == "-";
                let arg = self.expr(8, depth + 1)?;
                if neg { self.push(Term::Neg(arg))? } else { arg }
            }
            Some(b'(' | b'{') => {
                let close = if self.word(1) == "(" { ")" } else { "}" };
                let arg = self.expr(1, depth + 1)?;
                self.need(close)?;
                arg
            }
            Some(b'0'..=b'9' | b'.') => self.literal()?,
            Some(b'a'..=b'z' | b'A'..=b'Z') => self.function(depth)?,
            _ => return Err("expected VALUE operand".into()),
        };
        while let Some((op, prec, len)) = operator(self.rest) {
            if prec < min_prec {
                break;
            }
            self.word(len);
            // Match static parameter expressions: -x**2 is -(x**2), and
            // exponentiation associates to the right, including x**-2.
            let rhs_prec = if matches!(op, Op::Pow) {
                prec
            } else {
                prec + 1
            };
            let rhs = self.expr(rhs_prec, depth + 1)?;
            lhs = self.push(Term::Binary(op, lhs, rhs))?;
        }
        Ok(lhs)
    }
}

fn operator(s: &str) -> Option<(Op, u8, usize)> {
    use Op::*;
    Some(match s.as_bytes() {
        [b'|', ..] => (Or, 1, 1),
        [b'^', ..] => (Xor, 2, 1),
        [b'&', ..] => (And, 3, 1),
        [b'=', b'=', ..] => (Eq, 4, 2),
        [b'!', b'=', ..] => (Ne, 4, 2),
        [b'>', b'=', ..] => (Ge, 5, 2),
        [b'<', b'=', ..] => (Le, 5, 2),
        [b'>', ..] => (Gt, 5, 1),
        [b'<', ..] => (Lt, 5, 1),
        [b'+', ..] => (Add, 6, 1),
        [b'-', ..] => (Sub, 6, 1),
        [b'*', b'*', ..] => (Pow, 8, 2),
        [b'*', ..] => (Mul, 7, 1),
        [b'/', ..] => (Div, 7, 1),
        _ => return None,
    })
}

fn apply(op: Op, a: f64, b: f64) -> Res<f64> {
    use Op::*;
    Ok(match op {
        Add => a + b,
        Sub => a - b,
        Mul => a * b,
        Div if b == 0. => return Err("division by zero in VALUE expression".into()),
        Div => a / b,
        Pow if a == 0. && b < 0. => return Err("zero to negative power in VALUE expression".into()),
        Pow if a < 0. && b.fract() != 0. => {
            return Err("fractional power of negative base in VALUE expression".into());
        }
        Pow => a.powf(b),
        Min => a.min(b),
        Max => a.max(b),
        Ge => f64::from(a >= b),
        Gt => f64::from(a > b),
        Le => f64::from(a <= b),
        Lt => f64::from(a < b),
        Eq => f64::from(a == b),
        Ne => f64::from(a != b),
        And => f64::from(a != 0. && b != 0.),
        Or => f64::from(a != 0. || b != 0.),
        Xor => f64::from((a != 0.) ^ (b != 0.)),
    })
}

fn limit(v: &[f64], x: Id, a: Id, b: Id) -> Id {
    let (low, high) = if v[a] <= v[b] { (a, b) } else { (b, a) };
    if v[x] <= v[low] {
        low
    } else if v[x] >= v[high] {
        high
    } else {
        x
    }
}

impl Expr {
    /// Reconstruct a scalar from public probes for the constitutive audit.
    /// No solver branch map, Newton state or Jacobian is used. An unselected
    /// IF arm may contain a private probe or an expression outside its domain.
    pub(crate) fn observed(
        &self,
        voltage: impl Fn(usize) -> Option<f64>,
        current: impl Fn(usize) -> Option<f64>,
    ) -> Option<f64> {
        fn scalar(
            terms: &[Term],
            k: Id,
            voltage: &impl Fn(usize) -> Option<f64>,
            current: &impl Fn(usize) -> Option<f64>,
        ) -> Option<f64> {
            let read = |i| scalar(terms, i, voltage, current);
            let y = match terms[k] {
                Term::Literal(x) => x,
                Term::Voltage(i) => voltage(i)?,
                Term::Current(i) => current(i)?,
                Term::Neg(i) => -read(i)?,
                Term::Abs(i) => read(i)?.abs(),
                Term::Exp(i) => read(i)?.exp(),
                Term::If(test, a, b) => read(if read(test)? != 0. { a } else { b })?,
                Term::Limit(i, a, b) => {
                    let (x, l, h) = (read(i)?, read(a)?, read(b)?);
                    x.clamp(l.min(h), l.max(h))
                }
                Term::Binary(Op::Sub, a, b) => match (terms[a], terms[b]) {
                    (Term::Exp(i), Term::Literal(1.)) => read(i)?.exp_m1(),
                    (Term::Literal(1.), Term::Exp(i)) => -read(i)?.exp_m1(),
                    _ => read(a)? - read(b)?,
                },
                Term::Binary(op, a, b) => apply(op, read(a)?, read(b)?).ok()?,
            };
            y.is_finite().then_some(y)
        }
        let x = scalar(&self.terms, self.terms.len() - 1, &voltage, &current)?;
        let value = transfer(&self.table, x).0;
        value.is_finite().then_some(value)
    }

    /// Only a direct V(p,n) or V(p)-V(n) probe (V(p) with grounded n)
    /// defines an I-V table in the branch's own reference direction.
    pub(crate) fn voltage_table(&self, p: usize, n: usize) -> Option<&[(f64, f64)]> {
        if self.table.len() < 2 {
            return None;
        }
        match self.terms.as_slice() {
            [Term::Voltage(a)] if *a == p && n == 0 => Some(&self.table),
            [
                Term::Voltage(a),
                Term::Voltage(b),
                Term::Binary(Op::Sub, 0, 1),
            ] if (*a, *b) == (p, n) => Some(&self.table),
            _ => None,
        }
    }

    // At a domain boundary, distinguish fixed parameters from a probe
    // whose value happens to be integral at this Newton iteration.
    fn has_probe(&self, id: Id) -> bool {
        match self.terms[id] {
            Term::Literal(_) | Term::Voltage(0) => false,
            Term::Voltage(_) | Term::Current(_) => true,
            Term::Neg(a) | Term::Abs(a) | Term::Exp(a) => self.has_probe(a),
            Term::Binary(_, a, b) => self.has_probe(a) || self.has_probe(b),
            Term::If(a, b, c) | Term::Limit(a, b, c) => {
                self.has_probe(a) || self.has_probe(b) || self.has_probe(c)
            }
        }
    }

    // Use the solver's own map: a voltage source index is not its MNA
    // unknown number. A two-port, amplifier or internal node can move it.
    pub(crate) fn bind<'a>(&'a self, branches: &'a [usize]) -> Bound<'a> {
        Bound {
            expr: self,
            branches,
        }
    }
}

pub(crate) struct Bound<'a> {
    expr: &'a Expr,
    branches: &'a [usize],
}

impl Bound<'_> {
    // Linear interpolation is valid for differential probes and weighted
    // sums. Track *structural* constants, never infer them from a sample.
    fn affine(&self, id: Id, x: &[Complex64]) -> Option<(f64, bool)> {
        match self.expr.terms[id] {
            Term::Literal(v) => Some((v, true)),
            Term::Voltage(i) => Some((x[i].re, i == 0)),
            Term::Current(i) => Some((x[self.branches[i]].re, false)),
            Term::Neg(i) => self.affine(i, x).map(|(v, c)| (-v, c)),
            Term::Binary(op, i, j) => {
                let (a, ca) = self.affine(i, x)?;
                let (b, cb) = self.affine(j, x)?;
                let v = match op {
                    Op::Add => a + b,
                    Op::Sub => a - b,
                    Op::Mul if ca || cb => a * b,
                    Op::Div if cb && b != 0. => a / b,
                    _ => return None,
                };
                v.is_finite().then_some((v, ca && cb))
            }
            _ => None,
        }
    }

    // Locate simple comparator boundaries without evaluating inactive IF
    // arms. Nested logic and nonlinear tests retain the adaptive LTE check.
    pub(crate) fn crossing(&self, x: &[Complex64], y: &[Complex64], affine: bool) -> Option<f64> {
        let Term::If(test, _, _) = *self.expr.terms.last()? else {
            return None;
        };
        let Term::Binary(Op::Lt | Op::Gt | Op::Ge | Op::Le, l, r) = self.expr.terms[test] else {
            return None;
        };
        // The common threshold case needs no recursion.
        let read = |k: usize, v: &[Complex64]| match self.expr.terms[k] {
            Term::Voltage(i) => Some(v[i].re),
            Term::Current(i) => Some(v[self.branches[i]].re),
            Term::Literal(f) => Some(f),
            _ if affine => self.affine(k, v).map(|z| z.0),
            _ => None,
        };
        let before = read(l, x)? - read(r, x)?;
        let after = read(l, y)? - read(r, y)?;
        if before == after
            || (before != 0.
                && after != 0.
                && before.is_sign_positive() == after.is_sign_positive())
        {
            return None;
        }
        Some(before / (before - after))
    }
    fn value(&self, k: Id, x: &[Complex64], v: &mut [f64]) -> Res<f64> {
        let y = match self.expr.terms[k] {
            Term::Literal(n) => n,
            Term::Voltage(0) => 0.,
            Term::Voltage(i) => x.get(i).ok_or("invalid VALUE voltage index")?.re,
            Term::Current(i) => {
                x.get(self.branches[i])
                    .ok_or("invalid VALUE current index")?
                    .re
            }
            Term::Neg(i) => -self.value(i, x, v)?,
            Term::Exp(i) => self.value(i, x, v)?.exp(),
            Term::Abs(i) => self.value(i, x, v)?.abs(),
            // Around zero, forming EXP(u)-1 via two rounded values
            // loses the signal. Keep the ordinary EXP value in the arena
            // for the reverse pass, and preserve lazy IF evaluation.
            Term::Binary(Op::Sub, a, b) => {
                let left = self.value(a, x, v)?;
                let right = self.value(b, x, v)?;
                match (self.expr.terms[a], self.expr.terms[b]) {
                    (Term::Exp(i), Term::Literal(1.)) => v[i].exp_m1(),
                    (Term::Literal(1.), Term::Exp(i)) => -v[i].exp_m1(),
                    _ => left - right,
                }
            }
            Term::Binary(op, a, b) => apply(op, self.value(a, x, v)?, self.value(b, x, v)?)?,
            Term::If(test, a, b) => {
                let selected = if self.value(test, x, v)? != 0. { a } else { b };
                self.value(selected, x, v)?
            }
            Term::Limit(i, a, b) => {
                for j in [i, a, b] {
                    self.value(j, x, v)?;
                }
                v[limit(v, i, a, b)]
            }
        };
        if !y.is_finite() {
            return Err("non-finite VALUE result".into());
        }
        v[k] = y;
        Ok(y)
    }

    /// Return the real bias value and its sparse Jacobian row. Thresholds
    /// have zero derivative. IF differentiates its selected arm only.
    pub(crate) fn eval(&self, x: &[Complex64]) -> Res<(f64, Gradient)> {
        use Op::*;
        let mut v = [0.; MAX_TERMS];
        let mut adj = [0.; MAX_TERMS];
        let mut gradient = Vec::new();
        let root = self.expr.terms.len() - 1;
        let (value, slope) = transfer(&self.expr.table, self.value(root, x, &mut v)?);
        if !value.is_finite() {
            return Err("non-finite TABLE result".into());
        }
        adj[root] = slope;
        for (i, &term) in self.expr.terms.iter().enumerate().rev() {
            let d: f64 = adj[i];
            if d == 0. {
                continue;
            }
            if !d.is_finite() {
                return Err("non-finite VALUE derivative".into());
            }
            match term {
                Term::Literal(_) | Term::Voltage(0) => {}
                Term::Voltage(node) => gradient.push((node, d)),
                Term::Current(i) => gradient.push((self.branches[i], d)),
                Term::Neg(k) => adj[k] = -d,
                Term::Exp(k) => adj[k] = d * v[i],
                Term::Abs(k) => adj[k] = if v[k] == 0. { 0. } else { d * v[k].signum() },
                Term::If(test, a, b) => adj[if v[test] != 0. { a } else { b }] = d,
                Term::Limit(k, a, b) => adj[limit(&v, k, a, b)] = d,
                Term::Binary(op, a, b) => match op {
                    Add => {
                        adj[a] = d;
                        adj[b] = d;
                    }
                    Sub => {
                        adj[a] = d;
                        adj[b] = -d;
                    }
                    Mul => {
                        adj[a] = d * v[b];
                        adj[b] = d * v[a];
                    }
                    Div => {
                        adj[a] = d / v[b];
                        adj[b] = -adj[a] * v[i];
                    }
                    Pow => {
                        let (base, exponent) = (v[a], v[b]);
                        if base > 0. && self.expr.has_probe(b) {
                            adj[b] = d * (v[i] * base.ln());
                        } else if base < 0. && self.expr.has_probe(b) {
                            return Err("negative VALUE base requires a fixed exponent".into());
                        }
                        // Never form 0 * 0**-1 or log(0). At zero the
                        // constant and linear cases have slopes 0 and 1.
                        adj[a] = if exponent == 0. || !self.expr.has_probe(a) {
                            0.
                        } else if base == 0. {
                            if exponent < 1. {
                                return Err("singular VALUE power derivative at zero".into());
                            }
                            if exponent == 1. { d } else { 0. }
                        } else if v[i].abs() < f64::MIN_POSITIVE {
                            // A tiny x**2 can round to zero while its slope
                            // 2*x still contributes to the Newton matrix.
                            d * (exponent * base.powf(exponent - 1.))
                        } else {
                            d * (exponent * (v[i] / base))
                        };
                    }
                    Min => adj[if v[a] <= v[b] { a } else { b }] = d,
                    Max => adj[if v[a] >= v[b] { a } else { b }] = d,
                    Lt | Le | Gt | Ge | Eq | Ne | And | Or | Xor => {}
                },
            }
        }
        // Repeated voltage/current probes may refer to the same MNA unknown.
        gradient.sort_unstable_by_key(|&(node, _)| node);
        let mut j = 0;
        for i in 0..gradient.len() {
            if j > 0 && gradient[j - 1].0 == gradient[i].0 {
                gradient[j - 1].1 += gradient[i].1;
                if !gradient[j - 1].1.is_finite() {
                    return Err("VALUE gradient overflow".into());
                }
            } else {
                gradient[j] = gradient[i];
                j += 1;
            }
        }
        gradient.truncate(j);
        gradient.retain(|&(_, d)| d != 0.);
        Ok((value, gradient))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn expression(raw: &str) -> Res<Expr> {
        parse(
            raw,
            false,
            |s| match s {
                "x" => Ok(1),
                "y" => Ok(2),
                _ => Err("unknown probe".into()),
            },
            |s| match s {
                "Vsense" => Ok(0),
                _ => Err("unknown sensing voltage source".into()),
            },
        )
    }
    fn point(x: f64, y: f64) -> [Complex64; 3] {
        [Complex64::from(99.), Complex64::from(x), Complex64::from(y)]
    }

    #[test]
    fn small_exponential_differences_preserve_the_signal_and_derivative() {
        for (text, sign) in [("{EXP(V(x))-1}", 1.), ("{1-EXP(V(x))}", -1.)] {
            let e = expression(text).unwrap();
            let e = e.bind(&[]);
            for v in [1e-20_f64, -1e-20, 0.125] {
                let (value, gradient) = e.eval(&point(v, 0.)).unwrap();
                assert_eq!(value, sign * v.exp_m1());
                assert_eq!(gradient, vec![(1, sign * v.exp())]);
            }
        }
    }

    #[test]
    fn reverse_derivatives_match_central_differences() {
        let e = expression(
            "{IF(V(x)>0, (V(x,y)*V(y,x)-V(x))/(V(x)+3),-V(x)*V(y))+LIMIT(V(y),-V(x),V(x))}",
        )
        .unwrap();
        let e = e.bind(&[]);
        for (x, y) in [(1.5, 0.5), (3., 4.), (-1., 2.), (-2.5, -4.), (1., -2.)] {
            let bias = point(x, y);
            let (_, grad) = e.eval(&bias).unwrap();
            for k in 1..=2 {
                let mut hi = bias;
                let mut lo = bias;
                hi[k].re += 1e-6;
                lo[k].re -= 1e-6;
                let fd = (e.eval(&hi).unwrap().0 - e.eval(&lo).unwrap().0) / 2e-6;
                let ad = grad.iter().find(|g| g.0 == k).map_or(0., |g| g.1);
                assert!(
                    (ad - fd).abs() < 1e-8,
                    "bias {bias:?}, node {k}, derivative {ad} vs {fd}"
                );
            }
        }
    }

    #[test]
    fn current_probe_derivatives_and_gear_crossings_use_branch_slots() {
        // Element zero is a voltage source. Its unknown is slot two,
        // independent of node one and of the (ignored) ground slot.
        let expr = expression("{I(Vsense)**2 - I(Vsense)*V(x) + 2**I(Vsense)}").unwrap();
        let bound = expr.bind(&[2]);
        let bias = point(2., -0.5);
        let (_, gradient) = bound.eval(&bias).unwrap();
        assert_eq!(gradient.len(), 2);
        for (slot, derivative) in gradient {
            let mut hi = bias;
            let mut lo = bias;
            hi[slot].re += 1e-6;
            lo[slot].re -= 1e-6;
            let diff = (bound.eval(&hi).unwrap().0 - bound.eval(&lo).unwrap().0) / 2e-6;
            assert!((diff - derivative).abs() < 1e-8);
        }
        for (test, affine) in [("I(Vsense)>0.5", false), ("2*I(Vsense)>V(x)", true)] {
            let expr = expression(&format!("{{IF({test},1,0)}}")).unwrap();
            let crossing = expr
                .bind(&[2])
                .crossing(&point(1., 0.), &point(1., 2.), affine);
            assert_eq!(crossing, Some(0.25));
        }
    }

    #[test]
    fn power_preserves_representable_slope_even_when_value_underflows() {
        let square = expression("{V(x)**2}").unwrap();
        for x in [1e-200, -1e-200] {
            assert_eq!(
                square.bind(&[]).eval(&point(x, 0.)).unwrap(),
                (0., vec![(1, 2. * x)])
            );
        }
    }

    #[test]
    fn precedence_units_and_boolean_xor() {
        let bias = point(2., 3.);
        for (s, v) in [
            ("={(-.2e+1 + +3)*6V+2mA*1k}", 8.),
            ("{1 | 1 ^ 1 & 1}", 1.),
            ("{2 ^ 3}", 0.),
            ("{2 ^ 0}", 1.),
            (
                "{V(x)<V(y) & V(y)>=V(x) & V(x)<=2 & (1!=0) & (0==V(0))}",
                1.,
            ),
            ("{V(x)-V(x)+V(0)}", 0.),
            ("{IF(1,IF(0,1/0,10-4-2),1/0)}", 4.),
        ] {
            assert_eq!(
                expression(s).unwrap().bind(&[]).eval(&bias).unwrap(),
                (v, vec![]),
                "{s}"
            );
        }
    }

    #[test]
    fn boundary_conventions_select_derivative_from_the_chosen_operand() {
        let bias = point(2., 2.);
        for (s, g) in [
            ("{min(V(x),V(y))}", vec![(1, 1.)]),
            ("{MAX(V(y),V(x))}", vec![(2, 1.)]),
            ("{LIMIT(V(x),0,V(y))}", vec![(2, 1.)]),
            ("{LIMIT(V(y),2,-5)}", vec![]),
            ("{IF(V(x)>V(y),V(x),V(y))}", vec![(2, 1.)]),
        ] {
            assert_eq!(
                expression(s).unwrap().bind(&[]).eval(&bias).unwrap(),
                (2., g),
                "{s}"
            );
        }
    }

    #[test]
    fn rejects_malformed_input_invalid_operands_and_excess_work() {
        for raw in [
            "",
            "1",
            "{}",
            "{V()}",
            "{V(x,)}",
            "{V(x + y)}",
            "{IF(1,2,V(z))}",
            "{IF(0,1)}",
            "{3e+}",
            "{1Mhz}",
            "{V(α)}",
            "{V(x)} junk",
        ] {
            assert!(expression(raw).is_err(), "{raw}");
        }
        assert!(expression(&format!("{{{}1}}", "+".repeat(33))).is_err());
        assert!(expression(&format!("{{{}1}}", "1+".repeat(128))).is_err());
        assert!(expression(&format!("{{1{}}}", " ".repeat(MAX_BYTES))).is_err());
        let bounded = expression(&format!("{{{}1}}", "1+".repeat(127))).unwrap();
        assert_eq!(bounded.bind(&[]).eval(&[]).unwrap(), (128., vec![]));
        assert!(expression("{V(x)}").unwrap().bind(&[]).eval(&[]).is_err());
        assert!(
            expression("{V(x)}")
                .unwrap()
                .bind(&[])
                .eval(&point(f64::NAN, 1.))
                .is_err()
        );
        assert!(
            expression("{V(x)*1e308+V(x)*1e308}")
                .unwrap()
                .bind(&[])
                .eval(&point(0., 0.))
                .is_err()
        );
    }
}
