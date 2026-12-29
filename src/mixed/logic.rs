//! Two-state logic. Registers break feedback paths, so only the combinational
//! subgraph must be acyclic. Resolve names and topologically order it once.
use super::{Adc, Gate, Op, Register, Request};
use crate::{C, Circuit};
use std::collections::{BTreeMap, HashMap, VecDeque};

struct Comparator {
    positive: usize,
    negative: usize,
    low: f64,
    high: f64,
}

struct Dff {
    data: usize,
    enable: Option<usize>,
    reset: Option<usize>,
    initial: bool,
}

struct Cell {
    op: Op,
    inputs: Vec<usize>,
    output: usize,
}

pub(super) struct Logic {
    index: HashMap<String, usize>,
    names: Vec<String>,
    bits: Vec<bool>,
    inputs: Vec<Comparator>,
    registers: Vec<Dff>,
    pending: Vec<bool>,
    gates: Vec<Cell>,
    traces: Vec<Vec<bool>>,
}

fn node(c: &Circuit, name: &str) -> Result<usize, String> {
    c.nodes
        .iter()
        .position(|n| n.eq_ignore_ascii_case(name))
        .ok_or_else(|| format!("unknown ADC node {name}"))
}

impl Comparator {
    fn new(input: &Adc, c: &Circuit) -> Result<Self, String> {
        let positive = node(c, &input.node)?;
        let negative = node(c, input.reference.as_deref().unwrap_or("0"))?;
        if positive == negative || input.low_v > input.high_v {
            return Err(format!(
                "ADC {} needs distinct nodes and low_v <= high_v",
                input.name
            ));
        }
        Ok(Self {
            positive,
            negative,
            low: input.low_v,
            high: input.high_v,
        })
    }

    fn sample(&self, x: &[C], previous: bool) -> Result<bool, String> {
        let v = x[self.positive].re - x[self.negative].re;
        if !v.is_finite() {
            return Err("ADC input voltage is not finite".into());
        }
        Ok(if v >= self.high {
            true
        } else if v <= self.low {
            false
        } else {
            previous
        })
    }
}

impl Cell {
    fn sample(&self, bits: &mut [bool]) {
        let mut input = self.inputs.iter().map(|&i| bits[i]);
        bits[self.output] = match self.op {
            Op::Not => !bits[self.inputs[0]],
            Op::And => input.all(|value| value),
            Op::Nand => !input.all(|value| value),
            Op::Or => input.any(|value| value),
            Op::Nor => !input.any(|value| value),
            Op::Xor => input.fold(false, |a, b| a ^ b),
            Op::Xnor => input.fold(true, |a, b| a ^ b),
            Op::Mux => bits[self.inputs[1 + usize::from(bits[self.inputs[0]])]],
        };
    }
}

impl Logic {
    pub(super) fn compile(r: &Request, c: &Circuit) -> Result<Self, String> {
        let mut names = Vec::new();
        let mut index = HashMap::new();
        for name in r
            .inputs
            .iter()
            .map(|a| &a.name)
            .chain(r.registers.iter().map(|f| &f.name))
            .chain(r.gates.iter().map(|g| &g.name))
        {
            if name.len() > 128 || !crate::parser::identifier(name) {
                return Err(format!("invalid digital signal name {name}"));
            }
            if index
                .insert(name.to_ascii_lowercase(), names.len())
                .is_some()
            {
                return Err(format!("duplicate digital signal {name}"));
            }
            names.push(name.clone());
        }
        let mut logic = Self {
            bits: vec![false; names.len()],
            traces: vec![vec![]; names.len()],
            names,
            index,
            inputs: Vec::new(),
            registers: Vec::new(),
            pending: Vec::new(),
            gates: Vec::new(),
        };
        for (n, adc) in r.inputs.iter().enumerate() {
            logic.bits[n] = adc.initial;
            logic.inputs.push(Comparator::new(adc, c)?);
        }
        for register in &r.registers {
            logic.pending.push(register.initial);
            logic.registers.push(logic.register(register)?);
        }
        logic.order(&r.gates)?;
        Ok(logic)
    }

    pub(super) fn resolve(&self, name: &str) -> Result<usize, String> {
        self.index
            .get(&name.to_ascii_lowercase())
            .copied()
            .ok_or_else(|| format!("unknown digital signal {name}"))
    }

    fn register(&self, f: &Register) -> Result<Dff, String> {
        Ok(Dff {
            data: self.resolve(&f.input)?,
            enable: f
                .enable
                .as_deref()
                .map(|name| self.resolve(name))
                .transpose()?,
            reset: f
                .reset
                .as_deref()
                .map(|name| self.resolve(name))
                .transpose()?,
            initial: f.initial,
        })
    }

    fn order(&mut self, gates: &[Gate]) -> Result<(), String> {
        let offset = self.inputs.len() + self.registers.len();
        let mut ready = VecDeque::new();
        let mut waiting = vec![0; gates.len()];
        let mut users = vec![vec![]; gates.len()];
        let mut pins = vec![vec![]; gates.len()];
        for (i, gate) in gates.iter().enumerate() {
            let valid = match gate.op {
                Op::Not => gate.inputs.len() == 1,
                Op::Mux => gate.inputs.len() == 3,
                _ => (2..=16).contains(&gate.inputs.len()),
            };
            if !valid {
                return Err(format!("wrong number of inputs on gate {}", gate.name));
            }
            for name in &gate.inputs {
                let id = self.resolve(name)?;
                pins[i].push(id);
                if id >= offset {
                    users[id - offset].push(i);
                    waiting[i] += 1;
                }
            }
            if waiting[i] == 0 {
                ready.push_back(i);
            }
        }
        while let Some(i) = ready.pop_front() {
            self.gates.push(Cell {
                op: gates[i].op,
                output: offset + i,
                inputs: std::mem::take(&mut pins[i]),
            });
            for &user in &users[i] {
                waiting[user] -= 1;
                if waiting[user] == 0 {
                    ready.push_back(user);
                }
            }
        }
        if let Some(i) = waiting.iter().position(|&count| count > 0) {
            return Err(format!(
                "combinational cycle prevents evaluation of {}",
                gates[i].name
            ));
        }
        Ok(())
    }

    pub(super) fn tick(&mut self, state: &[C]) -> Result<(), String> {
        for (i, adc) in self.inputs.iter().enumerate() {
            self.bits[i] = adc.sample(state, self.bits[i])?;
        }
        let offset = self.inputs.len();
        self.bits[offset..offset + self.pending.len()].copy_from_slice(&self.pending);
        for gate in &self.gates {
            gate.sample(&mut self.bits);
        }
        // Latch all D inputs against the same current state. No Q update may
        // leak into this tick's logic or the input of another register.
        for (next, register) in self.pending.iter_mut().zip(&self.registers) {
            if register.reset.is_some_and(|i| self.bits[i]) {
                *next = register.initial;
            } else if register.enable.is_none_or(|i| self.bits[i]) {
                *next = self.bits[register.data];
            }
        }
        for (trace, bit) in self.traces.iter_mut().zip(&self.bits) {
            trace.push(*bit);
        }
        Ok(())
    }

    pub(super) fn value(&self, id: usize) -> bool {
        self.bits[id]
    }

    pub(super) fn traces(self) -> BTreeMap<String, Vec<bool>> {
        self.names.into_iter().zip(self.traces).collect()
    }
}
