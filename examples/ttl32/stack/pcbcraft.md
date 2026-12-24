# TTL32 native PCBCraft design trials

Use the installed PCBCraft library R17 and matching STEP supplement for the 1.27 mm IDC build. The DF40 study also works with R16. The library is private. This example stores generation code only. The native files under `results/` contain reviewed library snapshots and are for local use. Do not redistribute those snapshots.

Run from `examples/ttl32` after generating the hardware netlist, mechanical partition and connector pinout. The CLI is resolved from `PCB`, defaulting to `pcb`. Specify an empty output directory to preserve edits.

```sh
python3 stack/pcbcraft.py --source results/led-quick12/board.json \
  --layout results/idc/layout.json --links results/idc/interconnect \
  --out results/idc/connected --jobs 2
python3 stack/pcbcraft.py --source results/led-quick12/board.json \
  --layout results/idc/layout.json --links results/idc/interconnect \
  --out results/idc/connected --validate-only --jobs 2
```

Use `--plan-only` to inspect per-board requirements and project plans before generating documents. Omitting `--links` builds the split-board study without connectors. Each `Bxx/project.json` opens its editable schematic and PCB. Design coordinates use millimetres from the lower left, counterclockwise angles and local X reflection on the underside. Native objects use nanometres. CLI placement and sheet conversion establish exact library templates. Models remain intact as instances are expanded. Per-board CLI readback checks origin and geometry with `parts.audit`, labelled pin-to-net equality via `sheet.netlist`, and runs ERC, DRC and copper connectivity. Read `validation.json` for ERC, DRC and connectivity counts and `pin-audit.json` for per-board hashes, endpoint matching and connector pad-centre checks. The pin audit matches net assignments and leaves physical copper closure to the connectivity report.

For the older DF40 layout use the same commands with `results/stack` in place of `results/idc` and a fresh destination. Board IDs and counts come from the layout. IDC placement columns `w,h` specify the installed envelope after rotation. Straight cables require `mate_pin` equal to `pin` on every contact. The function `connector_xy(part_id, x, y, side, rotation)` in `stack.pcbcraft` returns installed centre coordinates in millimetres keyed by integer contact number. It reads `pcb parts inspect`. A candidate's pads may be supplied via `model=` to preview pin locations before publication. Generation always checks the installed library. The post-build `connector-pads.csv` reports the centres read from actual native PCB objects.

For the four-layer partition, keep its inputs and outputs separate from previous stacks.

```sh
python3 stack/pcbcraft.py --require-four-layers --layout results/idc4/layout.json \
  --links results/idc4/interconnect --out results/idc4/connected --jobs 2
```

Use the same flag with `--validate-only`. It locks the manufacturing brief to four copper layers and preserves the original routing rules. The checks compare the native plan digest, required pins, actual PCB outline, layer roles and rules. Three-digit identifiers such as B100 are preserved. On a passive header card the planning scenarios use actual supply terminals on connectors. Simulations remain pending. An incomplete brief can leave project status at `DRAFT` even with a locked routing plan.

Each LED anode connects to pad 2 of its series resistor by an actual 0.175 mm trace. R0402 pad 2 is at local +X. Its end faces the LED after compensating placement rotation. SN74HCT245DWR uses a rotated library footprint. All connector pad centres are independently compared with the assigned CSV. Unused contacts and DF40 mechanical tabs 121–124 are explicitly NC. The connector version adds 3.2 mm NPTHs with annular keepouts around all four standoffs across all four layers. No footprint is substituted if a library part is unavailable.

This step does not complete internal routes or the external mating assembly. `interboard.csv` lists the external endpoints. Empty connector lists mean no board connector was assigned. Local ERC and same-name net labels cannot prove external continuity. Inner layers reserve GND and VCC roles. Copper pours and power distribution must be separately routed and verified. Planning scenarios are provisional CLI screening inputs only. No simulation is run and there is no fabrication approval. The reports here apply only to the native files generated in the selected output directory. Recheck DRC and connectivity after further routing.
