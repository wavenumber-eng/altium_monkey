# pcblib_footprint_svg

Load an existing PcbLib, iterate its footprints, and render footprint-local SVG
files.

This sample uses the RT Super C1 PcbLib asset because it contains many footprint
shapes. It writes one composed SVG for each footprint and one SVG per layer key
of the footprint's Fab view that draws anything. The output is useful for
quick visual review of pad, overlay, solder-mask, paste-mask, and drill geometry
without placing the footprint on a board first. Each image labels the pads
with their designators and marks the footprint origin.

## What It Shows

1. `AltiumPcbLib.from_file(...)`
2. iterating `pcblib.footprints`
3. `footprint.to_svg(...)`, a `FabOutput` holding `board.svg`
4. `footprint.to_layer_svgs(...)`, one `<key>.svg` per layer key and `DRILLS.svg`
5. the SVG options `scale=10.0`, `layer_colours={"DRILLS": "#00A651"}` and
   `annotations=[{"kind": "pad_labels"}, {"kind": "origin_marker"}]`
6. writing a JSON manifest that records generated SVG paths

## Run

From the package root:

```powershell
uv run python examples\pcblib_footprint_svg\pcblib_footprint_svg.py
```

## Input

```text
examples/assets/pcblib/RT_SUPER_C1.PcbLib
```

## Output

```text
examples/pcblib_footprint_svg/output/footprints/
examples/pcblib_footprint_svg/output/layers/
examples/pcblib_footprint_svg/output/pcblib_footprint_svg_manifest.json
```
