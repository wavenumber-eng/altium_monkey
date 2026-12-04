# fab_release_package

Generate a complete, variant-aware PCB manufacturing release package from
`Hydroscope.PrjPcb` using `pcbdoc.fab(variant=...)`, demonstrating how
bare-board fabrication layers stay identical across assembly variants while
assembly-scoped virtual layers automatically honor each variant's DNP list in
both `dnp_mode="omit"` and `dnp_mode="crossout"` modes.

## What It Shows

1. Opening `Hydroscope.PrjPcb` with `AltiumDesign.from_prjpcb(...)` and
   building variant-scoped `Fab` sessions for **Variant A** (`J6` Not Fitted /
   DNP), **No Variant**, and **Variant B** (both fully populated)
2. Configuring shared `VirtualLayerOptions` (`font_mode`, `stroke_font`,
   `dnp_mode`, `ComponentVisibilityPolicy`, `CutoutLayerOptions`,
   `Pin1LayerOptions`, `DiodeLayerOptions`, `AssemblyOutlineLayerOptions`,
   `AssemblyDesignatorLayerOptions`) once across Gerber, IPC-2581B, ODB++
   (v8.1u4), and SVG
3. Emitting Gerber X2 with explicit layer selection (`keepout`, `profile`,
   `pad_masters=False`, `drill_guide=False`, `drill_drawing=True`,
   `mechanical_layers=("used",)`), dual-key custom `extensions` (`"PROFILE"`,
   `"GTO"`, `"CUTOUTS"`), variant-aware `virtual_layers`, `profile_cutouts=True`,
   and `virtual_options`, alongside plain RS-274X Gerber X1 (`x2_attributes=False`)
4. Emitting Excellon NC Drill (`to_nc_drill()`), IPC-2581B (`to_ipc2581(...)`
   with `document_layers`, `virtual_layers`, and `virtual_options`),
   ODB++Design v8.1u4 (`to_odbpp(...)` `.tgz` archive with the same
   `virtual_layers` and `virtual_options`, emitting every non-empty virtual
   layer as `CONTEXT=MISC`, `TYPE=DOCUMENT` outside the physical `BOARD`
   stackup — omitting `CUTOUTS` on boards with no cutouts, matching IPC-2581B),
   Pick-and-Place (`to_pnp()`), and BOM (`to_bom()`) from the Variant A session
5. Rendering outline-clipped, drill-clipped bare-board top and mirrored bottom
   inspection SVGs (black solder mask, ENIG gold pads, white silkscreen) plus
   four side-by-side virtual assembly overlay SVGs comparing:
   - **No Variant** (`J6` populated)
   - **Variant A — `dnp_mode="omit"`** (`J6` omitted from outlines, designators,
     and Pin 1 markers while bare pads remain intact)
   - **Variant A — `dnp_mode="crossout"`** (`J6` rendered with a dimmed dashed
     outline, muted-red diagonal `X`, and dimmed designator, while still omitted
     from Pin 1 markers)
   - **Variant B** (`J6` populated)
6. Writing every output bundle with `FabOutput.write(...)` plus a structured
   release manifest (`fab_release_manifest.json`)

## Run

From the repository root:

```powershell
uv run python examples\fab_release_package\fab_release_package.py
```

## Output

The script writes:

```text
examples/fab_release_package/output/board_top.svg
examples/fab_release_package/output/board_bottom.svg
examples/fab_release_package/output/board_top_virtual_no_variant.svg
examples/fab_release_package/output/board_top_virtual_variant_a_omit.svg
examples/fab_release_package/output/board_top_virtual_variant_a_crossout.svg
examples/fab_release_package/output/board_top_virtual_variant_b.svg
examples/fab_release_package/output/gerbers_x2/
examples/fab_release_package/output/gerbers_x1/
examples/fab_release_package/output/nc_drill/
examples/fab_release_package/output/ipc2581/
examples/fab_release_package/output/odbpp/
examples/fab_release_package/output/assembly/
examples/fab_release_package/output/fab_release_manifest.json
```
