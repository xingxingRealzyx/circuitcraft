//! Compile active-low selection networks to total truth tables. The fast
//! register and bus primitives are valid only for the wiring checked below.
use super::{Catalog, Chip, Chips, HashMap, HashSet, Netlist};
const CLASSES: [u8; 12] = [
    0x03, 0x0f, 0x13, 0x17, 0x23, 0x2f, 0x33, 0x37, 0x63, 0x67, 0x6f, 0x73,
];

type Levels = HashMap<String, u8>;

fn settle(devices: &[&Chip], chips: &Chips, mut levels: Levels) -> Result<Levels, String> {
    levels.insert("VCC".into(), 1);
    levels.insert("GND".into(), 0);
    for d in devices {
        let pin = |l: &Levels, k: &str| -> Result<u8, String> {
            let name = d.net(k)?;
            l.get(name)
                .copied()
                .ok_or_else(|| format!("unresolved select line {name}"))
        };
        let set = |l: &mut Levels, k: &str, v: u8| -> Result<(), String> {
            let name = d.net(k)?;
            if l.insert(name.into(), v).is_some() {
                return Err(format!("duplicate select driver on {name}"));
            }
            Ok(())
        };
        match d.model.as_str() {
            "74HC138" => {
                let a = pin(&levels, "A")? | (pin(&levels, "B")? << 1) | (pin(&levels, "C")? << 2);
                let off = (pin(&levels, "G1")? ^ 1) | pin(&levels, "/G2A")? | pin(&levels, "/G2B")?;
                let y = chips.decoder(a, off);
                for j in 0..8 {
                    set(&mut levels, &format!("/Y{j}"), (y >> j) & 1)?;
                }
            }
            "74HC08" | "74HC04" => {
                let and = d.model == "74HC08";
                for j in 1..=if and { 4 } else { 6 } {
                    let a = pin(&levels, &format!("{j}A"))?;
                    let b = if and {
                        pin(&levels, &format!("{j}B"))?
                    } else {
                        0
                    };
                    let table = chips.pin_tables()[if and { 3 } else { 6 }];
                    set(&mut levels, &format!("{j}Y"), (table >> (a + 2 * b)) & 1)?;
                }
            }
            _ => return Err(format!("unsupported selection device {}", d.reference)),
        }
    }
    Ok(levels)
}
fn signals(prefix: &str, value: u8, n: usize) -> Levels {
    (0..n)
        .map(|i| (format!("{prefix}{i}"), (value >> i) & 1))
        .collect()
}

pub(super) fn opcode(
    catalog: &Catalog,
    refs: &HashSet<&String>,
    net: &Netlist,
    chips: &Chips,
) -> Result<[u8; 128], String> {
    let mut names = HashSet::new();
    let mut devices = vec![];
    for d in &net.chips {
        d.check(catalog)?;
        if d.section != "decode"
            || d.reference.is_empty()
            || refs.contains(&d.reference)
            || !names.insert(&d.reference)
        {
            return Err("duplicate reference or invalid decoder section".into());
        }
        devices.push(d);
    }
    let mut lut = [0; 128];
    for i in 0..128u8 {
        let l = settle(&devices, chips, signals("IR", i, 7))?;
        let mut class = 0;
        for c in CLASSES {
            match l.get(&format!("OP{c:02X}_N")) {
                Some(1) => (),
                Some(0) if class == 0 => class = c,
                _ => return Err(format!("missing or conflicting opcode outputs for {i:#x}")),
            }
        }
        if class != if CLASSES.contains(&i) { i } else { 0 } {
            return Err(format!("opcode pin test failed at {i:#x}"));
        }
        lut[i as usize] = class;
    }
    Ok(lut)
}

