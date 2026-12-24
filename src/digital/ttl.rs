//! Ideal pin functions. Compile the supplied HC truth tables into small
//! lookup tables once, preserving every inter-package carry and byte lane.
use super::pins::{Op, Pins};
use serde::{Deserialize, Serialize};
use std::{collections::BTreeMap, sync::Arc};

#[derive(Deserialize)]
struct Library {
    format: String,
    revision: u32,
    models: BTreeMap<String, Model>,
}
#[derive(Deserialize)]
struct Model {
    operation: String,
    channels: usize,
    table: Vec<u8>,
}

#[derive(Debug, Clone)]
pub struct Chips {
    tables: [u8; 7],
    sums: [u8; 512],
    gates: [[u8; 256]; 3],
    mux: [u8; 512],
    invert: [u8; 16],
    decode: [u8; 16],
    capture: [u8; 256],
    pub(crate) drive: [u8; 4],
}

const MODELS: [(&str, &str, usize, &[u8]); 9] = [
    ("74HC283", "add4", 4, &[0, 1, 1, 2, 1, 2, 2, 3]),
    ("74HC86", "xor", 4, &[0, 1, 1, 0]),
    ("74HC08", "and", 4, &[0, 0, 0, 1]),
    ("74HC32", "or", 4, &[0, 1, 1, 1]),
    (
        "74HC157",
        "mux",
        4,
        &[0, 1, 0, 1, 0, 0, 1, 1, 0, 0, 0, 0, 0, 0, 0, 0],
    ),
    ("74HC04", "not", 6, &[1, 0]),
    (
        "74HC138",
        "decode_n",
        8,
        &[
            254, 253, 251, 247, 239, 223, 191, 127, 255, 255, 255, 255, 255, 255, 255, 255,
        ],
    ),
    ("74HC574", "dff8", 8, &[0, 1, 0, 1, 0, 0, 1, 1]),
    ("74HC245", "transceiver", 8, &[2, 1, 0, 0]),
];

fn bits<F: Fn(usize) -> u8>(width: usize, f: F) -> u8 {
    (0..width).fold(0, |word, i| word | (f(i) << i))
}

impl Chips {
    #[cfg(test)]
    pub(super) fn for_test() -> Self {
        Self::compile(MODELS.map(|m| m.3))
    }
    pub fn load(bytes: &[u8]) -> Result<Self, String> {
        let lib: Library =
            serde_json::from_slice(bytes).map_err(|e| format!("logic library: {e}"))?;
        if lib.format != "craft.digital.logic/1" || lib.revision == 0 {
            return Err("unsupported logic library".into());
        }
        for (name, operation, channels, truth) in MODELS {
            let m = lib
                .models
                .get(name)
                .ok_or_else(|| format!("missing {name}"))?;
            if m.operation != operation || m.channels != channels || m.table != truth {
                return Err(format!("unsupported pin function: {name}"));
            }
        }
        Ok(Self::compile(
            MODELS.map(|(name, ..)| lib.models[name].table.as_slice()),
        ))
    }
    pub(super) fn pin_tables(&self) -> [u8; 7] {
        self.tables
    }
    fn compile(t: [&[u8]; 9]) -> Self {
        let pair = |x: usize, i: usize| ((x >> i) & 1) | (((x >> (i + 4)) & 1) << 1);
        let lut = |id: usize, k: usize| bits(t[id].len().min(8), |i| (t[id][i] >> k) & 1);
        Self {
            tables: [
                lut(0, 0),
                lut(0, 1),
                lut(1, 0),
                lut(2, 0),
                lut(3, 0),
                lut(4, 0),
                lut(5, 0),
            ],
            sums: std::array::from_fn(|x| {
                let mut c = (x >> 8) as u8;
                let mut y = 0;
                for i in 0..4 {
                    let v = t[0][pair(x, i) | ((c as usize) << 2)];
                    y |= (v & 1) << i;
                    c = v >> 1;
                }
                y | c << 4
            }),
            gates: std::array::from_fn(|j| {
                std::array::from_fn(|x| bits(4, |i| t[j + 1][pair(x, i)]))
            }),
            mux: std::array::from_fn(|x| bits(4, |i| t[4][pair(x, i) | ((x >> 8) << 2)])),
            invert: std::array::from_fn(|x| bits(4, |i| t[5][(x >> i) & 1])),
            decode: std::array::from_fn(|i| t[6][i]),
            capture: std::array::from_fn(|x| bits(8, |i| t[7][4 | (((x >> i) & 1) << 1)])),
            drive: std::array::from_fn(|i| t[8][i]),
        }
    }
    #[inline]
    fn combine(&self, a: u32, b: u32, table: &[u8]) -> u32 {
        let mut y = 0;
        for k in 0..8 {
            let n = k * 4;
            let ab = ((a >> n) & 15) | (((b >> n) & 15) << 4);
            y |= (table[ab as usize] as u32) << n;
        }
        y
    }
    #[inline]
    fn adc(&self, a: u32, b: u32, subtract: bool) -> (u32, u32) {
        let mut carry = u32::from(subtract);
        let mut y = 0;
        for k in 0..8 {
            let n = k * 4;
            let rhs = ((b >> n) & 15) as usize;
            let rhs = if subtract {
                self.invert[rhs] as usize
            } else {
                rhs
            };
            let idx = ((a >> n) & 15) as usize | (rhs << 4) | ((carry as usize) << 8);
            let part = self.sums[idx] as u32;
            carry = part >> 4;
            y |= (part & 15) << n;
        }
        (y, carry)
    }
    #[inline]
    fn capture(&self, v: u32) -> u32 {
        u32::from_le_bytes(v.to_le_bytes().map(|b| self.capture[b as usize]))
    }
    #[inline]
    pub(super) fn decoder(&self, a: u8, off: u8) -> u8 {
        self.decode[(a | (off << 3)) as usize]
    }
    fn address(&self, i: usize) -> usize {
        // Two high address bits select one of four banks. Its active-low
        // output enables the corresponding 3-to-8 decoder.
        let bank = (!self.decode[i >> 3]).trailing_zeros() as usize;
        let row = (!self.decode[i & 7]).trailing_zeros() as usize;
        (bank << 3) | row
    }
}

