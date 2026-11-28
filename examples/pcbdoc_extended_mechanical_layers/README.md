# pcbdoc_extended_mechanical_layers

Generate a PcbDoc and a PcbLib footprint that place one 1000 mil by 10 mil
vertical track on each numbered mechanical layer from Mechanical1 through
Mechanical53.

The script uses `PcbLayerRef.mechanical(...)` and custom mechanical layer names
instead of raw serialized V7 layer integers.

This covers public issue https://github.com/wavenumber-eng/altium_monkey/issues/23:
a PcbLib footprint with primitives on Mechanical17 and above saves, reparses,
and renders to SVG without collapsing those layers onto Mechanical16.

## What It Shows

1. PcbDoc and PcbLib authoring with `PcbLayerRef.mechanical(...)`
2. Custom mechanical layer names across Mechanical1 through Mechanical53
3. Save/reparse checks for every track token and V7 saved-layer id
4. SVG metadata for extended mechanical layers (Mechanical17–Mechanical53)

## Run

From the repository root:

```powershell
uv run python examples\pcbdoc_extended_mechanical_layers\pcbdoc_extended_mechanical_layers.py
```

## Output

```text
examples/pcbdoc_extended_mechanical_layers/output/pcbdoc_extended_mechanical_layers.PcbDoc
examples/pcbdoc_extended_mechanical_layers/output/pcbdoc_extended_mechanical_layers.PcbLib
examples/pcbdoc_extended_mechanical_layers/output/pcbdoc_mechanical_layer_track_rows.svg
examples/pcbdoc_extended_mechanical_layers/output/pcblib_mechanical_layer_track_rows.svg
examples/pcbdoc_extended_mechanical_layers/output/pcbdoc_extended_mechanical_layers.json
```
