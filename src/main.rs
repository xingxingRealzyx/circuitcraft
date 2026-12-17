use std::io::{self, Read, Write};
use std::process::ExitCode;

const USAGE: &str = "Usage: circuitcraft solve <file.cir|->\nReads a SPICE subset, writes a circuitcraft.result/1 JSON report to stdout.";

fn run() -> Result<(), String> {
    let args: Vec<_> = std::env::args_os().skip(1).collect();
    let path = match args.as_slice() {
        [v] if v == "--version" || v == "-V" => {
            println!("circuitcraft {}", env!("CARGO_PKG_VERSION"));
            return Ok(());
        }
        [h] if h == "--help" || h == "-h" => {
            println!("{USAGE}");
            return Ok(());
        }
        [cmd, path] if cmd == "solve" => path,
        _ => return Err(USAGE.into()),
    };
    let input: Box<dyn Read> = if path == "-" {
        Box::new(io::stdin())
    } else {
        Box::new(std::fs::File::open(path).map_err(|e| format!("{path:?}: {e}"))?)
    };
    let mut netlist = String::new();
    input
        .take(circuitcraft::MAX_INPUT_BYTES as u64 + 1)
        .read_to_string(&mut netlist)
        .map_err(|e| format!("reading netlist: {e}"))?;
    let result = circuitcraft::solve(&netlist)?;
    let mut out = io::BufWriter::new(io::stdout().lock());
    serde_json::to_writer(&mut out, &result).map_err(|e| e.to_string())?;
    writeln!(out)
        .and_then(|()| out.flush())
        .map_err(|e| e.to_string())
}

fn main() -> ExitCode {
    match run() {
        Ok(()) => ExitCode::SUCCESS,
        Err(error) => {
            eprintln!("{}", serde_json::json!({ "error": error }));
            ExitCode::FAILURE
        }
    }
}
