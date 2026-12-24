use circuitcraft::digital::{Input, Request, WiringBytes};
use std::{
    io::{Read, Write},
    path::Path,
};
pub fn run(path: &Path) -> Result<(), String> {
    let root = path.parent().ok_or("missing project directory")?;
    let project = read(path, circuitcraft::MAX_INPUT_BYTES)?;
    let req = Request::parse(std::str::from_utf8(&project).map_err(|_| "expected UTF-8 request")?)?;
    let load = |input: &Input, cap: usize| read(&root.join(&input.file), cap);
    let library = load(&req.library, 1024 * 1024)?;
    let image = load(&req.image, 64 * 1024 * 1024)?;
    let dtb = req
        .dtb
        .as_ref()
        .map(|d| load(d, 16384))
        .transpose()?
        .unwrap_or_default();
    let wiring = if let Some(w) = &req.wiring {
        Some((
            load(&w.parts, 1024 * 1024)?,
            load(&w.netlist, 4 * 1024 * 1024)?,
            load(&w.decoder, 1024 * 1024)?,
        ))
    } else {
        None
    };
    let out = req.run(
        &library,
        &image,
        &dtb,
        wiring
            .as_ref()
            .map(|(parts, netlist, decoder)| WiringBytes {
                parts,
                netlist,
                decoder,
            }),
    )?;
    let mut writer = std::io::BufWriter::new(std::io::stdout().lock());
    serde_json::to_writer(&mut writer, &out).map_err(|e| e.to_string())?;
    writeln!(writer)
        .and_then(|()| writer.flush())
        .map_err(|e| e.to_string())?;
    if out["passed"] == true {
        Ok(())
    } else {
        Err("simulation failed; see halt, missing_lines and bus in result".into())
    }
}

fn read(path: &Path, cap: usize) -> Result<Vec<u8>, String> {
    let mut bytes = Vec::new();
    std::fs::File::open(path)
        .and_then(|f| f.take(cap as u64 + 1).read_to_end(&mut bytes))
        .map_err(|e| format!("{}: {e}", path.display()))?;
    if bytes.len() > cap {
        return Err(format!("{} exceeds byte limit", path.display()));
    }
    Ok(bytes)
}