// Each 574 row and each 245 group must provide exactly one path per bit.
// Remove matched paths so missing, extra and duplicate packages all fail.
type Paths = HashSet<[String; 6]>;
fn check_paths(mut paths: Paths) -> Result<(), String> {
    let mut require = |section: &str, model: &str, enable: &str, ctl: &str, a: &str, y: &str| {
        if paths.remove(&[section, model, enable, ctl, a, y].map(str::to_owned)) {
            Ok(())
        } else {
            Err(format!(
                "missing {section} {model} path {a} -> {y}, {enable} / {ctl}"
            ))
        }
    };
    for i in 0..32 {
        let data = format!("D{i}");
        let rb = format!("RB{i}");
        require(
            "bus",
            "74HC245",
            &format!("OE{}_N", i / 8),
            "DIR",
            &data,
            &format!("DB{i}"),
        )?;
        require("regfile", "74HC245", "ROW0_N", "VCC", "GND", &rb)?;
        for r in 1..32 {
            require(
                "regfile",
                "74HC574",
                &format!("ROW{r}_N"),
                &format!("X{r}_CLK"),
                &data,
                &rb,
            )?;
        }
        for (section, source, dest) in [
            ("regfile", "ALATCH", "A"),
            ("regfile", "BLATCH", "B"),
            ("control_regs", "D", "PC"),
            ("control_regs", "D", "IR"),
        ] {
            require(
                section,
                "74HC574",
                "GND",
                &format!("{dest}_CLK"),
                &format!("{source}{i}"),
                &format!("{dest}{i}"),
            )?;
        }
        for (src, en) in [
            ("RESULT", "ALU_OE_N"),
            ("RB", "STORE_OE_N"),
            ("PC", "PC_OE_N"),
        ] {
            require(
                "writeback",
                "74HC245",
                en,
                "VCC",
                &format!("{src}{i}"),
                &data,
            )?;
        }
        for (section, sel, a, b, y) in [
            ("regfile", "ASRC_PC", "RB", "PC", "ALATCH"),
            ("regfile", "BSRC_IMM", "RB", "IMM", "BLATCH"),
            ("control_regs", "FETCH", "RESULT", "PC", "ADDR"),
        ] {
            require(
                section,
                "74HC157",
                sel,
                &format!("{a}{i}"),
                &format!("{b}{i}"),
                &format!("{y}{i}"),
            )?;
        }
    }
    for i in 0..5 {
        require(
            "regfile",
            "74HC574",
            "GND",
            "WADDR_CLK",
            &format!("WSEL{i}"),
            &format!("WA{i}"),
        )?;
    }
    for (a, y) in [("WRITE_EN", "WEN_Q"), ("GND", "NC_W6"), ("GND", "NC_W7")] {
        require("regfile", "74HC574", "GND", "WADDR_CLK", a, y)?;
    }
    if paths.is_empty() {
        Ok(())
    } else {
        Err("unexpected fabric path".into())
    }
}

pub(super) fn registers(net: &Netlist, chips: &Chips) -> Result<[[usize; 32]; 2], String> {
    let mut paths = Paths::new();
    let mut devices = vec![];
    for d in &net.chips {
        if matches!(d.section.as_str(), "alu" | "result") {
            continue;
        }
        let mut add = |e: &str, c: &str, a: &str, y: &str| -> Result<(), String> {
            if paths.insert(
                [
                    d.section.as_str(),
                    d.model.as_str(),
                    d.net(e)?,
                    d.net(c)?,
                    d.net(a)?,
                    d.net(y)?,
                ]
                .map(str::to_owned),
            ) {
                Ok(())
            } else {
                Err(format!("duplicate path at {}", d.reference))
            }
        };
        match d.model.as_str() {
            "74HC138" | "74HC04" if d.section == "regfile" => devices.push(d),
            "74HC574" => {
                for j in 1..=8 {
                    add("/OE", "CLK", &format!("{j}D"), &format!("{j}Q"))?
                }
            }
            "74HC245" => {
                for j in 1..=8 {
                    add("/OE", "DIR", &format!("A{j}"), &format!("B{j}"))?
                }
            }
            "74HC157" if d.net("/G")? == "GND" => {
                for j in 1..=4 {
                    add("SEL", &format!("{j}A"), &format!("{j}B"), &format!("{j}Y"))?
                }
            }
            _ => return Err(format!("unexpected fabric device {}", d.reference)),
        }
    }
    check_paths(paths)?;
    let mut rows = [[0; 32]; 2];
    for i in 0..32u8 {
        for w in 0..32u8 {
            for mode in 0..8 {
                let mut input = signals("RSEL", i, 5);
                input.extend(signals("WA", w, 5));
                input.insert("READ_EN".into(), mode & 1);
                input.insert("WEN_Q".into(), (mode >> 1) & 1);
                input.insert("WCLK".into(), mode >> 2);
                let l = settle(&devices, chips, input)?;
                for j in 0..32 {
                    let read = l
                        .get(&format!("ROW{j}_N"))
                        .ok_or("missing register read enable")?;
                    let write = l
                        .get(&format!("WRITE{j}_N"))
                        .ok_or("missing register write enable")?;
                    if (*read == 0) != (j == i && mode & 1 == 1)
                        || (*write == 0) != (j == w && mode & 6 == 6)
                        || (j != 0 && l.get(&format!("X{j}_CLK")) != Some(&(1 ^ write)))
                    {
                        return Err(format!("row decoder failed x{j}"));
                    }
                    if *read == 0 {
                        rows[0][i as usize] = j as usize
                    }
                    if *write == 0 {
                        rows[1][w as usize] = j as usize
                    }
                }
            }
        }
    }
    Ok(rows)
}

