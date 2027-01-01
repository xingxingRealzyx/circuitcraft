//! The webview can request a known analysis, never a path or shell command.
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use std::{
    io::{self, Read, Seek, Write},
    path::Path,
    process::{Child, Command},
    sync::atomic::{AtomicBool, Ordering},
    thread,
    time::{Duration, Instant},
};

pub const MIB: u64 = 1024 * 1024;
pub const VERSION: &str = env!("CARGO_PKG_VERSION");
type Result<T> = io::Result<T>;
fn invalid() -> io::Error {
    io::Error::other("无效请求 / Invalid request")
}

pub fn read(source: impl Read, limit: u64) -> Result<String> {
    let mut text = String::new();
    source.take(limit + 1).read_to_string(&mut text)?;
    if text.len() as u64 > limit {
        return Err(io::Error::other("文件过大 / File too large"));
    }
    Ok(text)
}
pub fn write(path: &Path, text: &str) -> Result<()> {
    let mut temp = tempfile::NamedTempFile::new_in(path.parent().ok_or_else(invalid)?)?;
    temp.write_all(text.as_bytes())?;
    temp.as_file().sync_all()?;
    temp.persist(path)?;
    Ok(())
}
pub fn example(name: &str) -> bool {
    include_str!("../../examples.txt")
        .lines()
        .any(|s| s.rsplit('/').next() == Some(name))
}
pub fn appearance(p: &Value) -> Option<Value> {
    if !matches!(p["language"].as_str(), Some("en" | "zh"))
        || !matches!(p["theme"].as_str(), Some("system" | "light" | "dark"))
    {
        return None;
    }
    Some(json!({"theme":p["theme"],"language":p["language"]}))
}
fn label(v: &Value) -> bool {
    v.as_str().is_some_and(|s| {
        !s.trim().is_empty() && s.len() <= 2048 && !s.chars().any(char::is_control)
    })
}
pub fn snapshot(s: &str) -> Result<Value> {
    let p: Value = serde_json::from_str(s)?;
    let r = &p["result"];
    let kind = r["kind"].as_str().ok_or_else(invalid)?;
    let axis = r["axis"].as_array().ok_or_else(invalid)?;
    if s.len() as u64 > 24 * MIB
        || p["format"] != "circuitcraft.probes/1"
        || !label(&p["title"])
        || !label(&p["document_id"])
        || !label(&r["version"])
        || p["revision"].as_u64().is_none()
        || appearance(&p).is_none()
        || !p["fingerprint"]
            .as_str()
            .is_some_and(|v| v.len() == 64 && v.bytes().all(|b| b.is_ascii_hexdigit()))
        || !p["probes"].is_object()
        || !matches!(kind, "op" | "tran" | "dc" | "ac")
        || !(1..=100000).contains(&axis.len())
    {
        return Err(invalid());
    }
    let ticks = axis
        .iter()
        .map(Value::as_f64)
        .collect::<Option<Vec<_>>>()
        .ok_or_else(invalid)?;
    let reverse = kind == "dc" && ticks[0] > ticks[ticks.len() - 1];
    if (kind == "op" && ticks != [0.0])
        || (kind == "ac" && ticks[0] <= 0.0)
        || (kind == "tran" && ticks[0] != 0.0)
        || ticks
            .windows(2)
            .any(|t| if reverse { t[0] <= t[1] } else { t[0] >= t[1] })
    {
        return Err(invalid());
    }
    let mut found = false;
    for key in ["current", "voltage"] {
        if p["probes"][key].is_null() && r[key].is_null() {
            continue;
        }
        let data = r[key].as_array().ok_or_else(invalid)?;
        if !label(&p["probes"][key])
            || data.len() != axis.len()
            || !data.iter().all(|v| {
                if kind == "ac" {
                    v.as_array()
                        .is_some_and(|pair| pair.len() == 2 && pair.iter().all(Value::is_number))
                } else {
                    v.is_number()
                }
            })
        {
            return Err(invalid());
        }
        found = true;
    }
    if !found {
        return Err(invalid());
    }
    Ok(p)
}
pub fn focus(p: &Value, key: &str, name: &str) -> Result<Value> {
    if !matches!(key, "current" | "voltage") || p["probes"][key] != name {
        return Err(invalid());
    }
    Ok(json!({"probe":key,"name":name}))
}
fn allow(command: &str, matrix: &str, size: usize) -> bool {
    matches!(matrix, "auto" | "dense" | "sparse")
        && matches!(
            command,
            "solve"
                | "verify"
                | "trace"
                | "spectrum"
                | "study"
                | "mixed"
                | "periodic"
                | "stability"
        )
        && size as u64
            <= MIB
                * if matches!(command, "solve" | "verify") {
                    2
                } else {
                    6
                }
}
fn compatible(c: &Value, command: &str, matrix: &str, size: usize) -> bool {
    let format = match command {
        "solve" => "result",
        "verify" => "verification",
        _ => command,
    };
    let key = if matches!(command, "solve" | "verify") {
        "netlist_bytes"
    } else {
        "request_bytes"
    };
    allow(command, matrix, size)
        && c["product"] == "circuitcraft"
        && c["version"] == VERSION
        && c["format"] == "circuitcraft.capabilities/1"
        && c["commands"][command] == format!("circuitcraft.{format}/1")
        && c["matrix"]
            .as_array()
            .is_some_and(|a| a.iter().any(|v| v == matrix))
        && c["limits"][key].as_u64().is_some_and(|n| size as u64 <= n)
}

