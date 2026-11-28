# Schematic Contract TypeSpec Sources

These files are the published wire-shape source for `altium-monkey`'s versioned
schematic transport contracts (see [Why TypeSpec?](../../index.md#why-typespec) for
the design rationale and boundary between generated wire shapes and handwritten
Python adapters).

## Entry Points

- `main.tsp` imports the established Design/Netlist/BOM/Hierarchy/Compiled-Graph
  `a0`/`a1`/`b0` roots **and** the checked `c0`/`b0` compilation family
  (`structural-graph-c0.tsp`, `compiled-view-c0.tsp`, and `compilation-c0.tsp`).
- `sch_paint_ir/main.tsp` defines the separately versioned Schematic Paint IR
  `a0` display list (`altium_monkey.sch_paint_ir.a0`).

## Usage & Stability Rules

- Generated language DTOs are internal implementation details. Public Python
  callers should use the handwritten facades and helpers (`AltiumDesign`,
  `AltiumCompilation`, `AltiumCompiledView`, `SchPaintIR`,
  `SchematicBomPayload`, `SchematicContractLimits`, and
  `SchematicContractError`).
- Handwritten adapters own JSON framing, resource limits, and semantic
  validation beyond structural schema constraints.
- Already-published JSON Schema artifacts are immutable compatibility records.
  In particular, `../design_b0.schema.json` and `../netlist_a0.schema.json`
  retain their originally published bytes even if compiling these sources with
  a newer toolchain would change formatting, definition fragment names,
  descriptions, or validation detail. A semantic payload change requires a new
  schema ID and a new schema file.
