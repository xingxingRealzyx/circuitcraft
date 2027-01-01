use serde_json::Value;
use std::process::Command;
#[test]
fn discovery_is_one_bounded_record_without_input_or_environment_paths() {
    let app = env!("CARGO_BIN_EXE_circuitcraft");
    let output = Command::new(app).arg("--capabilities").output().unwrap();
    assert!(output.status.success() && output.stderr.is_empty());
    assert!(output.stdout.len() < 65536);
    assert_eq!(output.stdout.iter().filter(|b| **b == 10).count(), 1);
    let profile: Value = serde_json::from_slice(&output.stdout).unwrap();
    assert_eq!(profile, circuitcraft::capabilities());
    assert_eq!(profile["limits"]["max_unknowns"], 32768);
    assert_eq!(profile["format"], "circuitcraft.capabilities/1");
    let wrong = Command::new(app)
        .args(["--capabilities", "-"])
        .output()
        .unwrap();
    assert!(!wrong.status.success() && wrong.stdout.is_empty());
    let version = Command::new(app).arg("--version").output().unwrap();
    assert_eq!(
        String::from_utf8(version.stdout).unwrap().trim(),
        format!("circuitcraft {}", profile["version"].as_str().unwrap())
    );
}

#[test]
fn wire_names_match_the_actual_solver_for_every_analysis_family() {
    let profile = circuitcraft::capabilities();
    for (command, example) in [
        ("solve", "orion-reset.cir"),
        ("calibrate", "calibration/rc-step.json"),
        ("verify", "orion-reset.cir"),
        ("check", "orion-reset.cir"),
        ("trace", "power/trace.json"),
        ("check-trace", "power/trace.json"),
        ("study", "reliability/matched-divider.json"),
        ("check-study", "reliability/matched-divider.json"),
        ("mixed", "mixed/divider.json"),
        ("check-mixed", "mixed/divider.json"),
        ("spectrum", "spectrum/adc-quality.json"),
        ("periodic", "power/buck.json"),
        ("stability", "stability/three-pole.json"),
    ] {
        let r = Command::new(env!("CARGO_BIN_EXE_circuitcraft"))
            .arg(command)
            .arg(format!("examples/{example}"))
            .output()
            .unwrap();
        assert!(
            r.status.success(),
            "{command}: {}",
            String::from_utf8_lossy(&r.stderr)
        );
        let report: Value = serde_json::from_slice(&r.stdout).unwrap();
        assert_eq!(report["format"], profile["commands"][command]);
    }
}