#[derive(Default, Debug, Clone, Serialize)]
pub struct Usage {
    pub register_writes: u64,
    pub add: u64,
    pub subtract: u64,
    pub comparison: u64,
    pub boolean: u64,
    pub shift: u64,
}

#[derive(Debug, Clone)]
pub struct Datapath {
    chips: Arc<Chips>,
    pins: Option<Arc<Pins>>,
    q: [u32; 32],
    pub usage: Usage,
}

impl Default for Datapath {
    fn default() -> Self {
        Self::new(Arc::new(Chips::compile(MODELS.map(|m| m.3))))
    }
}

impl Datapath {
    pub fn new(chips: Arc<Chips>) -> Self {
        Self::wired(chips, None)
    }
    pub(super) fn wired(chips: Arc<Chips>, pins: Option<Arc<Pins>>) -> Self {
        Self {
            chips,
            pins,
            q: [0; 32],
            usage: Usage::default(),
        }
    }
    #[inline]
    pub(super) fn opcode(&self, insn: u32) -> u32 {
        let op = insn & 127;
        self.pins
            .as_ref()
            .map_or(op, |p| u32::from(p.opcodes[op as usize]))
    }
    #[inline]
    fn row(&self, i: usize, write: bool) -> usize {
        if let Some(p) = &self.pins {
            p.rows[write as usize][i]
        } else {
            self.chips.address(i)
        }
    }
    #[inline]
    pub(super) fn reg(&self, i: usize) -> u32 {
        self.q[self.row(i, false)]
    }
    #[inline]
    pub(super) fn write(&mut self, i: usize, value: u32) {
        let row = self.row(i, true);
        if row != 0 {
            self.q[row] = self.chips.capture(value);
            self.usage.register_writes += 1;
        }
    }
    #[inline]
    pub fn add(&mut self, a: u32, b: u32) -> u32 {
        self.usage.add += 1;
        if let Some(p) = &self.pins {
            return p.eval(Op::Add, a, b);
        }
        self.chips.adc(a, b, false).0
    }
    #[inline]
    pub fn sub(&mut self, a: u32, b: u32) -> u32 {
        self.usage.subtract += 1;
        if let Some(p) = &self.pins {
            return p.eval(Op::Sub, a, b);
        }
        self.chips.adc(a, b, true).0
    }
    #[inline]
    pub fn sltu(&mut self, a: u32, b: u32) -> u32 {
        self.usage.comparison += 1;
        if let Some(p) = &self.pins {
            return p.eval(Op::Sltu, a, b);
        }
        1 ^ self.chips.adc(a, b, true).1
    }
    #[inline]
    pub fn slt(&mut self, a: u32, b: u32) -> u32 {
        if let Some(p) = &self.pins {
            self.usage.comparison += 1;
            return p.eval(Op::Slt, a, b);
        }
        self.sltu(a ^ 0x8000_0000, b ^ 0x8000_0000)
    }
    #[inline]
    pub fn xor(&mut self, a: u32, b: u32) -> u32 {
        self.usage.boolean += 1;
        if let Some(p) = &self.pins {
            return p.eval(Op::Xor, a, b);
        }
        self.chips.combine(a, b, &self.chips.gates[0])
    }
    #[inline]
    pub fn and(&mut self, a: u32, b: u32) -> u32 {
        self.usage.boolean += 1;
        if let Some(p) = &self.pins {
            return p.eval(Op::And, a, b);
        }
        self.chips.combine(a, b, &self.chips.gates[1])
    }
    #[inline]
    pub fn or(&mut self, a: u32, b: u32) -> u32 {
        self.usage.boolean += 1;
        if let Some(p) = &self.pins {
            return p.eval(Op::Or, a, b);
        }
        self.chips.combine(a, b, &self.chips.gates[2])
    }
    fn barrel(&mut self, mut a: u32, b: u32, left: bool, sign: bool) -> u32 {
        self.usage.shift += 1;
        if let Some(p) = &self.pins {
            return p.eval(
                if left {
                    Op::Sll
                } else if sign {
                    Op::Sra
                } else {
                    Op::Srl
                },
                a,
                b,
            );
        }
        // Each 157 stage selects direct or rewired pins, eight packages wide.
        for k in 0..5 {
            let pins = if left {
                a << (1 << k)
            } else if sign {
                ((a as i32) >> (1 << k)) as u32
            } else {
                a >> (1 << k)
            };
            let select = ((b >> k) & 1) as usize;
            a = self.chips.combine(a, pins, &self.chips.mux[select * 256..]);
        }
        a
    }
    pub fn sll(&mut self, a: u32, b: u32) -> u32 {
        self.barrel(a, b, true, false)
    }
    pub fn srl(&mut self, a: u32, b: u32) -> u32 {
        self.barrel(a, b, false, false)
    }
    pub fn sra(&mut self, a: u32, b: u32) -> u32 {
        self.barrel(a, b, false, true)
    }
}

