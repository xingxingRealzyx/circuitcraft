//! Single-hart RV32IMA interpreter with a replaceable 74-series integer datapath.
//!
//! One step is an architectural opportunity to retire an instruction, not the
//! propagation time of a physical board. Decode, CSRs and trap sequencing are
//! behavioral. The bus serializes memory accesses and provides machine time.
//! There is no MMU, cache, speculative state, DMA or second bus master.

use super::{Bus, ttl::Datapath};
use serde_json::{Value, json};

mod system;
#[cfg(test)]
mod tests;

const MIE: u32 = 1 << 3;
const MPIE: u32 = 1 << 7;
const MPP: u32 = 3 << 11;
const MTIP: u32 = 1 << 7;
const TIMER: u32 = 0x8000_0007;

#[derive(Clone, Copy, Debug)]
struct Fault {
    cause: u32,
    value: u32,
}

fn illegal(insn: u32) -> Fault {
    Fault {
        cause: 2,
        value: insn,
    }
}

#[derive(Clone, Debug)]
pub struct Cpu {
    pub datapath: Datapath,
    pub pc: u32,
    pub waiting: bool,
    /// Monotonic simulation counters, independent of guest CSR writes.
    pub cycle: u64,
    pub instret: u64,
    pub traps: u64,
    pub interrupts: u64,
    machine: bool,
    status: u32,
    ie: u32,
    tvec: u32,
    epc: u32,
    cause: u32,
    tval: u32,
    scratch: u32,
    counter_en: u32,
    cycle_bias: u64,
    instret_bias: u64,
    reservation: Option<u32>,
    ecalls: u64,
    illegal: u64,
    atomics: u64,
    mul_div: u64,
    user_retired: u64,
    last_insn: Option<u32>,
}

impl Cpu {
    /// Linux direct boot: hart 0 in a0, flattened device tree pointer in a1.
    pub fn new(pc: u32, dtb: u32) -> Self {
        Self::with_datapath(pc, dtb, Datapath::default())
    }

    pub(super) fn with_datapath(pc: u32, dtb: u32, mut datapath: Datapath) -> Self {
        datapath.write(11, dtb);
        Self {
            datapath,
            pc,
            waiting: false,
            cycle: 0,
            instret: 0,
            traps: 0,
            interrupts: 0,
            machine: true,
            status: 0,
            ie: 0,
            tvec: 0,
            epc: 0,
            cause: 0,
            tval: 0,
            scratch: 0,
            counter_en: 7,
            cycle_bias: 0,
            instret_bias: 0,
            reservation: None,
            ecalls: 0,
            illegal: 0,
            atomics: 0,
            mul_div: 0,
            user_retired: 0,
            last_insn: None,
        }
    }

    pub fn try_reg(&self, i: usize) -> Option<u32> {
        (i < 32).then(|| self.reg(i))
    }

    pub(super) fn reg(&self, i: usize) -> u32 {
        self.datapath.reg(i)
    }

    pub fn diagnostics(&self) -> Value {
        json!({
            "mode": if self.machine { "M" } else { "U" },
            "mstatus": self.status, "mie": self.ie, "mtvec": self.tvec,
            "mscratch": self.scratch, "mepc": self.epc, "mcause": self.cause,
            "mtval": self.tval, "mcounteren": self.counter_en,
            "ecalls": self.ecalls, "illegal": self.illegal, "atomics": self.atomics,
            "mul_div": self.mul_div, "user_retired": self.user_retired,
            "last_insn": self.last_insn,
        })
    }

    #[inline]
    pub fn step<B: Bus>(&mut self, bus: &mut B) {
        self.cycle = self.cycle.wrapping_add(1);
        // Even if interrupts are globally masked, a locally enabled timer
        // wakes WFI. Delivery can then wait until the next change to mstatus.
        if self.ie & MTIP != 0 && bus.timer_irq() {
            self.waiting = false;
            if !self.machine || self.status & MIE != 0 {
                self.trap(Fault {
                    cause: TIMER,
                    value: 0,
                });
                return;
            }
        }
        if self.waiting {
            return;
        }
        if self.pc & 3 != 0 {
            self.trap(Fault {
                cause: 0,
                value: self.pc,
            });
            return;
        }
        let Some(insn) = bus.read(self.pc, 4, true) else {
            self.trap(Fault {
                cause: 1,
                value: self.pc,
            });
            return;
        };
        self.last_insn = Some(insn);
        let user = !self.machine;
        match self.execute(bus, insn) {
            Ok(next) => {
                self.pc = next;
                self.instret = self.instret.wrapping_add(1);
                self.user_retired += u64::from(user);
            }
            Err(fault) => self.trap(fault),
        }
    }

