# pcbdoc_svg

Load the RT Super C1 project with `AltiumDesign`, open its PcbDoc, and render
individual PCB SVG files for each layer of the board's Fab view plus a separate
board-outline SVG (the view's `PROFILE` key).
For review clarity, copper layers render as black geometry on a white/transparent
SVG background, and the holes render green.

This example is read-only. It demonstrates the core PcbDoc SVG API rather than
variant-aware or web-view rendering.

## What It Shows

1. `AltiumDesign.from_prjpcb(...)`
2. `AltiumDesign.load_pcbdoc(...)`
3. Passing project parameters into PCB text substitution: `pcbdoc.fab(parameters=...)`
4. `fab.to_layer_svgs(scale=10.0, layer_colours={...})`: one image per layer key
   of the board's Fab view, the board outline as its `PROFILE` key and the holes
   as `DRILLS`
5. Colouring the copper layers black and the holes green with `layer_colours`,
   keyed by layer key
6. Resolving layer selectors from enum, legacy layer id, JSON token, or resolved
   friendly layer name to a layer key for `layers=(...)`
7. Using `PcbLayer.to_display_name()` as the default fallback label when a
   parsed board does not provide a stack-specific layer name

## Layer Selection

The SVG options select layers by the board's Fab view's layer keys:

```python
images = pcbdoc.to_layer_svgs(layers=("TOP",))
```

This example includes `resolve_pcb_svg_layer(...)` to show a friendlier shape
for callers. It accepts selectors such as:

```python
PcbLayer.TOP
1
"TOP"
"Top Layer"
"[8] Board Outline"
```

The RT Super C1 board includes keepout-layer tracks, so its view has a `KEEPOUT`
key and the per-layer output emits a `KEEPOUT` SVG. The resolver also resolves
`"Keep-Out Layer"` to `PcbLayer.KEEPOUT`.

## Scale

`scale` sets the display size of one millimetre: it changes the SVG `width` and
`height` attributes, while the `viewBox` and geometry stay in millimetres so
downstream CAD or viewer code can continue to reason in physical units.

## Run

From the repo root:

```powershell
uv run python examples\pcbdoc_svg\pcbdoc_svg.py
```

## Output

```text
examples/pcbdoc_svg/output/board_outline.svg
examples/pcbdoc_svg/output/layers/
examples/pcbdoc_svg/output/pcbdoc_svg_manifest.json
```
