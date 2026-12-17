use circuitcraft::study;
use std::io::{self, Read, Write};
use std::process::ExitCode;

const USAGE: &str = "Usage: circuitcraft <solve|check> <file.cir|->\n       circuitcraft <study|check-study> <request.json|->\nWrites a result or validation JSON report to stdout.";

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
        [cmd, path]
            if cmd == "solve" || cmd == "check" || cmd == "study" || cmd == "check-study" =>
        {
            path
        }
        _ => return Err(USAGE.into()),
    };
    let input: Box<dyn Read> = if path == "-" {
        Box::new(io::stdin())
    } else {
        Box::new(std::fs::File::open(path).map_err(|e| format!("{path:?}: {e}"))?)
    };
    let limit = if args[0] == "study" || args[0] == "check-study" {
        study::MAX_REQUEST_BYTES
    } else {
        circuitcraft::MAX_INPUT_BYTES
    };
    let mut request = String::new();
    input
        .take(limit as u64 + 1)
        .read_to_string(&mut request)
        .map_err(|e| format!("reading input: {e}"))?;

    let mut out = io::BufWriter::new(io::stdout().lock());
    if args[0] == "check-study" {
        serde_json::to_writer(&mut out, &study::check(&request)?)
    } else if args[0] == "study" {
        serde_json::to_writer(&mut out, &study::solve(&request)?)
    } else if args[0] == "check" {
        serde_json::to_writer(&mut out, &circuitcraft::check(&request)?)
    } else {
        serde_json::to_writer(&mut out, &circuitcraft::solve(&request)?)
    }
    .map_err(|e| e.to_string())?;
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
