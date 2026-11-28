# pcbdoc_netclass_svg

Load the RT Super C1 project with `AltiumDesign`, open its PcbDoc, and build
net-class review SVGs. With `metadata=True` each element of the board's SVG names
its item (`data-kind`, `data-id`, `data-net`); this example recolours the image
by those attributes and the PCB's net classes.

For each routed net class, the script writes one SVG per routed copper layer and
one HTML review page with the SVGs embedded inline.

## What It Shows

1. Loading a PcbDoc through `AltiumDesign`
2. Reading PCB net classes from the parsed PcbDoc
3. Selecting only copper layers with real routed track or arc length for that net
   class
4. Rendering each layer with the board outline and holes through one `pcbdoc.fab(...)`:
   `fab.to_svg(layers=(key, "PROFILE", "DRILLS"), metadata=True, scale=10.0)`
5. Using SVG `data-*` enrichment attributes to highlight a net class
6. Writing simple standalone HTML review pages with inline SVG
7. Keeping stable layer tokens separate from human-facing labels such as
   `PcbLayer.to_display_name()`

## Styling

The output uses a fixed review palette:

1. Tracks and arcs in the active net class are red.
2. Pads and via annular rings are black.
3. Other tracks, arcs, fills, and polygon-region copper are grey.
4. The board outline is black, and the holes are knocked out in white.

The review SVGs intentionally draw tracks and arcs first, then copper
fills/polygon regions, then pads and via annular rings. This keeps copper areas,
pads, and vias visually above the routed line geometry in the HTML review pages.

The example intentionally skips via-only inner layers. A layer is included only
when the target net class has at least one track or arc on that layer whose
length is at least 10 mils.

## Run

From the repository root:

```powershell
uv run python examples\pcbdoc_netclass_svg\pcbdoc_netclass_svg.py
```

## Output

```text
examples/pcbdoc_netclass_svg/output/html/
examples/pcbdoc_netclass_svg/output/svgs/
examples/pcbdoc_netclass_svg/output/pcbdoc_netclass_svg_manifest.json
```