#[cfg(test)]
pub(super) fn test_library() -> Vec<u8> {
    let mut models = serde_json::json!({});
    for (name, operation, channels, table) in MODELS {
        models[name] = serde_json::json!({"operation":operation,"channels":channels,"table":table});
    }
    serde_json::json!({"format":"craft.digital.logic/1","revision":1,"models":models})
        .to_string()
        .into_bytes()
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn all_adder_inputs() {
        let d = Datapath::default();
        for i in 0..512 {
            assert_eq!(
                d.chips.sums[i] as usize,
                (i & 15) + ((i >> 4) & 15) + (i >> 8)
            );
        }
    }
    #[test]
    fn cross_chip_alu() {
        let mut d = Datapath::default();
        let mut x = 0xdeadbeef_u32;
        let mut next = || {
            x ^= x << 13;
            x ^= x >> 17;
            x ^= x << 5;
            x
        };
        for _ in 0..8192 {
            let (a, b) = (next(), next());
            assert_eq!(d.add(a, b), a.wrapping_add(b));
            assert_eq!(d.sub(a, b), a.wrapping_sub(b));
            assert_eq!(d.slt(a, b), u32::from((a as i32) < (b as i32)));
            assert_eq!(d.sltu(a, b), u32::from(a < b));
            assert_eq!(d.xor(a, b), a ^ b);
            assert_eq!(d.or(a, b), a | b);
            assert_eq!(d.and(a, b), a & b);
            assert_eq!(d.sll(a, b), a.wrapping_shl(b));
            assert_eq!(d.srl(a, b), a.wrapping_shr(b));
            assert_eq!(d.sra(a, b), (a as i32).wrapping_shr(b) as u32);
        }
        for i in 0..32 {
            d.write(i, next());
        }
        for i in 0..32 {
            let v = next();
            d.write(i, v);
            assert_eq!(d.reg(i), if i == 0 { 0 } else { v });
        }
    }
}
