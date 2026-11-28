# pcbdoc_vgroove_panel

Build a 1x4 V-groove (V-score) manufacturing panel of the rectangular
HydroScope Mainboard (`TZ-SB-0001-PCB-[A] (HydroScope Mainboard).PcbDoc`)
using `AltiumPcbDoc.add_embedded_board_array(...)` with 0 mil board-to-board
spacing, top and bottom breakaway rails, full-width V-score lines, copper-free
NPTH tooling holes, IPC-7351 circular global fiducials, and panel-level
Pick-and-Place / SVG outputs through `Fab`.

## What It Shows

1. Placing a rectangular board (`4500 x 970 mil`) in a 0-gap 1x4 array via
   `add_embedded_board_array(...)` so V-score blades cut straight across the
   panel width
2. Separating mechanical panel layers:
   - `MECHANICAL1` (gold in SVG): outer panel outline and individual board edges
   - `MECHANICAL2` (pink/magenta in SVG): 5 full-width horizontal and 2
     full-height vertical V-score lines with `V-SCORE` callouts separating the
     four breakaway rails and adjacent boards
3. Adding copper-free NPTH corner tooling holes (125 mil / 3.175 mm) and 3
   asymmetric IPC-7351 circular global fiducials (1.0 mm copper disk, 2.0 mm
   solder mask opening, paste suppressed) on both top and bottom rails
4. Querying `FabView` step-repeat and flattened geometry and writing top/bottom
   panel SVGs plus Pick-and-Place CSV

See also [`pcbdoc_embedded_board_panel`](../pcbdoc_embedded_board_panel/README.md)
for a tab-routed panel with NPTH mouse bites on all 4 sides of every board.

## Run

From the repository root:

```powershell
uv run python examples\pcbdoc_vgroove_panel\pcbdoc_vgroove_panel.py
```

## Output

The script writes:

```text
examples/pcbdoc_vgroove_panel/output/hydroscope_vgroove_panel_1x4.PcbDoc
examples/pcbdoc_vgroove_panel/output/vgroove_1x4_top.svg
examples/pcbdoc_vgroove_panel/output/vgroove_1x4_bottom.svg
examples/pcbdoc_vgroove_panel/output/vgroove_pnp.csv
examples/pcbdoc_vgroove_panel/output/vgroove_manifest.json
```
