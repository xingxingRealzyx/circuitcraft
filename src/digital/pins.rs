//! Functional simulation of a wired HC ALU. The input list is in topological
//! order. Specializing the control pins removes inactive cones, never the
//! data nets or carries needed for the selected output.
mod fabric;
use super::{digest, ttl::Chips};
use serde::Deserialize;
use std::collections::{HashMap, HashSet};

#[derive(Deserialize)]
struct Catalog {
    format: String,
    models: HashMap<String, Part>,
}
#[derive(Deserialize)]
struct Part {
    part_id: String,
    mpn: String,
    footprint: String,
    pins: Vec<String>,
}
#[derive(Deserialize)]
struct Ports {
    inputs: Vec<String>,
}
#[derive(Deserialize)]
struct Netlist {
    ports: Ports,
    format: String,
    parts_sha256: String,
    chips: Vec<Chip>,
}
#[derive(Deserialize)]
struct Chip {
    #[serde(rename = "ref")]
    reference: String,
    model: String,
    section: String,
    part_id: String,
    mpn: String,
    footprint: String,
    physical: Vec<String>,
    pins: HashMap<String, String>,
}

impl Chip {
    fn net(&self, pin: &str) -> Result<&str, String> {
        self.pins
            .get(pin)
            .map(String::as_str)
            .ok_or_else(|| format!("missing {}.{pin}", self.reference))
    }
    fn check(&self, catalog: &Catalog) -> Result<(), String> {
        let p = catalog
            .models
            .get(&self.model)
            .ok_or_else(|| format!("unknown part {}", self.model))?;
        if p.part_id != self.part_id
            || p.mpn != self.mpn
            || p.footprint != self.footprint
            || p.pins != self.physical
            || self.pins.len() != p.pins.len()
            || p.pins.iter().collect::<HashSet<_>>().len() != p.pins.len()
            || p.pins
                .iter()
                .any(|k| self.pins.get(k).is_none_or(String::is_empty))
            || self.net("VCC")? != "VCC"
            || self.net("GND")? != "GND"
        {
            return Err(format!(
                "part identity, pinout or power mismatch on {}",
                self.reference
            ));
        }
        Ok(())
    }
}

#[derive(Clone, Copy, Debug)]
pub(super) enum Op {
    Add,
    Sub,
    Slt,
    Sltu,
    Xor,
    Or,
    And,
    Sll,
    Srl,
    Sra,
}
const OPS: [Op; 10] = [
    Op::Add,
    Op::Sub,
    Op::Slt,
    Op::Sltu,
    Op::Xor,
    Op::Or,
    Op::And,
    Op::Sll,
    Op::Srl,
    Op::Sra,
];
const INPUTS: usize = 66; // GND, VCC, A[0..32], B[0..32]
const LIMIT: usize = 1024;

#[derive(Debug, Clone, Copy)]
struct Gate {
    table: u8,
    src: [usize; 3],
}
#[derive(Debug)]
struct Program {
    gates: Vec<Gate>,
    out: [usize; 32],
}
struct Builder {
    names: HashMap<String, usize>,
    gates: Vec<Gate>,
}

