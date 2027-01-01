//! Wire-level discovery. Package versions alone cannot distinguish two builds
//! made from different revisions of the same preview.
use serde_json::{Value, json};

pub fn capabilities() -> Value {
    json!({
        "format":"circuitcraft.capabilities/1",
        "product":"circuitcraft",
        "version":env!("CARGO_PKG_VERSION"),
        "commands":{
            "calibrate":"circuitcraft.calibration/1",
            "verify":"circuitcraft.verification/1",
            "solve":"circuitcraft.result/1", "check":"circuitcraft.check/1",
            "trace":"circuitcraft.trace/1", "check-trace":"circuitcraft.trace-check/1",
            "study":"circuitcraft.study/1", "check-study":"circuitcraft.study-check/1",
            "mixed":"circuitcraft.mixed/1", "check-mixed":"circuitcraft.mixed-check/1",
            "spectrum":"circuitcraft.spectrum/1","periodic":"circuitcraft.periodic/1",
            "stability":"circuitcraft.stability/1","rv32":"circuitcraft.rv32.result/1"
        },
        "analysis":["op","dc","ac","tran","noise"],
        "matrix":["auto","dense","sparse"],
        "limits":{
            "max_unknowns":crate::MAX_UNKNOWNS, "dense_unknowns":crate::DENSE_LIMIT,
            "netlist_bytes":crate::MAX_INPUT_BYTES, "request_bytes":crate::study::MAX_REQUEST_BYTES,
            "calibration_bytes":crate::calibration::MAX_REQUEST_BYTES,
            "max_points":crate::axis::MAX_POINTS
        }
    })
}