    fn trap(&mut self, fault: Fault) {
        self.traps += 1;
        self.interrupts += u64::from(fault.cause == TIMER);
        self.ecalls += u64::from(matches!(fault.cause, 8 | 11));
        self.illegal += u64::from(fault.cause == 2);
        self.waiting = false;
        self.reservation = None;
        self.status = ((self.status & MIE) << 4) | if self.machine { MPP } else { 0 };
        self.machine = true;
        self.epc = self.pc & !3;
        self.cause = fault.cause;
        self.tval = fault.value;
        self.pc = self.tvec & !3;
        if self.tvec & 3 == 1 && fault.cause == TIMER {
            self.pc = self.datapath.add(self.pc, 7 * 4);
        }
    }

    #[inline]
    fn execute<B: Bus>(&mut self, bus: &mut B, insn: u32) -> Result<u32, Fault> {
        let opcode = self.datapath.opcode(insn);
        let rd = ((insn >> 7) & 31) as usize;
        let f3 = (insn >> 12) & 7;
        let rs1 = ((insn >> 15) & 31) as usize;
        let rs2 = ((insn >> 20) & 31) as usize;
        let a = self.reg(rs1);
        let b = self.reg(rs2);
        let imm = ((insn as i32) >> 20) as u32;
        let hi = insn & 0xffff_f000;
        let mut next = self.datapath.add(self.pc, 4);
        // No write-back before privilege, address and instruction checks pass.
        let result = match opcode {
            0x37 => hi,                             // LUI
            0x17 => self.datapath.add(self.pc, hi), // AUIPC
            0x6f | 0x67 => {
                let link = next;
                next = if opcode == 0x6f {
                    let offset = (((insn as i32 >> 11) as u32) & 0xfff0_0000)
                        | (insn & 0x000f_f000)
                        | ((insn >> 9) & 0x800)
                        | ((insn >> 20) & 0x7fe);
                    self.datapath.add(self.pc, offset)
                } else if f3 == 0 {
                    self.datapath.add(a, imm) & !1
                } else {
                    return Err(illegal(insn));
                };
                aligned_pc(next)?;
                link
            }
            0x63 => {
                let take = match f3 {
                    0 | 1 => self.datapath.sub(a, b) == 0,
                    4 | 5 => self.datapath.slt(a, b) != 0,
                    6 | 7 => self.datapath.sltu(a, b) != 0,
                    _ => return Err(illegal(insn)),
                } ^ (f3 & 1 != 0);
                if take {
                    let offset = (imm & 0xffff_f000)
                        | ((insn << 4) & 0x800)
                        | ((insn >> 20) & 0x7e0)
                        | ((insn >> 7) & 0x1e);
                    next = self.datapath.add(self.pc, offset);
                    aligned_pc(next)?;
                }
                return Ok(next);
            }
            0x03 => {
                let width = match f3 {
                    0 | 4 => 1,
                    1 | 5 => 2,
                    2 => 4,
                    _ => return Err(illegal(insn)),
                };
                let addr = self.datapath.add(a, imm);
                let data = bus.read(addr, width, false).ok_or(Fault {
                    cause: 5,
                    value: addr,
                })?;
                match f3 {
                    0 => data as i8 as u32,
                    1 => data as i16 as u32,
                    4 => data & 0xff,
                    5 => data & 0xffff,
                    _ => data,
                }
            }
            0x23 => {
                let (width, data) = match f3 {
                    0 => (1, b & 0xff),
                    1 => (2, b & 0xffff),
                    2 => (4, b),
                    _ => return Err(illegal(insn)),
                };
                let addr = self.datapath.add(a, (imm & !31) | rd as u32);
                if !bus.write(addr, width, data) {
                    return Err(Fault {
                        cause: 7,
                        value: addr,
                    });
                }
                self.reservation = None;
                return Ok(next);
            }
            0x33 if insn >> 25 == 1 => self.multiply_divide(f3, a, b),
            0x13 | 0x33 => {
                let immediate = opcode == 0x13;
                let rhs = if immediate { imm } else { b };
                let variant = if immediate && !matches!(f3, 1 | 5) {
                    0
                } else {
                    insn >> 25
                };
                let dp = &mut self.datapath;
                match (f3, variant) {
                    (0, 0) => dp.add(a, rhs),
                    (0, 32) => dp.sub(a, rhs),
                    (1, 0) => dp.sll(a, rhs & 31),
                    (2, 0) => dp.slt(a, rhs),
                    (3, 0) => dp.sltu(a, rhs),
                    (4, 0) => dp.xor(a, rhs),
                    (5, 0) => dp.srl(a, rhs & 31),
                    (5, 32) => dp.sra(a, rhs & 31),
                    (6, 0) => dp.or(a, rhs),
                    (7, 0) => dp.and(a, rhs),
                    _ => return Err(illegal(insn)),
                }
            }
            0x2f if f3 == 2 => self.atomic(bus, insn, a, b)?,
            // All stores, including self-modifying code, are visible
            // before the next fetch on the single-master bus.
            0x0f if f3 <= 1 => return Ok(next),
            0x73 if f3 == 0 => return self.system(insn, next),
            0x73 => self.csr(bus, insn, f3, if f3 & 4 != 0 { rs1 as u32 } else { a })?,
            _ => return Err(illegal(insn)),
        };
        if rd != 0 {
            self.datapath.write(rd, result);
        }
        Ok(next)
    }

