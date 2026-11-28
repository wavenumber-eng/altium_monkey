# fab_virtual_layers_to_mechanical

Compute all 9 top board-derived `FabView` virtual layers (`CUTOUTS`, `PIN1_TOP`,
`DIODES_TOP`, `CAPACITORS_TOP`, `INDUCTORS_TOP`, `RESISTORS_TOP`,
`ASSEMBLY_OUTLINES_TOP`, `ASSEMBLY_DESIGNATORS_TOP`, `PAD_LABELS_TOP`) on the
`virtual_fab_layers.PcbDoc` showcase board and bake them directly onto cleared
Altium mechanical layers (Mechanical 11–19) using `bake_virtual_layers_to_pcbdoc(...)`.

## What It Shows

1. Loading `virtual_fab_layers.PcbDoc` from shared showcase assets (never
   mutating tracked asset files), featuring 7 cutouts (including crossing `+`
   slots), diodes/LEDs, polarized and non-polarized capacitors and inductors,
   a resistor, BGA/QFP ICs, and edge connectors
2. Configuring `VirtualLayerOptions` with `CutoutLayerOptions`,
   `Pin1LayerOptions`, `DiodeLayerOptions`, `CapacitorLayerOptions`,
   `InductorLayerOptions`, `ResistorLayerOptions`, `AssemblyOutlineLayerOptions`,
   `AssemblyDesignatorLayerOptions`, and `PadLabelLayerOptions`
3. Baking all 9 virtual layers onto `MECHANICAL11`–`MECHANICAL19` in a single
   call to `bake_virtual_layers_to_pcbdoc(...)` with component ownership,
   Cutouts union grouping, and idempotent re-bake cleanup
4. Saving the modified `.PcbDoc`, reloading it from disk to verify persistence,
   and rendering a colour-coded SVG preview directly from the baked mechanical
   layers

## Mechanical Layer Assignment

| Virtual Layer | Target Mechanical Layer | Display Name |
| --- | --- | --- |
| `CUTOUTS` | `MECHANICAL11` | Virtual Cutouts |
| `PIN1_TOP` | `MECHANICAL12` | Virtual Pin 1 Top |
| `DIODES_TOP` | `MECHANICAL13` | Virtual Diodes Top |
| `CAPACITORS_TOP` | `MECHANICAL14` | Virtual Capacitors Top |
| `INDUCTORS_TOP` | `MECHANICAL15` | Virtual Inductors Top |
| `RESISTORS_TOP` | `MECHANICAL16` | Virtual Resistors Top |
| `ASSEMBLY_OUTLINES_TOP` | `MECHANICAL17` | Virtual Assembly Outlines Top |
| `ASSEMBLY_DESIGNATORS_TOP` | `MECHANICAL18` | Virtual Assembly Designators Top |
| `PAD_LABELS_TOP` | `MECHANICAL19` | Virtual Pad Labels Top |

## Run

From the repository root:

```powershell
uv run python examples\fab_virtual_layers_to_mechanical\fab_virtual_layers_to_mechanical.py
```

## Output

The script writes:

```text
examples/fab_virtual_layers_to_mechanical/output/virtual_fab_layers_baked_mechanicals.PcbDoc
examples/fab_virtual_layers_to_mechanical/output/virtual_mechanical_layers_preview.svg
examples/fab_virtual_layers_to_mechanical/output/virtual_mechanical_layers_preview_dark.svg
examples/fab_virtual_layers_to_mechanical/output/virtual_layers_to_mechanical_manifest.json
```
