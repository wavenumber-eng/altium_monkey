# schdoc_svg

Render every schematic sheet in `Hydroscope.PrjPcb` to SVG — either as
standalone logical sheets with project parameters, or as compiled
variant-aware physical pages via `AltiumDesign`.

## What It Shows

1. Loading `Hydroscope.PrjPcb` with `AltiumPrjPcb`, discovering reachable
   `.SchDoc` files with `project.get_reachable_schdoc_paths()`, and passing
   `project.parameters` into `AltiumSchDoc.to_svg(project_parameters=...)`
2. Optional `--variant <NAME>` mode (`--variant A` or `--variant B`): compiling
   the project through `AltiumDesign.from_prjpcb(...)`, selecting the assembly
   variant with `design.project.set_current_variant(...)`, and rendering each
   compiled physical page with `design.to_physical_svg(page_occurrence_ref)` so
   Not Fitted components (such as `J6` in Variant `A`) and `=VariantName` title
   block fields render automatically

For editor views (grid, hotspots, custom junction colors), outlined vector text
(`text_mode="paths"`), and direct 150 DPI Skia PNG output, see
[`sch_paint_ir_views_and_png`](../sch_paint_ir_views_and_png/README.md).

## Run

Standalone logical sheets with project parameters:

```powershell
uv run python examples\schdoc_svg\schdoc_svg.py
```

Compiled physical pages with assembly Variant `A` (`J6` Not Fitted):

```powershell
uv run python examples\schdoc_svg\schdoc_svg.py --variant A
```

## Input

```text
examples/assets/projects/hydroscope/Hydroscope.PrjPcb
```

## Output

In standalone mode, the script writes one SVG per reachable schematic sheet:

```text
examples/schdoc_svg/output/CPU.svg
examples/schdoc_svg/output/POWER_SUPPLY.svg
examples/schdoc_svg/output/TOP_LEVEL.svg
examples/schdoc_svg/output/US_IF.svg
examples/schdoc_svg/output/svg_manifest.json
```

In `--variant A` mode, it writes one SVG per compiled physical page (for
example `TOP_LEVEL.svg`, `TOP_LEVEL__U_POWER_SUPPLY.svg`,
`TOP_LEVEL__U_CPU.svg`, `TOP_LEVEL__U_US_IF.svg`) plus `svg_manifest.json`
listing the selected variant and DNP designators.
