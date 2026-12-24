// Instruction-level regression coverage. All test programs are RV32 words,
// with a tiny identity-mapped bus that deliberately rejects invalid accesses.
use super::{Bus, Cpu, MIE, MPIE, MPP, MTIP, TIMER};

struct Ram {
    bytes: [u8; 512],
    irq: bool,
}

impl Ram {
    fn new(code: &[u32]) -> Self {
        let mut ram = Self {
            bytes: [0; 512],
            irq: false,
        };
        for (i, word) in code.iter().enumerate() {
            ram.bytes[i * 4..i * 4 + 4].copy_from_slice(&word.to_le_bytes());
        }
        ram
    }

    fn run(&mut self, n: usize) -> Cpu {
        let mut cpu = Cpu::new(0, 0x1234_5000);
        for _ in 0..n {
            cpu.step(self);
        }
        cpu
    }
}

impl Bus for Ram {
    fn read(&mut self, addr: u32, width: u8, fetch: bool) -> Option<u32> {
        if fetch {
            assert_eq!((addr & 3, width), (0, 4));
        }
        let mut bytes = [0; 4];
        let width = width as usize;
        bytes[..width].copy_from_slice(self.bytes.get(addr as usize..)?.get(..width)?);
        Some(u32::from_le_bytes(bytes))
    }

    fn write(&mut self, addr: u32, width: u8, data: u32) -> bool {
        let width = width as usize;
        let Some(out) = self
            .bytes
            .get_mut(addr as usize..)
            .and_then(|s| s.get_mut(..width))
        else {
            return false;
        };
        out.copy_from_slice(&data.to_le_bytes()[..width]);
        true
    }

    fn time(&self) -> u64 {
        0x1122_3344_5566_7788
    }

    fn timer_irq(&self) -> bool {
        self.irq
    }

    fn atomic_ok(&self, addr: u32) -> bool {
        addr < 500
    }
}

#[test]
fn boot_registers_and_backwards_control_flow() {
    let mut ram = Ram::new(&[
        0x0030_0093, // addi x1,x0,3
        0x0011_0133, // add  x2,x2,x1
        0xfff0_8093, // addi x1,x1,-1
        0xfe00_9ce3, // bne  x1,x0,-8
        0x0080_01ef, // jal  x3,+8
        0xffdf_f26f, // jal  x4,-4
        0x0011_82e7, // jalr x5,x3,1
    ]);
    let mut cpu = ram.run(10);
    assert_eq!((cpu.reg(0), cpu.reg(10), cpu.reg(11)), (0, 0, 0x1234_5000));
    assert_eq!((cpu.reg(1), cpu.reg(2), cpu.pc), (0, 6, 16));
    for (pc, reg, link) in [(24, 3, 20), (20, 5, 28), (16, 4, 24)] {
        cpu.step(&mut ram);
        assert_eq!((cpu.pc, cpu.reg(reg)), (pc, link));
    }
    assert_eq!((cpu.instret, cpu.traps), (13, 0));
}

#[test]
fn subword_writes_and_sign_extension() {
    let mut ram = Ram::new(&[
        0x1000_0093, // addi x1,x0,256
        0xfff0_0113, // addi x2,x0,-1
        0xfe20_9fa3, // sh x2,-1(x1), unaligned
        0x0000_8183, // lb x3,0(x1)
        0xfff0_c203, // lbu x4,-1(x1)
        0xfff0_9283, // lh x5,-1(x1)
        0xfff0_d303, // lhu x6,-1(x1)
        0x0020_8223, // sb x2,4(x1)
        0x0010_a383, // lw x7,1(x1)
        0x0010_0013, // addi x0,x0,1
    ]);
    let cpu = ram.run(10);
    assert_eq!((cpu.reg(3), cpu.reg(4)), (u32::MAX, 0xff));
    assert_eq!((cpu.reg(5), cpu.reg(6)), (u32::MAX, 0xffff));
    assert_eq!(cpu.reg(7), 0xff00_0000);
    assert_eq!(cpu.reg(0), 0);
    assert_eq!(&ram.bytes[254..262], &[0, 255, 255, 0, 0, 0, 255, 0]);
    assert_eq!(cpu.traps, 0);
}

