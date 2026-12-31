mod rv32_cli;
use circuitcraft::{Backend, study};
use std::io::{self, Read, Write};
use std::process::ExitCode;

const USAGE: &str = "Usage: circuitcraft --capabilities | --version\n       circuitcraft <solve|check> [--matrix auto|dense|sparse] <file.cir|->\n       circuitcraft <trace|check-trace|study|check-study|mixed|check-mixed|spectrum|stability|periodic> [--matrix auto|dense|sparse] <request.json|->\n       circuitcraft rv32 <project.json>\nWrites a result or validation JSON report to stdout.";

fn run() -> Result<(), String> {
    let args: Vec<_> = std::env::args_os().skip(1).collect();
    let (cmd, path, backend) = match args.as_slice() {
        [v] if v == "--version" || v == "-V" => {
            println!("circuitcraft {}", env!("CARGO_PKG_VERSION"));
            return Ok(());
        }
        [v] if v == "--capabilities" => {
            let mut stdout = io::stdout().lock();
            return writeln!(stdout, "{}", circuitcraft::capabilities()).map_err(|e| e.to_string());
        }
        [h] if h == "--help" || h == "-h" => {
            println!("{USAGE}");
            return Ok(());
        }
        [cmd, path] if cmd == "rv32" => return rv32_cli::run(path.as_ref()),
        [cmd, path] => (cmd, path, Backend::Auto),
        [cmd, flag, value, path] if flag == "--matrix" => {
            let backend = match value.to_str() {
                Some("auto") => Backend::Auto,
                Some("dense") => Backend::Dense,
                Some("sparse") => Backend::Sparse,
                _ => return Err("invalid --matrix backend; expected auto, dense or sparse".into()),
            };
            (cmd, path, backend)
        }
        _ => return Err(USAGE.into()),
    };
    if !matches!(
        cmd.to_str(),
        Some(
            "solve"
                | "check"
                | "trace"
                | "check-trace"
                | "study"
                | "check-study"
                | "mixed"
                | "check-mixed"
                | "spectrum"
                | "stability"
                | "periodic"
        )
    ) || path == "--matrix"
    {
        return Err(USAGE.into());
    }
    let input: Box<dyn Read> = if path == "-" {
        Box::new(io::stdin())
    } else {
        Box::new(std::fs::File::open(path).map_err(|e| format!("{path:?}: {e}"))?)
    };
    let limit = if cmd != "solve" && cmd != "check" {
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
    if cmd == "trace" {
        serde_json::to_writer(
            &mut out,
            &circuitcraft::trace::solve_with_backend(&request, backend)?,
        )
    } else if cmd == "check-trace" {
        serde_json::to_writer(
            &mut out,
            &circuitcraft::trace::check_with_backend(&request, backend)?,
        )
    } else if cmd == "periodic" {
        serde_json::to_writer(
            &mut out,
            &circuitcraft::periodic::solve_with_backend(&request, backend)?,
        )
    } else if cmd == "stability" {
        serde_json::to_writer(
            &mut out,
            &circuitcraft::stability::solve_with_backend(&request, backend)?,
        )
    } else if cmd == "mixed" {
        serde_json::to_writer(
            &mut out,
            &circuitcraft::mixed::solve_with_backend(&request, backend)?,
        )
    } else if cmd == "check-mixed" {
        serde_json::to_writer(
            &mut out,
            &circuitcraft::mixed::check_with_backend(&request, backend)?,
        )
    } else if cmd == "spectrum" {
        serde_json::to_writer(
            &mut out,
            &circuitcraft::spectrum::solve_with_backend(&request, backend)?,
        )
    } else if cmd == "check-study" {
        serde_json::to_writer(&mut out, &study::check_with_backend(&request, backend)?)
    } else if cmd == "study" {
        serde_json::to_writer(&mut out, &study::solve_with_backend(&request, backend)?)
    } else if cmd == "check" {
        serde_json::to_writer(
            &mut out,
            &circuitcraft::check_with_backend(&request, backend)?,
        )
    } else {
        serde_json::to_writer(
            &mut out,
            &circuitcraft::solve_with_backend(&request, backend)?,
        )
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
