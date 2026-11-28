# sch_paint_ir_views_and_png

Inspect Schematic Paint IR (`sch-paint-ir:a0`) and render schematics as static
SVG, editor-view SVG, outlined-text SVG (`text_mode="paths"`), Skia PNG, and
variant-aware physical pages through `AltiumDesign`.

## What It Shows

1. Loading project parameters from `Hydroscope.PrjPcb` via `AltiumPrjPcb(...)`
   so title-block and schematic special strings resolve on standalone sheets
2. Extracting the Paint IR payload with `schdoc.to_paint_ir(...)`
3. Rendering a static print SVG with `schdoc.to_svg(...)`
4. Configuring an editor view with `SchPaintView.editor(...)` and
   `SchJunctionColors(...)` (`grid=True`, `hotspots=True`,
   `auto_junctions_on_top=True`)
5. Outlining all schematic text to vector `<path>` glyphs with
   `SchPaintSvgOptions(text_mode="paths", text_path_backend="harfbuzz")`
6. Rasterizing to PNG with
   `schdoc.to_paint_png(..., png_options=SchPaintPngOptions(dpi=150.0, backend="skia"))`
7. Compiling `Hydroscope.PrjPcb` via `AltiumDesign.from_prjpcb(...)`, selecting
   project assembly variants (`"A"` where `J6` is marked Not Fitted / DNP on
   `TOP_LEVEL.SchDoc`, vs. `"B"` where all parts are fitted), and rendering
   physical pages via `design.to_physical_paint_ir(...)`,
   `design.to_physical_svg(...)`, and `SchPaintPngRenderer`

## Run

From the repository root:

```powershell
uv run python examples\sch_paint_ir_views_and_png\sch_paint_ir_views_and_png.py
```

## Output

The script writes:

```text
examples/sch_paint_ir_views_and_png/output/power_supply_static.svg
examples/sch_paint_ir_views_and_png/output/power_supply_editor.svg
examples/sch_paint_ir_views_and_png/output/power_supply_text_paths.svg
examples/sch_paint_ir_views_and_png/output/power_supply_150dpi.png
examples/sch_paint_ir_views_and_png/output/power_supply_paint_ir.json
examples/sch_paint_ir_views_and_png/output/top_level_variant_a.svg
examples/sch_paint_ir_views_and_png/output/top_level_variant_a_150dpi.png
examples/sch_paint_ir_views_and_png/output/top_level_variant_b.svg
examples/sch_paint_ir_views_and_png/output/sch_paint_ir_manifest.json
```
