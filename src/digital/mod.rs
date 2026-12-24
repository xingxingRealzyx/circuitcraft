//! Functional simulation of a single RV32 hart and its HC datapath.
pub mod core;
pub mod ttl;

pub trait Bus {
    fn read(&mut self, addr: u32, width: u8, fetch: bool) -> Option<u32>;
    fn write(&mut self, addr: u32, width: u8, data: u32) -> bool;
    fn time(&self) -> u64;
    fn timer_irq(&self) -> bool;
    fn atomic_ok(&self, _addr: u32) -> bool {
        true
    }
}

mod board;
mod pins;
use board::{BASE, Board, DTB, MAX_UART};
use core::Cpu;
use serde::Deserialize;
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use std::sync::Arc;

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Request {
    format: String,
    pub image: Input,
    pub dtb: Option<Input>,
    pub library: Input,
    pub wiring: Option<Wiring>,
    max_steps: u64,
    steps_per_us: u32,
    trace_beats: usize,
    #[serde(default)]
    console: Vec<Exchange>,
    #[serde(default)]
    expect: Vec<String>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Wiring {
    pub parts: Input,
    pub netlist: Input,
    pub decoder: Input,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Input {
    pub file: String,
    sha256: String,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Exchange {
    wait: String,
    send: String,
}

fn digest(bytes: &[u8]) -> String {
    format!("{:x}", Sha256::digest(bytes))
}

impl Input {
    fn verify(&self, bytes: &[u8]) -> Result<(), String> {
        if self.sha256 != digest(bytes) {
            return Err(format!("digest mismatch for {}", self.file));
        }
        Ok(())
    }
}

pub struct WiringBytes<'a> {
    pub parts: &'a [u8],
    pub netlist: &'a [u8],
    pub decoder: &'a [u8],
}

impl Request {
    pub fn parse(text: &str) -> Result<Self, String> {
        if text.len() > crate::MAX_INPUT_BYTES {
            return Err("digital request too large".into());
        }
        let r: Self = serde_json::from_str(text).map_err(|e| format!("digital request: {e}"))?;
        r.validate()?;
        Ok(r)
    }

    fn validate(&self) -> Result<(), String> {
        let r = self;
        if r.format != "circuitcraft.rv32/1"
            || !(1..=2_000_000_000).contains(&r.max_steps)
            || !(1..=1024).contains(&r.steps_per_us)
            || r.trace_beats > 16384
            || r.console.len() > 128
            || r.expect.len() > 128
            || r.console
                .iter()
                .any(|m| m.wait.is_empty() || m.wait.len() > 256 || m.send.len() > 2048)
            || r.expect
                .iter()
                .any(|s| s.is_empty() || s.len() > 512 || s.contains(['\n', '\r', '\0']))
        {
            return Err("invalid digital format, bounds or console script".into());
        }
        Ok(())
    }

    /// No subprocesses or host I/O. Bytes are supplied by the caller and pinned
    /// to the input digests. RX injection depends only on prior guest output.
    pub fn run(
        &self,
        library: &[u8],
        image: &[u8],
        dtb: &[u8],
        wiring: Option<WiringBytes<'_>>,
    ) -> Result<Value, String> {
        self.validate()?;
        if library.len() > 1024 * 1024
            || image.len() > board::RAM
            || dtb.len() > 16384
            || wiring.as_ref().is_some_and(|w| {
                w.parts.len() > 1024 * 1024
                    || w.netlist.len() > 4 * 1024 * 1024
                    || w.decoder.len() > 1024 * 1024
            })
        {
            return Err("oversize simulation input".into());
        }
        self.library.verify(library)?;
        self.image.verify(image)?;
        if let Some(input) = &self.dtb {
            input.verify(dtb)?;
            if dtb.len() < 40
                || !dtb.starts_with(&[0xd0, 0x0d, 0xfe, 0xed])
                || !(40..=dtb.len())
                    .contains(&(u32::from_be_bytes(dtb[4..8].try_into().unwrap()) as usize))
            {
                return Err("invalid DTB header or size".into());
            }
        } else if !dtb.is_empty() {
            return Err("unexpected DTB".into());
        }
        let chips = Arc::new(ttl::Chips::load(library)?);
        let (pins, metadata) = match (&self.wiring, wiring) {
            (
                Some(input),
                Some(WiringBytes {
                    parts,
                    netlist,
                    decoder,
                }),
            ) => {
                input.parts.verify(parts)?;
                input.netlist.verify(netlist)?;
                input.decoder.verify(decoder)?;
                let pins = pins::Pins::load(parts, netlist, decoder, &chips)?;
                let details = json!({"parts_sha256":input.parts.sha256,"netlist_sha256":input.netlist.sha256,
                    "decoder_sha256":input.decoder.sha256, "opcode_cases":128, "register_decode_cases":8192,
                    "decoder_packages":pins.decoder_packages,"fabric_packages":pins.fabric_packages,
                    "alu_result_packages":pins.packages,"qualification_vectors":10240});
                (Some(Arc::new(pins)), details)
            }
            (None, None) => (None, Value::Null),
            _ => return Err("wiring input mismatch".into()),
        };
        let mut board = Board::new(chips.clone(), image, dtb, self.trace_beats)?;
        let mut cpu = Cpu::with_datapath(
            BASE,
            if dtb.is_empty() { 0 } else { DTB },
            ttl::Datapath::wired(chips, pins),
        );
        let mut events = Vec::new();
        let mut n = 0;
        let mut tx = 0;
        let mut previous = 0;
        let mut milestones = Vec::new();
        let stop = loop {
            if board.step >= self.max_steps {
                break "step_limit";
            }
            board.advance(cpu.waiting, self.steps_per_us);
            cpu.step(&mut board);
            if let Some(power) = board.power {
                break if power == 0x5555 {
                    "poweroff"
                } else {
                    "reboot"
                };
            }
            if board.output.len() != tx {
                tx = board.output.len();
                if tx >= MAX_UART {
                    break "uart_limit";
                }
                if let Some(exchange) = self.console.get(n)
                    && board.output[previous..].ends_with(exchange.wait.as_bytes())
                {
                    events.push(json!({"step":board.step,"time_us":board.time_us,"tx_bytes":tx,"rx":exchange.send}));
                    board.input.extend(exchange.send.as_bytes());
                    previous = tx;
                    n += 1;
                }
            }
            if board.step.is_multiple_of(1_000_000) {
                milestones.push(json!({"step":board.step,"pc":cpu.pc,"instret":cpu.instret,
                    "time_us":board.time_us,"uart_bytes":tx,"beats":board.traffic.beats,"interrupts":cpu.interrupts}));
            }
        };
        let uart = String::from_utf8_lossy(&board.output);
        let lines = uart.replace(['\r', '\0'], "");
        let mut remaining = lines.lines();
        let missing: Vec<_> = self
            .expect
            .iter()
            .filter(|part| {
                let mut cursor = remaining.clone();
                if cursor.any(|l| l == **part) {
                    remaining = cursor;
                    false
                } else {
                    true
                }
            })
            .collect();
        let ok = stop == "poweroff"
            && n == self.console.len()
            && board.input.is_empty()
            && missing.is_empty()
            && board.traffic.driver_faults == 0
            && board.traffic.unmapped == 0;
        let (bus_hash, ram_hash) = board.hashes();
        Ok(json!({
            "format":"circuitcraft.rv32.result/1", "version":env!("CARGO_PKG_VERSION"),
            "passed":ok, "halt":stop, "missing_lines":missing, "power":board.power,
            "inputs":{"logic_sha256":self.library.sha256, "image_sha256":self.image.sha256,
                "dtb_sha256":self.dtb.as_ref().map(|d|&d.sha256)},
            "wiring":metadata, "bus_sha256":bus_hash, "ram_sha256":ram_hash,
            "profile":{"alu":if self.wiring.is_some() {"pin-netlist"}else{"table"},"isa":"RV32IMA_Zicsr_Zifencei","harts":1,"mmu":false,"data_bus_bits":32,
                "ram_bytes":board::RAM,"steps_per_virtual_us":self.steps_per_us,
                "fabric": if self.wiring.is_some() {"validated wiring, compiled row and opcode tables, behavioral transfers"}else{"functional HC tables"},
                "register_power_on":"simulator clears register file before loading a1",
                "model":"HC datapath and byte transceivers, behavioral sequencing, CSRs, RAM and peripherals, untimed"},
            "pc":cpu.pc, "registers":(0..32).map(|i|cpu.reg(i)).collect::<Vec<_>>(),
            "steps":cpu.cycle, "retired":cpu.instret, "traps":cpu.traps, "interrupts":cpu.interrupts,
            "time_us":board.time_us,"cpu":cpu.diagnostics(),"datapath":cpu.datapath.usage,
            "bus":board.traffic,"trace":board.trace,"milestones":milestones,
            "rx_events":events,"uart":uart,"uart_sha256":digest(&board.output)
        }))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    // Print a single character and shut down via the 32-bit SYSCON register.
    fn fixture() -> (Value, Vec<u8>, Vec<u8>) {
        let program: [u32; 8] = [
            0x1000_00b7,
            0x0410_0113,
            0x0020_8023,
            0x00a0_0113,
            0x0020_8023,
            0x1110_00b7,
            0x0000_5137,
            0x5551_0113,
        ];
        let image: Vec<u8> = program
            .into_iter()
            .chain([0x0020_a023])
            .flat_map(u32::to_le_bytes)
            .collect();
        let logic = ttl::test_library();
        let req = json!({
            "format":"circuitcraft.rv32/1","max_steps":9,"steps_per_us":1,"trace_beats":512,
            "library":{"file":"truth.json","sha256":digest(&logic)},
            "image":{"file":"tiny.bin","sha256":digest(&image)},"expect":["A"]
        });
        (req, logic, image)
    }
    fn simulate(v: &Value, logic: &[u8], image: &[u8]) -> Result<Value, String> {
        Request::parse(&v.to_string())?.run(logic, image, &[], None)
    }
    #[test]
    fn guest_uart_power_and_complete_bus_hash() {
        let (v, logic, image) = fixture();
        let r = simulate(&v, &logic, &image).unwrap();
        assert_eq!(r["passed"], true);
        assert_eq!(r["uart"], "A\n");
        assert_eq!(r["retired"], 9);
        assert_eq!(r["bus"]["beats"], 12);
        let mut h = Sha256::new();
        for b in r["trace"].as_array().unwrap() {
            h.update(b["step"].as_u64().unwrap().to_le_bytes());
            for k in ["address", "data"] {
                h.update((b[k].as_u64().unwrap() as u32).to_le_bytes());
            }
            h.update([(b["byte_enable"].as_u64().unwrap() as u8)
                | ((b["write"].as_bool().unwrap() as u8) << 4)
                | ((b["fetch"].as_bool().unwrap() as u8) << 5)]);
        }
        assert_eq!(r["bus_sha256"], format!("{:x}", h.finalize()));
    }
    #[test]
    fn step_limit_incomplete_dialogue_and_absent_line_are_failures() {
        let (mut v, logic, image) = fixture();
        v["max_steps"] = json!(8);
        let r = simulate(&v, &logic, &image).unwrap();
        assert_eq!(r["passed"], false);
        assert_eq!(r["halt"], "step_limit");
        v["max_steps"] = json!(10);
        v["expect"] = json!(["AB"]);
        let r = simulate(&v, &logic, &image).unwrap();
        assert_eq!(r["passed"], false);
        assert_eq!(r["missing_lines"], json!(["AB"]));
        v["expect"] = json!(["A", "A"]);
        assert_eq!(simulate(&v, &logic, &image).unwrap()["passed"], false);
        v["expect"] = json!(["A"]);
        v["console"] = json!([{"wait":"A","send":"x"}]);
        let r = simulate(&v, &logic, &image).unwrap();
        assert_eq!(r["passed"], false);
        assert_eq!(r["rx_events"][0]["step"], 3);
    }
    #[test]
    fn malformed_projects_fail_before_execution() {
        let (mut v, logic, image) = fixture();
        assert!(
            simulate(&v, &logic, &image[4..])
                .unwrap_err()
                .contains("digest mismatch")
        );
        let mut bad: Value = serde_json::from_slice(&logic).unwrap();
        bad["models"]["74HC245"]["table"][0] = json!(0);
        let data = bad.to_string();
        v["library"]["sha256"] = json!(digest(data.as_bytes()));
        assert!(
            simulate(&v, data.as_bytes(), &image)
                .unwrap_err()
                .contains("74HC245")
        );
        for (key, value) in [
            ("steps_per_us", json!(0)),
            ("expect", json!(["A\nB"])),
            ("max_steps", json!(0)),
            ("trace_beats", json!(16385)),
            ("extra", json!(true)),
        ] {
            let mut bad = v.clone();
            bad[key] = value;
            assert!(Request::parse(&bad.to_string()).is_err());
        }
    }
}