#[test]
fn faulting_instructions_do_not_retire_or_write_back() {
    for (word, cause, value) in [
        (0x0020_00ef, 0, 2),           // jal x1,2
        (0x0020_80e7, 0, 2),           // jalr x1,x1,2
        (0x0000_0163, 0, 2),           // beq x0,x0,2
        (0x0200_1093, 2, 0x0200_1093), // illegal shift amount
        (0x0010_0073, 3, 0),           // ebreak
        (0x4000_2083, 5, 1024),        // lw x1,1024(x0)
        (0x4000_2003, 5, 1024),        // lw x0 still faults
        (0x4000_2023, 7, 1024),        // sw x0,1024(x0)
        (0x0000_0073, 11, 0),          // ecall M
    ] {
        let mut ram = Ram::new(&[word]);
        let mut cpu = Cpu::new(0, 0);
        cpu.tvec = 0x101;
        cpu.step(&mut ram);
        assert_eq!((cpu.cause, cpu.tval, cpu.pc), (cause, value, 0x100));
        assert_eq!((cpu.instret, cpu.reg(1), cpu.traps), (0, 0, 1));
    }
    let mut ram = Ram::new(&[0x0000_1163]); // bne x0,x0,2: not taken
    assert_eq!(ram.run(1).traps, 0);
    let mut cpu = Cpu::new(512, 0);
    cpu.step(&mut ram);
    assert_eq!((cpu.cause, cpu.tval), (1, 512));
}

#[test]
fn machine_to_user_syscall_and_return() {
    let mut ram = Ram::new(&[
        0x305a_5073, // csrrwi x0,mtvec,20
        0x3416_5073, // csrrwi x0,mepc,12
        0x3020_0073, // mret to U
        0x0000_0073, // ecall
        0x3000_20f3, // csrr x1,mstatus (forbidden from U)
        0x3418_5073, // csrrwi x0,mepc,16
        0x3020_0073, // mret to U
    ]);
    let mut cpu = ram.run(3);
    assert!(!cpu.machine);
    cpu.step(&mut ram);
    assert!(cpu.machine);
    assert_eq!(
        (cpu.pc, cpu.epc, cpu.cause, cpu.status & MPP),
        (20, 12, 8, 0)
    );
    for _ in 0..3 {
        cpu.step(&mut ram);
    }
    assert_eq!((cpu.pc, cpu.epc, cpu.cause, cpu.traps), (20, 16, 2, 2));
    assert_eq!((cpu.instret, cpu.ecalls, cpu.illegal), (5, 1, 1));
}

#[test]
fn timer_wakes_wfi_even_with_global_interrupts_disabled() {
    let mut ram = Ram::new(&[0x1050_0073, 0x0010_0093]);
    let mut cpu = Cpu::new(0, 0);
    cpu.tvec = 0x101;
    cpu.ie = MTIP;
    cpu.step(&mut ram);
    cpu.step(&mut ram);
    assert!(cpu.waiting);
    assert_eq!((cpu.pc, cpu.instret), (4, 1));
    ram.irq = true;
    cpu.step(&mut ram);
    assert!(!cpu.waiting);
    assert_eq!((cpu.reg(1), cpu.interrupts), (1, 0));
    cpu.status = MIE;
    cpu.step(&mut ram);
    assert_eq!(
        (cpu.cause, cpu.epc, cpu.pc, cpu.interrupts),
        (TIMER, 8, 0x11c, 1)
    );
    assert_eq!(cpu.status, MPP | MPIE);
    assert!(ram.write(0x11c, 4, 0x3020_0073));
    cpu.step(&mut ram);
    assert!(cpu.machine);
    assert_eq!((cpu.pc, cpu.status), (8, MIE | MPIE));
}

#[test]
fn csr_side_effects_and_counter_halves() {
    let mut ram = Ram::new(&[
        0x3402_d073, // csrrwi x0,mscratch,5
        0x3401_60f3, // csrrsi x1,mscratch,2
        0x3400_f173, // csrrci x2,mscratch,1
        0xc010_21f3, // rdtime x3
        0xc810_2273, // rdtimeh x4
        0xb020_1073, // csrw minstret,x0
        0xc020_22f3, // rdinstret x5
        0xc023_2373, // csrrs x6,instret,x6: write attempt even when x6=0
    ]);
    let cpu = ram.run(8);
    assert_eq!((cpu.reg(1), cpu.reg(2), cpu.scratch), (5, 7, 6));
    assert_eq!((cpu.reg(3), cpu.reg(4)), (0x5566_7788, 0x1122_3344));
    assert_eq!((cpu.reg(5), cpu.instret, cpu.cause), (0, 7, 2));
}

