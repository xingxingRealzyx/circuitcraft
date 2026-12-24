//! One shared 32-bit, little-endian bus. One byte transceiver per lane.
//! RAM, UART, CLINT and SYSCON are transaction models, not logic packages.
use super::{Bus, ttl::Chips};
use serde::Serialize;
use sha2::{Digest, Sha256};
use std::{collections::VecDeque, sync::Arc};

pub const BASE: u32 = 0x8000_0000;
pub const RAM: usize = 64 * 1024 * 1024;
pub const DTB: u32 = BASE + RAM as u32 - 16384;
const UART: u32 = 0x1000_0000;
const CMP: u32 = 0x1100_4000;
const TIME: u32 = 0x1100_bff8;
const SYSCON: u32 = 0x1110_0000;
pub const MAX_UART: usize = 1024 * 1024;

#[derive(Default, Debug, Serialize)]
pub struct Traffic {
    pub fetch: u64,
    pub load: u64,
    pub store: u64,
    pub mmio: u64,
    pub beats: u64,
    pub split: u64,
    pub lanes: [u64; 4],
    pub high_z_bytes: u64,
    pub driver_faults: u64,
    pub unmapped: u64,
    pub wfi_skipped_us: u64,
    pub rx_bytes: u64,
}

#[derive(Clone, Debug, Serialize)]
pub struct Beat {
    pub step: u64,
    pub number: u64,
    pub address: u32,
    pub data: u32,
    pub byte_enable: u8,
    pub write: bool,
    pub fetch: bool,
}

pub struct Board {
    pub traffic: Traffic,
    pub output: Vec<u8>,
    pub input: VecDeque<u8>,
    pub power: Option<u32>,
    pub step: u64,
    pub trace: Vec<Beat>,
    pub time_us: u64,
    pub compare: u64,
    ram: Vec<u8>,
    bus_hash: Sha256,
    chips: Arc<Chips>,
    trace_beats: usize,
    mmio_trace: usize,
    divisor: [u8; 2],
    uart_config: [u8; 8],
}

impl Board {
    pub fn new(
        chips: Arc<Chips>,
        image: &[u8],
        dtb: &[u8],
        trace_beats: usize,
    ) -> Result<Self, String> {
        if image.is_empty() || image.len() > (DTB - BASE) as usize || dtb.len() > 16384 {
            return Err("invalid image or DTB size".into());
        }
        let mut ram = vec![0; RAM];
        ram[..image.len()].copy_from_slice(image);
        ram[(DTB - BASE) as usize..][..dtb.len()].copy_from_slice(dtb);
        Ok(Self {
            ram,
            bus_hash: Sha256::new(),
            chips,
            traffic: Traffic::default(),
            input: VecDeque::new(),
            output: Vec::new(),
            power: None,
            step: 0,
            trace: Vec::new(),
            trace_beats,
            mmio_trace: 0,
            time_us: 0,
            compare: u64::MAX,
            divisor: [0; 2],
            uart_config: [0; 8],
        })
    }
    pub fn hashes(&self) -> (String, String) {
        (
            format!("{:x}", self.bus_hash.clone().finalize()),
            super::digest(&self.ram),
        )
    }

    pub fn advance(&mut self, waiting: bool, steps_per_us: u32) {
        if self.step.is_multiple_of(u64::from(steps_per_us)) {
            self.time_us = self.time_us.saturating_add(1);
        }
        self.step += 1;
        if waiting && self.time_us < self.compare && self.compare != u64::MAX {
            self.traffic.wfi_skipped_us += self.compare - self.time_us;
            self.time_us = self.compare;
        }
    }