    fn atomic<B: Bus>(&mut self, bus: &mut B, insn: u32, addr: u32, b: u32) -> Result<u32, Fault> {
        // aq/rl need no extra work on the in-order serial bus. Validate the
        // operation before issuing any read to memory-mapped hardware.
        let op = insn >> 27;
        if !matches!(op, 0 | 1 | 2 | 3 | 4 | 8 | 12 | 16 | 20 | 24 | 28)
            || (op == 2 && (insn >> 20) & 31 != 0)
        {
            return Err(illegal(insn));
        }
        let cause = if op == 2 { 5 } else { 7 };
        if addr & 3 != 0 {
            return Err(Fault {
                cause: cause - 1,
                value: addr,
            });
        }
        let fault = Fault { cause, value: addr };
        if !bus.atomic_ok(addr) {
            return Err(fault);
        }
        self.atomics += 1;
        if op == 3 && self.reservation.take() != Some(addr) {
            return Ok(1);
        }
        let old = if op == 3 {
            0
        } else {
            bus.read(addr, 4, false).ok_or(fault)?
        };
        let dp = &mut self.datapath;
        let new = match op {
            0 => dp.add(old, b),
            1 | 3 => b,
            2 => {
                self.reservation = Some(addr);
                return Ok(old);
            }
            4 => dp.xor(old, b),
            8 => dp.or(old, b),
            12 => dp.and(old, b),
            16 | 20 | 24 | 28 => {
                let less = if op & 8 == 0 {
                    dp.slt(old, b)
                } else {
                    dp.sltu(old, b)
                };
                if (less != 0) ^ (op & 4 != 0) { old } else { b }
            }
            _ => unreachable!(),
        };
        if !bus.write(addr, 4, new) {
            return Err(fault);
        }
        self.reservation = None;
        Ok(old)
    }

    /// Iterative 64-bit product and restoring division on the 32-bit ALU.
    /// Shifts by a fixed single position below correspond to wire routing.
    fn multiply_divide(&mut self, op: u32, a: u32, b: u32) -> u32 {
        self.mul_div += 1;
        let dp = &mut self.datapath;
        if op < 4 {
            let mut hi = 0;
            let mut lo = b;
            for _ in 0..32 {
                let (mut sum, mut carry) = (hi, 0);
                if lo & 1 != 0 {
                    sum = dp.add(hi, a);
                    carry = dp.sltu(sum, hi);
                }
                lo = (lo >> 1) | (sum << 31);
                hi = (sum >> 1) | (carry << 31);
            }
            if op == 0 {
                return lo;
            }
            // Convert the unsigned upper word for MULH and MULHSU.
            if op != 3 && (a as i32) < 0 {
                hi = dp.sub(hi, b);
            }
            if op == 1 && (b as i32) < 0 {
                hi = dp.sub(hi, a);
            }
            return hi;
        }
        if b == 0 {
            return if op < 6 { u32::MAX } else { a };
        }
        let neg_a = op & 1 == 0 && (a as i32) < 0;
        let neg_b = op & 1 == 0 && (b as i32) < 0;
        let mut quot = if neg_a { dp.sub(0, a) } else { a };
        let divisor = if neg_b { dp.sub(0, b) } else { b };
        let mut rem = 0;
        for _ in 0..32 {
            rem = (rem << 1) | (quot >> 31);
            quot <<= 1;
            if dp.sltu(rem, divisor) == 0 {
                rem = dp.sub(rem, divisor);
                quot |= 1;
            }
        }
        let (value, neg) = if op < 6 {
            (quot, neg_a ^ neg_b)
        } else {
            (rem, neg_a)
        };
        if neg { dp.sub(0, value) } else { value }
    }
}

fn aligned_pc(addr: u32) -> Result<(), Fault> {
    if addr & 3 != 0 {
        Err(Fault {
            cause: 0,
            value: addr,
        })
    } else {
        Ok(())
    }
}