fn amo(op: u32, rs2: u32) -> u32 {
    (op << 27) | (3 << 25) | (rs2 << 20) | 0x0000_a1af // op.w.aqrl x3,rs2,(x1)
}

#[test]
fn lr_sc_consumes_reservation_and_rejects_mmio() {
    let mut ram = Ram::new(&[amo(2, 0), amo(3, 2), amo(3, 2), amo(2, 0)]);
    let mut cpu = Cpu::new(0, 0);
    cpu.datapath.write(1, 128);
    cpu.datapath.write(2, 41);
    cpu.step(&mut ram);
    assert_eq!(cpu.reg(3), 0);
    cpu.step(&mut ram);
    assert_eq!((ram.bytes[128], cpu.reg(3)), (41, 0));
    cpu.step(&mut ram);
    assert_eq!(cpu.reg(3), 1);
    cpu.datapath.write(1, 500);
    cpu.step(&mut ram);
    assert_eq!((cpu.cause, cpu.tval), (5, 500));
    for (op, rs2, cause) in [(2, 0, 4), (2, 1, 2), (3, 2, 6), (0, 2, 6)] {
        let mut ram = Ram::new(&[amo(op, rs2)]);
        let mut cpu = Cpu::new(0, 0);
        cpu.datapath.write(1, 129);
        cpu.step(&mut ram);
        assert_eq!(cpu.cause, cause);
    }
}

#[test]
fn word_atomics_return_old_value_and_store_the_new_one() {
    let a = u32::MAX - 4;
    let b = 7;
    for (op, expected) in [
        (0, 2),
        (1, b),
        (4, a ^ b),
        (8, a | b),
        (12, a & b),
        (16, a),
        (20, b),
        (24, b),
        (28, a),
    ] {
        let mut ram = Ram::new(&[amo(op, 2)]);
        assert!(ram.write(128, 4, a));
        let mut cpu = Cpu::new(0, 0);
        cpu.datapath.write(1, 128);
        cpu.datapath.write(2, b);
        cpu.step(&mut ram);
        assert_eq!(cpu.reg(3), a);
        assert_eq!(ram.read(128, 4, false), Some(expected));
    }
}

#[test]
fn iterative_m_extension_matches_wide_arithmetic() {
    let mut cpu = Cpu::new(0, 0);
    let values = [
        0,
        1,
        2,
        31,
        257,
        0x7654_3210,
        0x7fff_ffff,
        0x8000_0000,
        0x8000_0001,
        u32::MAX - 1,
        u32::MAX,
    ];
    let mut state = 0x89ab_cdef_u32;
    let mut next = || {
        state ^= state << 13;
        state ^= state >> 17;
        state ^= state << 5;
        state
    };
    for (a, b) in values
        .into_iter()
        .flat_map(|a| values.map(|b| (a, b)))
        .chain((0..512).map(|_| (next(), next())))
    {
        let x = a as i32;
        let y = b as i32;
        let expected = [
            a.wrapping_mul(b),
            ((x as i64 * y as i64) >> 32) as u32,
            ((x as i64 * b as i64) >> 32) as u32,
            ((a as u64 * b as u64) >> 32) as u32,
            x.checked_div(y)
                .map_or(if b == 0 { u32::MAX } else { a }, |q| q as u32),
            a.checked_div(b).unwrap_or(u32::MAX),
            x.checked_rem(y)
                .map_or(if b == 0 { a } else { 0 }, |r| r as u32),
            a.checked_rem(b).unwrap_or(a),
        ];
        for (op, reference) in expected.into_iter().enumerate() {
            assert_eq!(
                cpu.multiply_divide(op as u32, a, b),
                reference,
                "op={op} a={a:#x} b={b:#x}"
            );
        }
    }
}

