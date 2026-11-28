# pcbdoc_inspect_layer_heights

Query a board's layer stack, Z-thicknesses, drill layer pairs, and rigid-flex
board regions with `pcbdoc.layers()`, and inspect which stackup format saved
the board via `pcbdoc.board_stack_declaration_evidence()`.

## What It Shows

1. Querying `pcbdoc.layers()` (`PcbLayerContext`) on both a rigid-flex board
   (`rigid_flex_topology_fixture.PcbDoc`) and a 4-layer rigid board
   (`RT_SUPER_C1.PCBdoc`)
2. Reading per-substack thickness and layer Z-heights in nanometres
   (`ctx.envelope(sub.id)`, with `z = 0` at the top surface) and outer copper,
   solder mask, and silkscreen layers (`ctx.surface_layers(...)`)
3. Listing board regions, bend lines, and drill layer pairs
4. Resolving layer references without raising (`ctx.resolve(...)`,
   `ctx.by_token(...)`)
5. Checking which stackup record format (`V8`, `V9`, or legacy) saved the
   board via `pcbdoc.board_stack_declaration_evidence()`

## Run

From the repository root:

```powershell
uv run python examples\pcbdoc_inspect_layer_heights\pcbdoc_inspect_layer_heights.py
```

## Output

The script writes:

```text
examples/pcbdoc_inspect_layer_heights/output/rigid_flex_overview.svg
examples/pcbdoc_inspect_layer_heights/output/layer_context_manifest.json
```
