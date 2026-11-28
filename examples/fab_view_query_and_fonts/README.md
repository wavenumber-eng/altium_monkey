# fab_view_query_and_fonts

Query a flattened `FabView` directly (`layers()`, `holes()`, `placements()`,
`nets()`, `fonts()`, and `virtual_layer(...)`), compare
`fonts={"policy": "altium"}` vs. `"embedded_first"`, inspect
`VirtualLayerResult.to_fab_layer_items()`, round-trip the view through
`FabView.to_json()` / `FabView.from_json()`, and render annotated and
virtual-layer board SVGs.

## What It Shows

1. Opening `pcbdoc.fab(fonts={"policy": ...}).view()` to inspect font provenance
   under `"altium"` vs. `"embedded_first"`
2. Querying structured `FabView` geometry and manufacturing collections
   (`layers`, `holes`, `placements`, `nets`)
3. Querying virtual layers (`PIN1_TOP`, `DIODES_TOP`, `ASSEMBLY_OUTLINES_TOP`,
   `ASSEMBLY_DESIGNATORS_TOP`) via `view.virtual_layer(key, VirtualLayerOptions(...))`
   and inspecting `VirtualLayerResult` (`placed`, `styles`, `color_mode`) and
   `to_fab_layer_items()` (`strokes`, `areas`, `lands`)
4. Round-tripping the flattened board view through canonical JSON with
   `FabView.to_json()` and `FabView.from_json()`
5. Rendering an annotated board SVG
   (`annotations=[{"kind": "pad_labels"}, {"kind": "origin_marker"}]`) and a
   companion virtual-layer SVG

## Run

From the repository root:

```powershell
uv run python examples\fab_view_query_and_fonts\fab_view_query_and_fonts.py
```

## Output

The script writes:

```text
examples/fab_view_query_and_fonts/output/board_annotated.svg
examples/fab_view_query_and_fonts/output/board_virtual_layers.svg
examples/fab_view_query_and_fonts/output/fab_view.json
examples/fab_view_query_and_fonts/output/fab_view_query_manifest.json
```