#[test]
fn alu_decode_matches_signed_and_unsigned_reference() {
    let mut cpu = Cpu::new(0, 0);
    let mut ram = Ram::new(&[]);
    for a in [0, 1, 0x8000_0000, 0x7fff_ffff, 0xbaad_cafe, u32::MAX] {
        cpu.datapath.write(1, a);
        for b in [0, 1, 31, 32, 0x7ff, 0x800, 0x8000_0001, 0xffff_ffff] {
            cpu.datapath.write(2, b);
            for immediate in [false, true] {
                let s = a as i32;
                let rhs = if immediate {
                    ((b << 20) as i32 >> 20) as u32
                } else {
                    b
                };
                let expected = [
                    a.wrapping_add(rhs),
                    a.wrapping_shl(rhs),
                    u32::from(s < rhs as i32),
                    u32::from(a < rhs),
                    a ^ rhs,
                    a.wrapping_shr(rhs),
                    a | rhs,
                    a & rhs,
                ];
                // x3 = x1 OP x2 or x3 = x1 OP sign_extend(imm12).
                for (f3, value) in expected.into_iter().enumerate() {
                    let code = if immediate {
                        let operand = if matches!(f3, 1 | 5) { b & 31 } else { b };
                        (operand << 20) | 0x0000_8193
                    } else {
                        0x0020_81b3
                    } | (f3 as u32) << 12;
                    cpu.execute(&mut ram, code).unwrap();
                    assert_eq!(cpu.reg(3), value, "alu word {code:#x}, a={a:#x}, b={b:#x}");
                }
                let sra = if immediate {
                    0x4000_d193 | ((b & 31) << 20)
                } else {
                    0x4020_d1b3
                };
                cpu.execute(&mut ram, sra).unwrap();
                assert_eq!(cpu.reg(3), s.wrapping_shr(b) as u32);
            }
            cpu.execute(&mut ram, 0x4020_81b3).unwrap();
            assert_eq!(cpu.reg(3), a.wrapping_sub(b));
        }
    }
}

#[test]
fn branch_and_jump_immediate_wiring_including_pc_wrap() {
    let mut ram = Ram::new(&[]);
    for pc in [0, 0x8000_0000, 0xffff_fffc] {
        let mut cpu = Cpu::new(pc, 0);
        cpu.datapath.write(1, u32::MAX);
        cpu.datapath.write(2, 1);
        for imm in [-4096_i32, -2048, -4, 0, 4, 2048, 4092] {
            let u = imm as u32;
            let operand = ((u >> 12 & 1) << 31)
                | ((u >> 5 & 63) << 25)
                | ((u >> 1 & 15) << 8)
                | ((u >> 11 & 1) << 7);
            for (f3, take) in [
                (0, false),
                (1, true),
                (4, true),
                (5, false),
                (6, false),
                (7, true),
            ] {
                let code = operand | 0x0020_8063 | (f3 << 12);
                let next = cpu.execute(&mut ram, code).unwrap();
                assert_eq!(next, pc.wrapping_add(if take { u } else { 4 }));
            }
        }
        for imm in [
            -1_048_576_i32,
            -524_288,
            -2048,
            -4,
            0,
            4,
            2048,
            8192,
            1_048_572,
        ] {
            let u = imm as u32;
            let code = ((u >> 20 & 1) << 31)
                | ((u >> 1 & 1023) << 21)
                | ((u >> 11 & 1) << 20)
                | (u & 0xff000)
                | 0x1ef;
            let next = cpu.execute(&mut ram, code).unwrap();
            assert_eq!((next, cpu.reg(3)), (pc.wrapping_add(u), pc.wrapping_add(4)));
        }
    }
}

#[test]
fn user_timer_preempts_even_if_machine_interrupt_enable_is_clear() {
    let mut ram = Ram::new(&[0x3020_0073, 0x0010_0093]); // mret, addi x1,x0,1
    let mut cpu = Cpu::new(0, 0);
    cpu.epc = 4;
    cpu.ie = MTIP;
    cpu.tvec = 128;
    cpu.step(&mut ram);
    assert!(!cpu.machine);
    assert_eq!(cpu.status & MIE, 0);
    ram.irq = true;
    cpu.step(&mut ram);
    assert_eq!((cpu.pc, cpu.cause, cpu.epc, cpu.reg(1)), (128, TIMER, 4, 0));
    assert_eq!(cpu.status & MPP, 0);
    assert_eq!(cpu.instret, 1);
}