#[cfg(windows)]
fn over_budget(child: &Child) -> bool {
    use std::{ffi::c_void, os::windows::io::AsRawHandle};
    #[repr(C)]
    #[derive(Default)]
    struct Counters {
        size: u32,
        faults: u32,
        peak: usize,
        working: usize,
        rest: [usize; 6],
    }
    #[link(name = "kernel32")]
    unsafe extern "system" {
        fn K32GetProcessMemoryInfo(
            process: *mut c_void,
            counters: *mut Counters,
            bytes: u32,
        ) -> i32;
    }
    let n = size_of::<Counters>() as u32;
    let mut info = Counters {
        size: n,
        ..Default::default()
    };
    // Child owns this open process handle for the duration of the call.
    let read = unsafe { K32GetProcessMemoryInfo(child.as_raw_handle(), &mut info, n) };
    read != 0 && info.peak as u64 > 1024 * MIB
}
#[cfg(not(windows))]
fn over_budget(_: &Child) -> bool {
    false
}

fn invoke(
    cli: &Path,
    args: &[&str],
    input: &str,
    stop: &AtomicBool,
    seconds: u64,
    max_bytes: u64,
) -> Result<String> {
    let mut stdin = tempfile::tempfile()?;
    stdin.write_all(input.as_bytes())?;
    stdin.rewind()?;
    let mut out = tempfile::tempfile()?;
    let mut err = tempfile::tempfile()?;
    let mut cmd = Command::new(cli);
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        cmd.creation_flags(0x08000000);
    }
    if stop.load(Ordering::Acquire) {
        return Err(io::Error::other("已取消 / Cancelled"));
    }
    let mut child = cmd
        .args(args)
        .stdin(stdin)
        .stdout(out.try_clone()?)
        .stderr(err.try_clone()?)
        .spawn()?;
    let deadline = Instant::now() + Duration::from_secs(seconds);
    let status = (|| loop {
        if stop.load(Ordering::Acquire) {
            return Err(io::Error::other("已取消 / Cancelled"));
        }
        if Instant::now() >= deadline {
            return Err(io::Error::other("求解超时 / Solver timeout"));
        }
        if out.metadata()?.len() > max_bytes || err.metadata()?.len() > MIB || over_budget(&child) {
            return Err(io::Error::other("超出资源限制 / Resource limit exceeded"));
        }
        if let Some(status) = child.try_wait()? {
            break Ok(status);
        }
        thread::sleep(Duration::from_millis(15));
    })()
    .inspect_err(|_| {
        let _ = child.kill();
        let _ = child.wait();
    })?;
    // Only verify exits with 2 for a completed report with numerical violations.
    let audit = args.first() == Some(&"verify");
    if !(status.success() || audit && status.code() == Some(2)) {
        err.rewind()?;
        let msg = read(err, MIB)?;
        return Err(io::Error::other(if msg.trim().is_empty() {
            "求解失败 / Solver failed".into()
        } else {
            msg
        }));
    }
    out.rewind()?;
    let text = read(out, max_bytes)?;
    if audit {
        let doc: Value = serde_json::from_str(&text).map_err(|_| invalid())?;
        if doc["format"] != "circuitcraft.verification/1"
            || !matches!(
                (status.code(), doc["status"].as_str()),
                (Some(0), Some("pass" | "partial" | "not_checked")) | (Some(2), Some("fail"))
            )
        {
            return Err(invalid());
        }
    }
    Ok(text)
}
pub fn run(cli: &Path, p: &Value, stop: &AtomicBool) -> Result<Value> {
    let command = p["name"].as_str().ok_or_else(invalid)?;
    let matrix = p["matrix"].as_str().ok_or_else(invalid)?;
    let input = p["text"].as_str().ok_or_else(invalid)?;
    if !allow(command, matrix, input.len()) {
        return Err(invalid());
    }
    let profile = invoke(cli, &["--capabilities"], "", stop, 5, 65535)?;
    if !compatible(
        &serde_json::from_str(&profile)?,
        command,
        matrix,
        input.len(),
    ) {
        return Err(io::Error::other(
            "工作台与求解器不兼容 / Incompatible solver",
        ));
    }
    let text = invoke(
        cli,
        &[command, "--matrix", matrix, "-"],
        input,
        stop,
        if command == "verify" { 1500 } else { 300 },
        96 * MIB,
    )?;
    let digest = format!("{:x}", Sha256::digest(input.as_bytes()));
    let result_digest = if command == "solve" {
        let payload = text.strip_suffix('\n').unwrap_or(&text);
        let payload = payload.strip_suffix('\r').unwrap_or(payload);
        format!("{:x}", Sha256::digest(payload.as_bytes()))
    } else {
        String::new()
    };
    Ok(
        json!({"text":text,"version":VERSION,"digest":digest,"resultDigest":result_digest,"status":"ok"}),
    )
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn ac_snapshot_and_focus() {
        let p = json!({"format":"circuitcraft.probes/1","title":"test","document_id":"d","revision":2,
          "language":"zh","theme":"dark","fingerprint":"a".repeat(64),"probes":{"voltage":"N"},
          "result":{"version":"x","kind":"ac","axis":[1,2],"voltage":[[1,0],[0,0]]}});
        assert_eq!(snapshot(&p.to_string()).unwrap(), p);
        assert_eq!(focus(&p, "voltage", "N").unwrap()["name"], "N");
        assert!(focus(&p, "current", "N").is_err());
        for (key, v) in [
            ("axis", json!([1, 1])),
            ("axis", json!([0, 1])),
            ("voltage", json!([1, 2])),
            ("current", json!([1, 2])),
        ] {
            let mut bad = p.clone();
            bad["result"][key] = v;
            assert!(snapshot(&bad.to_string()).is_err());
        }
    }
    #[test]
    fn package_files() {
        let dir = tempfile::tempdir().unwrap();
        let path = dir.path().join("test.cir");
        write(&path, "1").unwrap();
        write(&path, "2").unwrap();
        assert_eq!(read(std::fs::File::open(path).unwrap(), 1).unwrap(), "2");
        assert!(read("ab".as_bytes(), 1).is_err());
        assert!(example("driver.cir") && !example("../driver.cir"));
    }
    #[test]
    fn restrict_cli() {
        let c = json!({"format":"circuitcraft.capabilities/1","product":"circuitcraft","version":VERSION,
            "commands":{"solve":"circuitcraft.result/1"},"limits":{"netlist_bytes":5},"matrix":["auto"]});
        assert!(compatible(&c, "solve", "auto", 5));
        assert!(!compatible(&c, "solve", "sparse", 5));
        assert!(!compatible(&c, "solve", "auto", 6));
        assert!(!compatible(&c, "trace", "auto", 5));
        assert!(!allow("--version", "auto", 0));
        assert!(
            run(
                Path::new("missing"),
                &json!({"name":"solve","text":"x","matrix":"auto"}),
                &AtomicBool::new(true)
            )
            .unwrap_err()
            .to_string()
            .contains("Cancelled")
        );
    }
    #[test]
    fn real_solver_if_configured() {
        if let Some(path) = std::env::var_os("CRAFT_SOLVER_TEST") {
            let r=run(Path::new(&path),&json!({"name":"solve","matrix":"auto","text":include_str!("../../../examples/orion-reset.cir")}),&AtomicBool::new(false)).unwrap();
            let answer: Value = serde_json::from_str(r["text"].as_str().unwrap()).unwrap();
            assert_eq!(answer["version"], VERSION);
            assert_eq!(answer["input_sha256"], r["digest"]);
            let verify = |deck: &str| {
                run(
                    Path::new(&path),
                    &json!({"name":"verify","matrix":"auto","text":deck}),
                    &AtomicBool::new(false),
                )
                .map(|v| serde_json::from_str::<Value>(v["text"].as_str().unwrap()).unwrap())
            };
            let audit = verify(include_str!("../../../examples/orion-reset.cir")).unwrap();
            assert_eq!(audit["result_sha256"], r["resultDigest"]);
            assert_eq!(audit["status"], "pass");
            let bad = "precision\nVref lo 0 1e9\nV1 in lo PWL(0 0 1m 1m)\nR1 in a 1k\nC1 a lo 1u\n.tran 10u 1m\n.end";
            assert_eq!(verify(bad).unwrap()["status"], "fail");
            assert!(verify("floating\nI1 a 0 1\n.op\n.end").is_err());
            assert!(!allow("verify", "auto", 2 * MIB as usize + 1));
        }
    }
}