impl Builder {
    fn new(op: Op) -> Self {
        use Op::*;
        let code: usize = match op {
            Add | Sub => 0,
            Sll | Srl | Sra => 1,
            Slt => 2,
            Sltu => 3,
            Xor => 4,
            Or => 6,
            And => 7,
        };
        let mut names: HashMap<_, _> = [
            ("GND", 0),
            ("VCC", 1),
            ("SUB", matches!(op, Sub | Slt | Sltu) as usize),
            ("LEFT", matches!(op, Sll) as usize),
            ("ARITH", matches!(op, Sra) as usize),
            ("OP0", code & 1),
            ("OP1", (code >> 1) & 1),
            ("OP2", code >> 2),
        ]
        .into_iter()
        .map(|(k, v)| (k.to_owned(), v))
        .collect();
        for i in 0..32 {
            names.insert(format!("A{i}"), 2 + i);
            names.insert(format!("B{i}"), 34 + i);
        }
        Self {
            names,
            gates: vec![],
        }
    }
    fn wire(&self, name: &str) -> Result<usize, String> {
        self.names
            .get(name)
            .copied()
            .ok_or_else(|| format!("undriven or non-topological ALU net {name}"))
    }
    fn put(&mut self, name: &str, v: usize) -> Result<(), String> {
        if self.names.insert(name.to_owned(), v).is_some() {
            return Err(format!("multiple ALU drivers on {name}"));
        }
        Ok(())
    }
    fn gate(&mut self, table: u8, a: usize, b: usize, c: usize) -> usize {
        if a < 2 && b < 2 && c < 2 {
            return ((table >> (a + 2 * b + 4 * c)) & 1) as usize;
        }
        match (table, a, b, c) {
            (0xca, _, _, 0) => return a, // 157 with fixed select
            (0xca, _, _, 1) => return b,
            (6 | 14, _, 0, 0) | (8, _, 1, 0) => return a,
            (8, _, 0, 0) => return 0,
            _ => (),
        }
        let index = INPUTS + self.gates.len();
        self.gates.push(Gate {
            table,
            src: [a, b, c],
        });
        index
    }
    fn package(&mut self, chip: &Chip, t: &[u8; 7]) -> Result<(), String> {
        let read = |s: &Self, k: &str| s.wire(chip.net(k)?);
        if chip.model == "74HC283" {
            let mut carry = read(self, "CIN")?;
            for bit in 0..4 {
                let a = read(self, &format!("A{bit}"))?;
                let b = read(self, &format!("B{bit}"))?;
                let y = self.gate(t[0], a, b, carry);
                carry = self.gate(t[1], a, b, carry);
                self.put(chip.net(&format!("S{bit}"))?, y)?;
            }
            return self.put(chip.net("COUT")?, carry);
        }
        let idx = match chip.model.as_str() {
            "74HC86" => 2,
            "74HC08" => 3,
            "74HC32" => 4,
            "74HC157" => 5,
            "74HC04" => 6,
            _ => return Err(format!("unsupported ALU device {}", chip.reference)),
        };
        let sel = if idx == 5 {
            if read(self, "/G")? != 0 {
                return Err(format!("disabled ALU mux {}", chip.reference));
            }
            read(self, "SEL")?
        } else {
            0
        };
        for j in 1..=if idx == 6 { 6 } else { 4 } {
            let a = read(self, &format!("{j}A"))?;
            let b = if idx == 6 {
                0
            } else {
                read(self, &format!("{j}B"))?
            };
            let y = self.gate(t[idx], a, b, sel);
            self.put(chip.net(&format!("{j}Y"))?, y)?;
        }
        Ok(())
    }
    fn finish(self) -> Result<Program, String> {
        if self.gates.len() + INPUTS > LIMIT {
            return Err("ALU net limit exceeded".into());
        }
        let mut live = [false; LIMIT];
        let mut out = [0; 32];
        for (i, w) in out.iter_mut().enumerate() {
            *w = self.wire(&format!("RESULT{i}"))?;
            live[*w] = true;
        }
        for (i, g) in self.gates.iter().enumerate().rev() {
            if live[i + INPUTS] {
                for &w in &g.src {
                    live[w] = true;
                }
            }
        }
        let mut ids: [usize; LIMIT] = std::array::from_fn(|i| i);
        let mut gates = vec![];
        for (i, mut g) in self.gates.into_iter().enumerate() {
            if live[i + INPUTS] {
                ids[i + INPUTS] = INPUTS + gates.len();
                g.src = g.src.map(|x| ids[x]);
                gates.push(g);
            }
        }
        Ok(Program {
            gates,
            out: out.map(|x| ids[x]),
        })
    }
}
#[derive(Debug)]
pub(super) struct Pins {
    programs: Vec<Program>,
    pub packages: usize,
    pub fabric_packages: usize,
    pub decoder_packages: usize,
    pub opcodes: [u8; 128],
    pub rows: [[usize; 32]; 2],
}
impl Pins {
    pub fn load(
        parts: &[u8],
        netlist: &[u8],
        decoder: &[u8],
        chips: &Chips,
    ) -> Result<Self, String> {
        let catalog: Catalog = serde_json::from_slice(parts).map_err(|e| format!("parts: {e}"))?;
        let net: Netlist = serde_json::from_slice(netlist).map_err(|e| format!("netlist: {e}"))?;
        if catalog.format != "craft.digital.parts/1"
            || net.format != "ttl32.pin-netlist/1"
            || net.parts_sha256 != digest(parts)
            || net.chips.len() > 512
        {
            return Err("unsupported netlist, size or part digest".into());
        }
        let mut refs = HashSet::new();
        let mut alu = vec![];
        for chip in &net.chips {
            if chip.reference.is_empty() || !refs.insert(&chip.reference) {
                return Err("empty or duplicate reference".into());
            }
            chip.check(&catalog)?;
            if matches!(chip.section.as_str(), "alu" | "result") {
                alu.push(chip)
            }
        }
        let dec: Netlist = serde_json::from_slice(decoder).map_err(|e| format!("decoder: {e}"))?;
        if dec.format != "ttl32.decode-netlist/1"
            || dec.parts_sha256 != net.parts_sha256
            || dec.chips.len() > 64
        {
            return Err("invalid opcode netlist or parts digest".into());
        }
        let opcodes = fabric::opcode(&catalog, &refs, &dec, chips)?;
        fabric::drivers(&net, &dec)?;
        let rows = fabric::registers(&net, chips)?;
        let mut programs = vec![];
        let tables = chips.pin_tables();
        for op in OPS {
            let mut b = Builder::new(op);
            for chip in &alu {
                b.package(chip, &tables)?
            }
            programs.push(b.finish()?);
        }
        let p = Self {
            programs,
            packages: alu.len(),
            fabric_packages: net.chips.len() - alu.len(),
            decoder_packages: dec.chips.len(),
            opcodes,
            rows,
        };
        p.qualify()?;
        Ok(p)
    }
    #[inline]
    pub fn eval(&self, op: Op, a: u32, b: u32) -> u32 {
        let p = &self.programs[op as usize];
        let mut v = [0u8; LIMIT];
        v[1] = 1;
        for i in 0..32 {
            v[2 + i] = ((a >> i) & 1) as u8;
            v[34 + i] = ((b >> i) & 1) as u8;
        }
        for (i, g) in p.gates.iter().enumerate() {
            let [x, y, z] = g.src;
            v[i + INPUTS] = (g.table >> (v[x] | (v[y] << 1) | (v[z] << 2))) & 1;
        }
        let mut result = 0;
        for (i, &w) in p.out.iter().enumerate() {
            result |= (v[w] as u32) << i
        }
        result
    }
    // Validate the selected circuit before running arbitrary guest code. The
    // native arithmetic oracle is never used to produce a CPU result.
    fn qualify(&self) -> Result<(), String> {
        let mut x = 0x724c_dde1u32;
        for i in 0..1024u32 {
            x ^= x << 13;
            x ^= x >> 17;
            x ^= x << 5;
            let (a, b) = match i {
                0..=31 => (1u32 << i, i),
                32..=63 => (u32::MAX >> (i - 32), 1),
                64..=95 => (0x8000_0001, i - 64),
                _ => (x, x.rotate_left(9) ^ i),
            };
            let expected = [
                a.wrapping_add(b),
                a.wrapping_sub(b),
                u32::from((a as i32) < (b as i32)),
                u32::from(a < b),
                a ^ b,
                a | b,
                a & b,
                a.wrapping_shl(b),
                a.wrapping_shr(b),
                (a as i32).wrapping_shr(b) as u32,
            ];
            for (op, y) in OPS.into_iter().zip(expected) {
                if self.eval(op, a, b) != y {
                    return Err(format!("ALU pin test failed: {op:?} {a:#x} {b:#x}"));
                }
            }
        }
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn topology_alias_folding_and_driver_checks() {
        let mut b = Builder::new(Op::Add);
        assert!(b.wire("missing").is_err());
        assert!(b.put("VCC", 0).is_err());
        let mut b = Builder::new(Op::Xor);
        for i in 0..32 {
            let x = b.wire(&format!("A{i}")).unwrap();
            let y = b.wire(&format!("B{i}")).unwrap();
            let dead = b.gate(8, x, y, 0);
            let sum = b.gate(6, x, y, 0);
            let output = b.gate(0xca, dead, sum, 1);
            b.put(&format!("RESULT{i}"), output).unwrap();
        }
        let prog = b.finish().unwrap();
        assert_eq!(prog.gates.len(), 32);
        assert!(prog.gates.iter().all(|g| g.table == 6));
    }
    #[test]
    fn disconnected_netlist_cannot_fall_back_to_tables() {
        let parts = br#"{"format":"craft.digital.parts/1","models":{}}"#;
        let graph = |format: &str| {
            serde_json::json!({"format":format,"parts_sha256":digest(parts),"chips":[],"ports":{"inputs":[]}}).to_string()
        };
        let err = Pins::load(
            parts,
            graph("ttl32.pin-netlist/1").as_bytes(),
            graph("ttl32.decode-netlist/1").as_bytes(),
            &Chips::for_test(),
        )
        .unwrap_err();
        assert!(err.contains("opcode"));
    }
}