    // DIR is high for CPU -> peripheral. Disabled lanes are not driven.
    #[inline]
    fn beat(
        &mut self,
        address: u32,
        lanes: u8,
        value: u32,
        write: bool,
        fetch: bool,
    ) -> Option<u32> {
        let mut mask = 0;
        for lane in 0..4 {
            let disabled = lanes & (1 << lane) == 0;
            let dir = self.chips.drive[write as usize | ((disabled as usize) << 1)];
            if disabled && dir == 0 {
                self.traffic.high_z_bytes += 1;
            } else if disabled || dir != if write { 1 } else { 2 } {
                self.traffic.driver_faults += 1;
                return None;
            } else {
                mask |= 0xff_u32 << (8 * lane);
                self.traffic.lanes[lane] += 1;
            }
        }
        self.traffic.beats += 1;
        let data = value & mask;
        // Commit every beat, even when only a small sample is serialized.
        // Sequence is implicit. LE step / address / masked data / flags.
        let mut record = [0_u8; 17];
        record[..8].copy_from_slice(&self.step.to_le_bytes());
        record[8..12].copy_from_slice(&address.to_le_bytes());
        record[12..16].copy_from_slice(&data.to_le_bytes());
        record[16] = lanes | (u8::from(write) << 4) | (u8::from(fetch) << 5);
        self.bus_hash.update(record);
        let io = address < BASE;
        if self.traffic.beats <= self.trace_beats as u64
            || (io && self.mmio_trace < 64 && self.trace_beats != 0)
        {
            if io {
                self.mmio_trace += 1;
            }
            self.trace.push(Beat {
                step: self.step,
                number: self.traffic.beats,
                address,
                data,
                byte_enable: lanes,
                write,
                fetch,
            });
        }
        Some(data)
    }
    // Only drive the selected D[31:0] pins. Non-aligned accesses crossing a word
    // boundary require two beats, validated in full before committing RAM.
    #[inline]
    fn transfer(
        &mut self,
        addr: u32,
        width: u8,
        data: u32,
        write: bool,
        fetch: bool,
    ) -> Option<u32> {
        let start = addr & 3;
        let lanes = (((1_u16 << width) - 1) << start) as u8;
        let lo =
            self.beat(addr & !3, lanes & 15, data << (8 * start), write, fetch)? >> (8 * start);
        if lanes & 0xf0 == 0 {
            return Some(lo);
        }
        self.traffic.split += 1;
        let shift = 8 * (4 - start);
        let hi = self.beat((addr & !3) + 4, lanes >> 4, data >> shift, write, fetch)?;
        Some(lo | (hi << shift))
    }
    fn uart_read(&mut self, offset: usize) -> u32 {
        let value = match offset {
            0 | 1 if self.uart_config[3] & 128 != 0 => self.divisor[offset],
            0 => {
                let ch = self.input.pop_front();
                self.traffic.rx_bytes += u64::from(ch.is_some());
                ch.unwrap_or(0)
            }
            2 if !self.input.is_empty() && self.uart_config[1] & 1 != 0 => 4, // receive data available
            2 => 1, // no pending interrupt, polled console
            5 => 0x60 | u8::from(!self.input.is_empty()),
            1 | 3 | 4 | 7 => self.uart_config[offset],
            _ => 0,
        };
        u32::from(value)
    }
    fn uart_write(&mut self, offset: usize, v: u8) {
        match offset {
            0 | 1 if self.uart_config[3] & 128 != 0 => self.divisor[offset] = v,
            0 => self.output.push(v),
            1 | 3 | 4 | 7 => self.uart_config[offset] = v,
            _ => (),
        }
    }
    fn io_read(&mut self, addr: u32, width: u8) -> Option<u32> {
        let offset = addr.wrapping_sub(UART);
        if offset < 256 && width == 1 {
            return Some(self.uart_read(offset as usize));
        }
        if width != 4 {
            return None;
        }
        match addr {
            TIME => Some(self.time_us as u32),
            0x1100_bffc => Some((self.time_us >> 32) as u32),
            CMP => Some(self.compare as u32),
            0x1100_4004 => Some((self.compare >> 32) as u32),
            SYSCON | 0x1100_0000 => Some(0),
            _ => None,
        }
    }
    fn io_write(&mut self, addr: u32, width: u8, value: u32) -> bool {
        let offset = addr.wrapping_sub(UART);
        if offset < 256 && width == 1 {
            self.uart_write(offset as usize, value as u8);
            return true;
        }
        if width != 4 {
            return false;
        }
        match addr {
            CMP => self.compare = (self.compare & 0xffff_ffff_0000_0000) | u64::from(value),
            0x1100_4004 => self.compare = (self.compare & 0xffff_ffff) | (u64::from(value) << 32),
            SYSCON if matches!(value, 0x5555 | 0x7777) => self.power = Some(value),
            0x1100_0000 if value == 0 => (),
            _ => return false,
        }
        true
    }
}

