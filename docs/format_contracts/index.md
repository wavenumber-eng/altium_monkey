# Format Contracts

These pages define the stable output-format and wire-interchange contracts that
`altium-monkey` guarantees for downstream tools, viewers, fabrication pipelines,
and JSON consumers.

Container-level Python API surfaces, unit conventions, and serialization
boundaries live directly inside their respective domain guides:

- **PCB Domain**: [PcbDoc](../pcbdoc.md),
  [PCB Layers & Stackups](../pcb_layer_stacks.md), [PcbLib](../pcblib.md),
  [Fab & FabView](../fab.md), [Gerber & NC Drill](../gerber.md),
  [IPC-2581B](../ipc2581.md), [ODB++ (v8.1u4)](../odbpp.md),
  [Virtual Fab Layers](../virtual_layers.md)
- **Schematic Domain**: [SchDoc](../schdoc.md), [SchLib](../schlib.md),
  [Schematic Rendering & Paint IR](../sch_paint_ir.md)
- **Projects, Design & Multi-Board**: [PrjPcb](../prjpcb.md),
  [AltiumDesign & Compiled Design](../altium_design.md),
  [Multi-Board Systems](../multiboard.md), [IntLib](../intlib.md)
- **Draftsman**: [Draftsman](../draftsman.md)

## Output & Wire Format Contracts

1. [JSON Schemas & TypeSpec](../schemas/index.md) — unified TypeSpec rationale,
   revision policy (`a0`/`b0`/`c0`), wire/adapter boundary, and all 28
   Draft 2020-12 JSON Schemas
2. [Gerber Contract](gerber.md) — Ucamco 2026.05 Gerber X2/X1 defaults, file
   and object attributes, pad forms, contour hygiene, virtual layers, and
   Altium-matching options
3. [SVG Contract](svg.md) — shared schematic Paint IR SVG and PCB FabView SVG
   coordinate rules, layer metadata attributes, and enrichment metadata
4. [Schematic JSON Interoperability](schematic_interop.md) — ingress validation,
   resource ceilings, and SchDoc/SchLib JSON interchange schemas

For deliberate fabrication divergences from Altium Designer (and options to
reproduce Altium's form), see the standalone
[Altium Output Differences (AOD)](../altium_output_differences.md) register.
