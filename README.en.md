# CircuitCraft

[简体中文](README.md) · [Install](INSTALL.md) · [Contribute](CONTRIBUTING.md) · [Website](https://pcbcraft.ai/en/) · [Releases](https://github.com/xingxingRealzyx/circuitcraft/releases)

CircuitCraft is a Rust library and command-line circuit solver. It reads a documented subset of SPICE and produces JSON reports for operating points, DC sweeps, small-signal AC, transients and noise. It runs locally without a separate SPICE engine, desktop application or component catalog.

The development CLI supports [RV32 and 74HC functional simulation](docs/digital.md). The [TTL32 example](examples/ttl32/) runs a bare-metal program on an autonomous 74HC pin netlist. The [64 MiB SRAM and parallel NOR configuration](examples/ttl32/README.md#linux-扩展板) runs the no-MMU Linux kernel on the pin netlist. The 500 kHz dual-read board reaches a Buildroot shell with a 20 Hz kernel and the original root filesystem. The pinned 100 Hz image still stalls in the periodic timer handler. The optional [peripheral board](examples/ttl32/PERIPHERALS.md) adds 32 GPIO lines, SPI storage, I²C, PS/2 keyboard input and a VGA daughterboard. The Rust functional simulator runs separately.

The development CLI includes [numerical verification](docs/verification.md). Run `circuitcraft verify examples/orion-reset.cir` to inspect current balance, element equations, dense and sparse agreement, transient refinement and charge conservation. Exit code 2 preserves a failing JSON report. Read `status` even on exit 0 because coverage may be partial.

Use `circuitcraft calibrate examples/calibration/rc-step.json` for [single-component fitting](docs/calibration.md) with reserved validation observations. The CSV adapter records measurement units and source digests. All supplied examples use synthetic data. Exit 2 keeps a diagnostic report for a failed or inconclusive fit.

[Desktop qualification](docs/qualification.md) runs the extracted native preview through calibration, numerical failure controls and both matrix backends. Supply a local ngspice binary for independent comparisons. The reports distinguish simulation coverage from measured hardware evidence.

## macOS workbench from source

On a Mac with the command line developer tools and Rust installed, run `bash app/build.sh` followed by `open target/desktop/CircuitCraft.app`. This [local development build](docs/desktop.md) bundles the solver and 16 examples. Inspect waveforms with two cursors, measure spectra, compare runs and view [long mixed-signal captures](docs/mixed.md). Select **Verify** after a netlist solve to inspect coverage and jump to a failing sample with cursor A. A matching PCBCraft build can open a read-only probe snapshot and receive a selected probe back. The desktop app is separate from the 0.6.0 preview archive.

## Desktop preview verification

The [internal desktop build](docs/desktop-delivery.md) checks the bundled solver with `--capabilities` and binds reports to the input hash. The [quick start](release/QUICKSTART.md) covers offline checks, isolated installation and rollback. Apple silicon has been tested locally. The Windows x64 workbench has been cross-compiled and still needs native WebView2 and installation testing.

## Development CLI

Build the current source for the commands below. The released 0.6.0 preview and desktop integration have separate feature sets.

- [Power and probes](docs/power.md) covers SIN and PULSE, voltage-controlled switches, lossless T lines, G and H sources, transient initial voltages and `periodic` forced settling. Use `check-trace` and `trace` to save selected transient probes. [Gear integration](docs/gear.md) is opt-in for stiff switching circuits. It supports a maximum internal step independent of the output grid. The [TPS62162 regression](docs/vendor-startup.md) compares native traces with a smaller step and a separate ngspice reference using a local vendor file.
- [Magnetics](docs/magnetics.md) describes the reversible saturation model, bias-dependent inductance and an illustrative frequency-dependent winding loss network.
- [Subcircuits](docs/subcircuits.md) support scoped parameters, continuations, F and H sources, and [E/G expressions including TABLE, ABS and quadratic POLY(2)](docs/behavior.md).
- [Power precision](docs/power-precision.md) covers Gear step windows, periodic loss accounting, return-ratio measurements and six more TI candidates. The [catalog regression](docs/power-catalog.md) checks 113 engineering models and three interfaces. Separately, 18 original templates have passed vendor-model comparisons across batches. The [TPS63000 optimizer](docs/power-optimizer.md) keeps unqualified variants on hold.
- [Fourth power batch](docs/power-devices.md) checks five applications, runs tolerance sweeps and measures loop response using switched transients. [Protection](docs/power-protection.md) and [system-level supply tests](docs/power-tree.md) track engineering approximations separately.
- [Power template checks](docs/power-templates.md) measure isolated passive networks. The [vendor batch](docs/power-vendors.md) covers thirteen power circuits using local candidate bindings. Ten use two native Gear runs and two ngspice 47 KLU step limits. The TPS63000 startup exceeds the peak limit. A 47 pF feedforward capacitor improves nominal startup, but four external stress runs exceed the ripple budget. The batch produces a CSV per template set and can remeasure earlier runs while solving additional cases. It can also remeasure [archived TPS62162 results](docs/vendor-startup.md). Obtain authorized model files separately.
- [Semiconductor models](docs/semiconductor-p2.md) add optional continuous MOS inversion, body-diode charge storage and bidirectional BJT high injection. [Analog front ends](docs/analog.md) provide slew-limited amplifiers, comparators, instrumentation amplifiers and sampling switches through `.use analog`.
- [Parameter studies](docs/study.md) support correlated tolerances, active parameter drift, threshold crossing times, finite worst-case grids and parallel evaluation. [Transient capture](docs/power.md) can retain a window and its extrema over up to one million grid points.
- [Signal-chain verification](tools/verify_signal_chain.py) uses repository examples. A separate [development-board regression](docs/board-regression.md) validates local component bindings and selected passive networks on a private board.
- [Mixed transients](docs/mixed.md) sample the analog solution and feed clocked logic back through finite-slope sources. [Spectrum](docs/spectrum.md) measures FFT bins, THD, THD+N, SINAD, ENOB and two-tone intermodulation. [Stability](docs/stability.md) estimates margins from an explicitly opened feedback loop.

Run `python3 -B tools/verify_advanced.py --bin target/release/circuitcraft` after building. Use `--matrix sparse` to repeat with the sparse backend.

## Solve your first circuit

For the Apple silicon preview, follow the [installation guide](INSTALL.md). To build the CLI from source on macOS or Linux, use Git and Rust 1.88 or newer with Cargo. The first build fetches the dependencies pinned in `Cargo.lock`.

```sh
git clone https://github.com/xingxingRealzyx/circuitcraft.git
cd circuitcraft
cargo build --release --locked
target/release/circuitcraft solve - <<'NETLIST'
Resistor divider
V1 in 0 3.3
R1 in out 10k
R2 out 0 10k
.op
.end
NETLIST
```

The first analysis contains `voltages_v.out` with one value of **1.65 V**. Current is positive into the first terminal, so the supply reports approximately −165 µA.

## Inspect and run a transient

```sh
target/release/circuitcraft check examples/orion-reset.cir
target/release/circuitcraft solve examples/orion-reset.cir > target/reset.json
```

The [reset fixture](examples/orion-reset.cir) charges 1 µF through 10 kΩ from a supply that ramps to 3.3 V in 100 µs. The last entry in `analyses` is a transient with 5,001 samples. The last point of `voltages_v.RESET` is approximately **3.27765 V at 50 ms**. The circuit omits chip loading and logic thresholds.

`check` inspects structure, sizes and sample budgets. A valid input may still have a singular matrix or fail to converge during `solve`. The CLI accepts a filename or `-` for standard input. Failures return a nonzero exit code and a diagnostic on standard error.

The development solver supports [forward and reverse BJT Early voltages](docs/bjt-early.md) and [current sensing in behavioral expressions](examples/analog/current-sense.cir). Use `I(Vsense)` inside an E or G expression to read an independent voltage source in the same scope.

## Inputs and reports

- Give the netlist a title on line one, use node `0` for ground and finish with `.end`. Use `1u` for 1 µF. Both `M` and `m` mean milli. Use `MEG` for a million.
- Supported elements include passive RLC, independent sources, voltage-controlled voltage sources, diodes, level-1 MOSFETs, bipolar transistors, a single-pole op-amp and [hierarchical subcircuits](docs/subcircuits.md). Check [charge and switching models](docs/charge.md) before interpreting device waveforms. External model includes, arbitrary vendor syntax and control scripts are unsupported.
- The development source supports level-1 MOS body conduction with bulk tied to source. Specify `IS` in amperes, or `JS` in A/m² with positive `AD` and `AS` in m². Omit both model parameters to preserve the earlier behavior. The model omits body-diode reverse recovery and breakdown.
- A `circuitcraft.result/1` report lists analyses in input order. The horizontal coordinates are `values` for DC, `frequency_hz` for AC and `time_s` for transients. AC samples are real/imaginary pairs. [Noise reports](docs/noise.md) include spectra and integrated contributions.
- The [matrix backend](docs/matrix.md) selects dense solving up to 256 unknowns and sparse solving from 257 to 32,768 in the development build. Fill, work and recording limits also apply. The unknown count includes internal device states.

## Further examples

| Goal | Input | Command after building |
| --- | --- | --- |
| Check a body-diode clamp | [NMOS](examples/mos-body-n.cir) and [PMOS](examples/mos-body-p.cir) | `target/release/circuitcraft solve examples/mos-body-n.cir > target/clamp.json` |
| Inspect audio noise | [Preamp](examples/audio/preamp.cir) | `target/release/circuitcraft solve examples/audio/preamp.cir > target/noise.json` |
| Compare component tolerances | [Divider](examples/divider-study.json) | `target/release/circuitcraft study examples/divider-study.json > target/study.json` |
| Exercise sparse solving | [256-stage ladder](examples/sparse/rc-ladder.cir) | `target/release/circuitcraft check examples/sparse/rc-ladder.cir` |
| Clock the 74HC circuit | [TTL32](examples/ttl32/) | `python3 examples/ttl32/hardware.py` |
| Run the RV32 reference | [TTL32](examples/ttl32/) | `target/release/circuitcraft rv32 examples/ttl32/smoke.json > target/ttl32.json` |

For integration, call `circuitcraft::check` and `circuitcraft::solve` in Rust or use [PCBCraft schematic simulation](https://github.com/xingxingRealzyx/pcbcraft/blob/main/docs/circuit-simulation.md). The [parameter study guide](docs/study.md), [sparse benchmarks](docs/sparse-benchmark.md) and [noise comparisons](docs/noise-reference.md) describe the numerical checks and limits. The ngspice comparison tools are optional.

## Development and licensing

The `main` branch of [this public repository](https://github.com/xingxingRealzyx/circuitcraft) is the development branch for CircuitCraft. See [Contributing](CONTRIBUTING.md) for test commands and the review process. Use a small, redistributable example in public reports. Keep private projects, restricted supplier data and credentials out of issues and pull requests.

Original code is released under [GNU GPL version 3 only](LICENSE) (`GPL-3.0-only`), without warranty. Dependencies and third-party assets retain their own terms. See the [third-party notices](THIRD_PARTY_NOTICES.md). Separately obtained part libraries, models and datasets are outside this license.

[PCBCraft](https://github.com/xingxingRealzyx/pcbcraft) · [EMCraft](https://github.com/xingxingRealzyx/emcraft) · [ArrayCraft](https://github.com/xingxingRealzyx/arraycraft)