impl Bus for Board {
    #[inline]
    fn read(&mut self, addr: u32, width: u8, fetch: bool) -> Option<u32> {
        if !matches!(width, 1 | 2 | 4) || (fetch && (width != 4 || addr & 3 != 0)) {
            return None;
        }
        let i = addr.wrapping_sub(BASE) as usize;
        let data = if i <= RAM - width as usize {
            match width {
                4 => u32::from_le_bytes(self.ram[i..i + 4].try_into().unwrap()),
                2 => u32::from(u16::from_le_bytes([self.ram[i], self.ram[i + 1]])),
                _ => u32::from(self.ram[i]),
            }
        } else {
            if fetch {
                self.traffic.unmapped += 1;
                return None;
            }
            let Some(data) = self.io_read(addr, width) else {
                self.traffic.unmapped += 1;
                return None;
            };
            self.traffic.mmio += 1;
            data
        };
        if fetch {
            self.traffic.fetch += 1
        } else {
            self.traffic.load += 1
        }
        self.transfer(addr, width, data, false, fetch)
    }
    #[inline]
    fn write(&mut self, addr: u32, width: u8, data: u32) -> bool {
        if !matches!(width, 1 | 2 | 4) || addr.checked_add(u32::from(width) - 1).is_none() {
            return false;
        }
        let i = addr.wrapping_sub(BASE) as usize;
        let Some(value) = self.transfer(addr, width, data, true, false) else {
            return false;
        };
        if i <= RAM - width as usize {
            self.ram[i..i + width as usize].copy_from_slice(&value.to_le_bytes()[..width as usize]);
        } else if self.io_write(addr, width, value) {
            self.traffic.mmio += 1;
        } else {
            self.traffic.unmapped += 1;
            return false;
        }
        self.traffic.store += 1;
        true
    }
    fn time(&self) -> u64 {
        self.time_us
    }
    fn timer_irq(&self) -> bool {
        self.time_us >= self.compare
    }
    fn atomic_ok(&self, addr: u32) -> bool {
        addr & 3 == 0 && addr.wrapping_sub(BASE) as usize <= RAM - 4
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::digital::core::Cpu;

    fn board(image: &[u8]) -> Board {
        Board::new(Arc::new(Chips::for_test()), image, b"dtb!", 64).unwrap()
    }

    #[test]
    fn split_word_drives_only_selected_lanes_in_both_directions() {
        let mut b = board(&[0xaa; 8]);
        assert!(b.write(BASE + 3, 4, 0x4433_2211));
        assert_eq!(b.read(BASE + 3, 4, false), Some(0x4433_2211));
        assert_eq!(
            &b.ram[..8],
            &[0xaa, 0xaa, 0xaa, 0x11, 0x22, 0x33, 0x44, 0xaa]
        );
        let beats: Vec<_> = b
            .trace
            .iter()
            .map(|t| (t.address, t.byte_enable, t.data, t.write))
            .collect();
        assert_eq!(
            beats,
            [
                (BASE, 0b1000, 0x1100_0000, true),
                (BASE + 4, 0b0111, 0x0044_3322, true),
                (BASE, 0b1000, 0x1100_0000, false),
                (BASE + 4, 0b0111, 0x0044_3322, false),
            ]
        );
        assert_eq!(b.traffic.beats, 4);
        assert_eq!(b.traffic.split, 2);
        assert_eq!(b.traffic.lanes, [2; 4]);
        assert_eq!(b.traffic.high_z_bytes, 8);
        assert_eq!(b.traffic.driver_faults, 0);
    }

    #[test]
    fn every_subword_alignment_preserves_unselected_bytes() {
        let mut b = board(&[0xaa; 8]);
        let word = 0xfedc_ba98u32;
        for width in [1usize, 2, 4] {
            for start in 0..4 {
                let mut expected = [0xaa; 8];
                b.ram[..8].copy_from_slice(&expected);
                expected[start..start + width].copy_from_slice(&word.to_le_bytes()[..width]);
                let addr = BASE + start as u32;
                assert!(b.write(addr, width as u8, word));
                assert_eq!(b.ram[..8], expected);
                let mask = u32::MAX >> (8 * (4 - width));
                assert_eq!(b.read(addr, width as u8, false), Some(word & mask));
            }
        }
        assert_eq!(b.traffic.split, 8); // One halfword and three words, in each direction.
        assert_eq!(b.traffic.lanes, [14; 4]);
        assert_eq!(b.traffic.driver_faults, 0);
    }

    #[test]
    fn uart_receive_interrupt_status_tracks_fifo_and_ier() {
        let mut b = board(&[0]);
        b.input.extend([b'a', b'b']);
        assert_eq!(b.read(UART + 5, 1, false), Some(0x61));
        assert_eq!(b.read(UART + 2, 1, false), Some(1));
        assert!(b.write(UART + 1, 1, 1));
        assert_eq!(b.read(UART + 2, 1, false), Some(4));

        // With DLAB set, accesses to offsets 0 and 1 must bypass RX, TX and IER.
        assert!(b.write(UART + 3, 1, 0x80));
        assert!(b.write(UART, 1, 0x34));
        assert!(b.write(UART + 1, 1, 0x12));
        assert_eq!(b.read(UART, 1, false), Some(0x34));
        assert_eq!(b.read(UART + 1, 1, false), Some(0x12));
        assert!(b.output.is_empty());
        assert_eq!(b.traffic.rx_bytes, 0);
        assert!(b.write(UART + 3, 1, 3));
        assert_eq!(b.read(UART + 1, 1, false), Some(1));

        assert_eq!(b.read(UART, 1, false), Some(b'a' as u32));
        assert_eq!(b.read(UART + 2, 1, false), Some(4));
        assert!(b.write(UART + 1, 1, 0));
        assert_eq!(b.read(UART + 2, 1, false), Some(1));
        assert!(b.write(UART + 1, 1, 1));
        assert_eq!(b.read(UART, 1, false), Some(b'b' as u32));
        assert_eq!(b.read(UART + 2, 1, false), Some(1));
        assert_eq!(b.read(UART + 5, 1, false), Some(0x60));
        assert_eq!(b.read(UART, 1, false), Some(0));
        assert_eq!(b.traffic.rx_bytes, 2);
        assert!(b.write(UART, 1, b'!' as u32));
        assert_eq!(b.output, b"!");
    }

    #[test]
    fn wfi_advances_to_mtimecmp_and_enters_timer_trap_before_next_fetch() {
        let program: Vec<_> = [
            0x0800_0093u32, // addi x1,x0,128
            0x3040_9073,    // csrw mie,x1 (MTIE)
            0x3004_6073,    // csrsi mstatus,8 (MIE)
            0x1050_0073,    // wfi
        ]
        .into_iter()
        .flat_map(u32::to_le_bytes)
        .collect();
        let mut b = board(&program);
        let mut cpu = Cpu::new(BASE, DTB);
        for _ in 0..4 {
            b.advance(cpu.waiting, 32);
            cpu.step(&mut b);
        }
        assert!(cpu.waiting);
        assert_eq!(cpu.pc, BASE + 16);
        b.advance(cpu.waiting, 32); // Unprogrammed timer must not jump to u64::MAX.
        cpu.step(&mut b);
        assert!(cpu.waiting);
        assert_eq!(b.time(), 1);
        assert!(!b.timer_irq());
        assert!(b.write(CMP, 4, 25));
        assert!(b.write(CMP + 4, 4, 1));
        assert_eq!(b.read(CMP, 4, false), Some(25));
        assert_eq!(b.read(CMP + 4, 4, false), Some(1));
        b.advance(cpu.waiting, 32);
        cpu.step(&mut b);
        assert_eq!(b.traffic.wfi_skipped_us, (1u64 << 32) + 24);
        assert_eq!(b.read(TIME, 4, false), Some(25));
        assert_eq!(b.read(TIME + 4, 4, false), Some(1));
        assert!(b.timer_irq());
        assert!(!cpu.waiting);
        assert_eq!(cpu.instret, 4);
        assert_eq!(b.traffic.fetch, 4);
        assert_eq!(cpu.interrupts, 1);
        assert_eq!(cpu.diagnostics()["mcause"], 0x8000_0007u32);
        assert_eq!(cpu.diagnostics()["mepc"], BASE + 16);
        assert!(b.write(CMP, 4, 26));
        assert!(!b.timer_irq());
    }

    #[test]
    fn invalid_accesses_do_not_partially_commit_or_consume_input() {
        let mut b = board(b"boot");
        let end = BASE + RAM as u32;
        b.input.push_back(b'a');
        for (addr, width) in [
            (BASE, 0),
            (BASE, 3),
            (BASE, 8),
            (end - 1, 2),
            (end - 3, 4),
            (u32::MAX, 4),
            (0, 4),
            (UART, 4),
            (CMP, 2),
        ] {
            assert_eq!(b.read(addr, width, false), None);
            assert!(!b.write(addr, width, u32::MAX));
        }
        for (addr, width) in [(BASE, 2), (BASE + 2, 4), (TIME, 4), (UART, 4), (end, 4)] {
            assert_eq!(b.read(addr, width, true), None);
        }
        assert!(!b.write(TIME, 4, 1));
        assert_eq!(b.time(), 0);
        assert_eq!(b.ram[..4], *b"boot");
        assert_eq!(b.ram[RAM - 4..], [0; 4]);
        assert_eq!(b.input.front(), Some(&b'a'));
        assert!(b.output.is_empty());
        assert_eq!(b.traffic.store, 0);
        assert_eq!(b.traffic.fetch, 0);
        assert_eq!(b.traffic.load, 0);
        assert_eq!(b.traffic.mmio, 0);
        assert!(b.atomic_ok(BASE));
        assert!(b.atomic_ok(end - 4));
        for addr in [BASE - 4, BASE + 1, end - 1, end, UART, TIME] {
            assert!(!b.atomic_ok(addr));
        }
    }

    #[test]
    fn boot_layout_and_power_commands() {
        let mut b = board(b"boot");
        assert_eq!(b.read(BASE, 4, true), Some(u32::from_le_bytes(*b"boot")));
        assert_eq!(b.read(DTB, 4, false), Some(u32::from_le_bytes(*b"dtb!")));
        assert!(Board::new(b.chips.clone(), &[], &[], 0).is_err());
        assert!(Board::new(b.chips.clone(), &[1], &[0; 16385], 0).is_err());
        assert!(!b.write(SYSCON, 2, 0x5555));
        assert!(!b.write(SYSCON, 4, 0x1234));
        assert_eq!(b.power, None);
        for command in [0x5555, 0x7777] {
            assert!(b.write(SYSCON, 4, command));
            assert_eq!(b.power, Some(command));
        }
    }
}
