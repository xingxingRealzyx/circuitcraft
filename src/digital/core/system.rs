//! M-mode control and status registers for a bare, single-hart RV32 target.
//! The only implemented interrupt source is the machine timer. PMP registers
//! read as zero because this machine has no physical protection regions.

use super::{Bus, Cpu, Fault, MIE, MPIE, MPP, MTIP, illegal};

const MISA: u32 = (1 << 30) | (1 << 20) | (1 << 12) | (1 << 8) | 1; // RV32, U, M, I, A

impl Cpu {
    pub(super) fn system(&mut self, insn: u32, next: u32) -> Result<u32, Fault> {
        match insn {
            0x0000_0073 => Err(Fault {
                cause: if self.machine { 11 } else { 8 },
                value: 0,
            }),
            0x0010_0073 => Err(Fault {
                cause: 3,
                value: self.pc,
            }),
            0x3020_0073 if self.machine => {
                self.machine = self.status & MPP == MPP;
                self.status = ((self.status & MPIE) >> 4) | MPIE;
                self.reservation = None;
                Ok(self.epc)
            }
            0x1050_0073 if self.machine => {
                // WFI may act as a NOP if the only wake source is masked.
                self.waiting = self.ie & MTIP != 0;
                Ok(next)
            }
            _ => Err(illegal(insn)),
        }
    }

    pub(super) fn csr<B: Bus>(
        &mut self,
        bus: &B,
        insn: u32,
        f3: u32,
        src: u32,
    ) -> Result<u32, Fault> {
        let id = insn >> 20;
        let op = f3 & 3;
        // CSRRS/CSRRC suppress writes only when the field itself is zero.
        // Reading a zero from a nonzero register still attempts a write.
        let writing = op == 1 || (insn >> 15) & 31 != 0;
        if op == 0 || (!self.machine && (id >> 8) & 3 != 0) || (writing && id >> 10 == 3) {
            return Err(illegal(insn));
        }
        if !self.machine
            && matches!(id, 0xc00..=0xc02 | 0xc80..=0xc82)
            && self.counter_en & (1 << (id & 3)) == 0
        {
            return Err(illegal(insn));
        }
        let old = match id {
            0x300 => self.status,
            0x301 => MISA,
            0x304 => self.ie,
            0x305 => self.tvec,
            0x306 => self.counter_en,
            0x340 => self.scratch,
            0x341 => self.epc,
            0x342 => self.cause,
            0x343 => self.tval,
            0x344 => {
                if bus.timer_irq() {
                    MTIP
                } else {
                    0
                }
            }
            0x310 | 0x3a0..=0x3ef | 0xf11..=0xf15 => 0, // mstatush, PMP, machine IDs
            0xb00 | 0xc00 | 0xb80 | 0xc80 => half(self.cycle.wrapping_add(self.cycle_bias), id),
            0xb02 | 0xc02 | 0xb82 | 0xc82 => half(self.instret.wrapping_add(self.instret_bias), id),
            0xc01 | 0xc81 => half(bus.time(), id),
            _ => return Err(illegal(insn)),
        };
        if writing {
            let new = match op {
                1 => src,
                2 => self.datapath.or(old, src),
                _ => self.datapath.and(old, !src),
            };
            match id {
                0x300 => {
                    let mpp = if new & MPP == MPP { MPP } else { 0 };
                    self.status = (new & (MIE | MPIE)) | mpp;
                }
                0x304 => self.ie = new & MTIP,
                0x305 => self.tvec = (new & !3) | u32::from(new & 3 == 1),
                0x306 => self.counter_en = new & 7,
                0x340 => self.scratch = new,
                0x341 => self.epc = new & !3,
                0x342 => self.cause = new,
                0x343 => self.tval = new,
                0xb00 | 0xb80 => {
                    self.cycle_bias = counter_bias(self.cycle, self.cycle_bias, id, new)
                }
                0xb02 | 0xb82 => {
                    // Writing minstret replaces this instruction's increment.
                    self.instret_bias =
                        counter_bias(self.instret, self.instret_bias, id, new).wrapping_sub(1);
                }
                _ => {} // Hardwired fields: misa, mstatush, mip.MTIP and PMP.
            }
        }
        Ok(old)
    }
}

fn half(value: u64, id: u32) -> u32 {
    if id & 0x80 == 0 {
        value as u32
    } else {
        (value >> 32) as u32
    }
}

fn counter_bias(count: u64, bias: u64, id: u32, data: u32) -> u64 {
    let shift = if id & 0x80 == 0 { 0 } else { 32 };
    let keep = count.wrapping_add(bias) & !((u32::MAX as u64) << shift);
    (keep | ((data as u64) << shift)).wrapping_sub(count)
}
