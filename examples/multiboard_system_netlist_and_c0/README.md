# multiboard_system_netlist_and_c0

Build a self-contained two-board (three-module, including a repeated sensor
board) multi-board system (`.PrjMbd` + `.MbsDoc` + child `.PrjPcb`/`.SchDoc`
projects), then inspect it through the full read-only multi-board stack:
`AltiumPrjMbd`, `AltiumMbsDoc`, `AltiumMultiboardProject.system_netlist()`, and
`AltiumSystem`, and render a data-driven top-level Multi-Board System Topology
SVG in both Paper and Dark themes.

## What It Shows

1. Reading project membership and module resolution with `AltiumPrjMbd` and
   `AltiumMultiboardProject.resolve_modules()`
2. Reading the logical connectivity graph with `AltiumMbsDoc` and verifying
   `connectivity_complete`
3. Computing cross-board connected components and rename-ready aliases with
   `project.system_netlist()` and validating `altium_monkey.multiboard.system_netlist.v1`
   JSON via `load_system_netlist_json(...)`
4. Compiling the full system with `AltiumSystem.from_file(...)`, tracing
   cross-board authored source fields (`fields_for_net`, `impacts_for_field`)
   across repeated board instances, and rendering instance-scoped schematic
   SVGs via `system.schematic_graphics(page_ref, instance_path=[...])`
5. Rendering a data-driven Multi-Board System Topology diagram
   (`render_system_topology_svg`) in both Paper (`system_topology.svg`) and Dark
   (`system_topology_dark.svg`) themes directly from live `AltiumMbsDoc`,
   `MbsSystemNetlist`, and `AltiumSystem` objects

## Run

From the repository root:

```powershell
uv run python examples\multiboard_system_netlist_and_c0\multiboard_system_netlist_and_c0.py
```

## Output

The script writes:

```text
examples/multiboard_system_netlist_and_c0/output/system_topology.svg
examples/multiboard_system_netlist_and_c0/output/system_topology_dark.svg
examples/multiboard_system_netlist_and_c0/output/controller_board.svg
examples/multiboard_system_netlist_and_c0/output/sensor_instance_1.svg
examples/multiboard_system_netlist_and_c0/output/system_netlist_v1.json
examples/multiboard_system_netlist_and_c0/output/multiboard_manifest.json
examples/multiboard_system_netlist_and_c0/output/workspace/
```