// These pins are driven by the TTL32 control model or the instruction
// register. A missing declaration must not hide a short to a model input.
fn check_inputs(net: &Netlist, controls: &[&str], buses: &[(&str, usize)]) -> Result<(), String> {
    let inputs: HashSet<_> = net.ports.inputs.iter().map(String::as_str).collect();
    let require = |name: &str| {
        if inputs.contains(name) {
            Ok(())
        } else {
            Err(format!("missing {} input {name}", net.format))
        }
    };
    for name in controls {
        require(name)?;
    }
    for &(prefix, width) in buses {
        for bit in 0..width {
            require(&format!("{prefix}{bit}"))?;
        }
    }
    Ok(())
}

// Combinational outputs are always active. Reserve all D, DB, RB and
// clocked Q signals for the separately checked tristate/register paths.
// Also reject a short between otherwise independent combinational sections.
pub(super) fn drivers(net: &Netlist, dec: &Netlist) -> Result<(), String> {
    check_inputs(
        net,
        &[
            "SUB",
            "LEFT",
            "ARITH",
            "READ_EN",
            "WRITE_EN",
            "WADDR_CLK",
            "WCLK",
            "A_CLK",
            "B_CLK",
            "ASRC_PC",
            "BSRC_IMM",
            "IR_CLK",
            "PC_CLK",
            "FETCH",
            "ALU_OE_N",
            "STORE_OE_N",
            "PC_OE_N",
            "DIR",
            "OE0_N",
            "OE1_N",
            "OE2_N",
            "OE3_N",
        ],
        &[("OP", 3), ("RSEL", 5), ("WSEL", 5), ("IMM", 32)],
    )?;
    check_inputs(dec, &[], &[("IR", 7)])?;
    let mut active = HashSet::new();
    let mut reserved = HashSet::from(["VCC", "GND"]);
    for d in net.chips.iter().chain(&dec.chips) {
        for (pin, name) in &d.pins {
            let output = match d.model.as_str() {
                "74HC245" => {
                    if pin.starts_with('B') || (d.section == "bus" && pin.starts_with('A')) {
                        reserved.insert(name);
                    }
                    continue;
                }
                "74HC574" => {
                    if pin.ends_with('Q') {
                        reserved.insert(name);
                    }
                    continue;
                }
                "74HC283" => pin.starts_with('S') || pin == "COUT",
                "74HC138" => pin.starts_with("/Y"),
                _ => pin.ends_with('Y'),
            };
            if output && !active.insert(name.as_str()) {
                return Err(format!("conflicting active drivers on {name}"));
            }
        }
    }
    if let Some(name) = net
        .ports
        .inputs
        .iter()
        .find(|n| active.contains(n.as_str()))
    {
        return Err(format!("active output drives external input {name}"));
    }
    if let Some(name) = active.intersection(&reserved).next() {
        return Err(format!("active output shorts a reserved net {name}"));
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    fn fixture() -> (Netlist, Netlist) {
        let net = include_bytes!("../../../examples/ttl32/hardware/pin-netlist.json");
        let dec = include_bytes!("../../../examples/ttl32/hardware/decode.json");
        (
            serde_json::from_slice(net).unwrap(),
            serde_json::from_slice(dec).unwrap(),
        )
    }

    #[test]
    fn required_inputs_cannot_be_removed_to_hide_a_short() {
        let (mut net, mut dec) = fixture();
        drivers(&net, &dec).unwrap();
        dec.ports.inputs.retain(|n| n != "IR6");
        assert!(drivers(&net, &dec).unwrap_err().contains("input IR6"));
        dec.ports.inputs.push("IR6".into());
        net.ports.inputs.retain(|n| n != "STORE_OE_N");
        assert!(
            drivers(&net, &dec)
                .unwrap_err()
                .contains("input STORE_OE_N")
        );
    }

    #[test]
    fn decoder_output_cannot_short_alu_bus_or_control_nets() {
        let (net, mut dec) = fixture();
        let index = dec.chips.iter().position(|d| d.model == "74HC08").unwrap();
        for (name, expected) in [
            ("ADDB0", "conflicting active drivers"),
            ("D0", "reserved net"),
            ("STORE_OE_N", "external input"),
        ] {
            *dec.chips[index].pins.get_mut("1Y").unwrap() = name.into();
            let error = drivers(&net, &dec).unwrap_err();
            assert!(error.contains(expected) && error.contains(name), "{error}");
        }
    }
}
