//! Exercise the public TTL32 fixture without downloading a kernel or building a guest.
use serde_json::Value;
use std::fs;
use std::path::{Path, PathBuf};
use std::process::{Command, Output};
use std::time::{SystemTime, UNIX_EPOCH};

fn smoke() -> PathBuf {
    Path::new(env!("CARGO_MANIFEST_DIR")).join("examples/ttl32/smoke.json")
}

fn run(project: &Path) -> Output {
    Command::new(env!("CARGO_BIN_EXE_circuitcraft"))
        .current_dir(std::env::temp_dir())
        .arg("rv32")
        .arg(project)
        .output()
        .unwrap()
}

#[test]
fn ttl32_runs_outside_the_repository_and_splits_unaligned_words() {
    let output = run(&smoke());
    assert!(
        output.status.success(),
        "{}",
        String::from_utf8_lossy(&output.stderr)
    );
    let result: Value = serde_json::from_slice(&output.stdout).unwrap();
    assert_eq!(result["format"], "circuitcraft.rv32.result/1");
    assert_eq!(result["passed"], true);
    assert_eq!(result["uart"], "TTL32_OK\n");
    assert_eq!(result["halt"], "poweroff");
    assert_eq!(result["power"], 0x5555);
    assert_eq!(result["profile"]["harts"], 1);
    assert_eq!(result["profile"]["data_bus_bits"], 32);
    assert_eq!(result["profile"]["alu"], "pin-netlist");
    assert_eq!(result["wiring"]["alu_result_packages"], 149);
    assert_eq!(result["wiring"]["fabric_packages"], 201);
    assert_eq!(result["wiring"]["decoder_packages"], 5);
    assert_eq!(result["cpu"]["mul_div"], 1);
    assert_eq!(result["traps"], 0);
    assert_eq!(result["retired"], 63);
    for reg in [7, 28, 30] {
        assert_eq!(result["registers"][reg], 74 * 32);
    }
    assert_eq!(result["bus"]["split"], 2);
    assert_eq!(result["bus"]["beats"], 87);

    // 0x0940 at offset 3 spans the high byte and three low bytes of the next word.
    let trace = result["trace"].as_array().unwrap();
    for (index, write) in [(7, true), (10, false)] {
        let pair = &trace[index..index + 2];
        assert_eq!(pair[0]["step"], pair[1]["step"]);
        for beat in pair {
            assert_eq!(beat["write"], write);
        }
        assert_eq!(pair[0]["address"], 0x8000_1000u32);
        assert_eq!(pair[0]["byte_enable"], 0b1000);
        assert_eq!(pair[0]["data"], 0x4000_0000);
        assert_eq!(pair[1]["address"], 0x8000_1004u32);
        assert_eq!(pair[1]["byte_enable"], 0b0111);
        assert_eq!(pair[1]["data"], 0x09);
    }
}

struct Scratch(PathBuf);

impl Drop for Scratch {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(&self.0);
    }
}

#[test]
fn ttl32_rejects_a_corrupted_image_before_simulation() {
    let nonce = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap()
        .as_nanos();
    let dir = std::env::temp_dir().join(format!("ttl32-{}-{nonce}", std::process::id()));
    fs::create_dir(&dir).unwrap();
    let scratch = Scratch(dir);
    let source = smoke();
    let root = source.parent().unwrap();
    let mut project: Value = serde_json::from_slice(&fs::read(&source).unwrap()).unwrap();
    for key in ["parts", "netlist", "decoder"] {
        let file = &mut project["wiring"][key]["file"];
        *file = Value::from(root.join(file.as_str().unwrap()).to_str().unwrap());
    }
    let library = &mut project["library"]["file"];
    *library = Value::from(root.join(library.as_str().unwrap()).to_str().unwrap());
    let mut bytes = fs::read(root.join(project["image"]["file"].as_str().unwrap())).unwrap();
    bytes[0] ^= 1;
    fs::write(scratch.0.join("bad.bin"), bytes).unwrap();
    project["image"]["file"] = Value::from("bad.bin");
    let path = scratch.0.join("smoke.json");
    fs::write(&path, serde_json::to_vec(&project).unwrap()).unwrap();

    let output = run(&path);
    assert!(!output.status.success());
    assert!(output.stdout.is_empty());
    let error: Value = serde_json::from_slice(&output.stderr).unwrap();
    assert_eq!(error["error"], "digest mismatch for bad.bin");
}
