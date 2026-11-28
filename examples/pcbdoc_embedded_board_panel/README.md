# pcbdoc_embedded_board_panel

Build a 1x4 tab-routed manufacturing panel of the rectangular HydroScope
Mainboard (`TZ-SB-0001-PCB-[A] (HydroScope Mainboard).PcbDoc`) using
`AltiumPcbDoc.add_embedded_board_array(...)`, with breakaway rails,
copper-free NPTH tooling holes, IPC-7351 circular global fiducials, distinct
board outlines and rout paths, copper-free NPTH mouse bites on all 4 sides of
every board, and panel-level Pick-and-Place / SVG outputs through `Fab`.

## What It Shows

1. Placing a rectangular board (`4500 x 970 mil`) in a 1x4 array via
   `add_embedded_board_array(...)` with a portable relative `document_path`
2. Separating panel fabrication layers:
   - `MECHANICAL1` (gold in SVG): outer panel border and each child board's
     outline
   - `MECHANICAL2` (cyan in SVG): 100 mil router channels interrupted at every
     breakaway tab
3. Adding copper-free NPTH features (`width_mils=0, height_mils=0, plated=False,
   shape=PadShape.CIRCLE`): 125 mil corner tooling holes and 5-hole 20 mil
   mouse-bite clusters on all 4 sides of every board
4. Adding 3 asymmetric IPC-7351 / SMEMA global fiducials on both top and bottom
   rails (`PadShape.CIRCLE`, 1.0 mm copper disk, 2.0 mm circular solder mask
   opening, solder paste suppressed)
5. Inspecting typed `PcbEmbeddedBoardSource` records via
   `interpret_embedded_boards(...)` and `FabView` step-repeat vs. flattened views
6. Emitting panel Pick-and-Place CSV (`panel={"copy_designators": "$Component_$CopyIndex"}`)
   and top/bottom inspection SVGs

See also [`pcbdoc_vgroove_panel`](../pcbdoc_vgroove_panel/README.md) for a
0-gap V-score (V-groove) panel of the same board.

## Run

From the repository root:

```powershell
uv run python examples\pcbdoc_embedded_board_panel\pcbdoc_embedded_board_panel.py
```

## Output

The script writes:

```text
examples/pcbdoc_embedded_board_panel/output/hydroscope_tab_rout_panel_1x4.PcbDoc
examples/pcbdoc_embedded_board_panel/output/panel_1x4_top.svg
examples/pcbdoc_embedded_board_panel/output/panel_1x4_bottom.svg
examples/pcbdoc_embedded_board_panel/output/panel_pnp.csv
examples/pcbdoc_embedded_board_panel/output/panel_manifest.json
```
