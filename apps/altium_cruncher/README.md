# altium-cruncher

Command-line toolkit (`acr`, `altium-cruncher`, and `ad`) built on
[`altium-monkey`](https://pypi.org/project/altium-monkey/) for working with
Altium Designer projects, schematics, boards, and libraries on Windows, macOS,
and Linux.

`altium-cruncher` ships as a separate wheel from the same repository as
`altium-monkey` so library consumers stay lean while CLI users get turnkey
fabrication, experimental PCB DRC, rendering, BOM/PnP, design-review, and
library workflows in one install.

## Install

Normal GIL-enabled CPython 3.12 through Python 3.14 are supported (matching
`altium-monkey`).

Recommended with [uv](https://docs.astral.sh/uv/):

```powershell
uv tool install altium-cruncher
uv tool update-shell
acr version
```

Or with `pip`:

```powershell
pip install altium-cruncher
acr version
```

Update an existing `uv tool` installation:

```powershell
uv tool upgrade altium-cruncher
```

## Quick Start

```powershell
# Generate Gerber X2/X1, NC drill, optional IPC-2581B, and optional ODB++ from fab.jsonc
acr fab project.PrjPcb -o out/fab

# Emit Gerber + NC drill only, IPC-2581B only, or ODB++ only
acr gerbz board.PcbDoc -o out/gerbers
acr ipc2581 board.PcbDoc -o out/ipc2581
acr odbpp board.PcbDoc -o out/odbpp

# Run experimental 15-rule PCB DRC (add --repour or --via-mode true-z)
acr drc project.PrjPcb

# Analyze 3D Z-stack xSignal timing, via stubs, and optional true-Z back-annotation
acr timing project.PrjPcb --via-mode compare
acr drc board.PcbDoc --repour --json

# Bake virtual fab layers onto mechanical layers (MECHANICAL35..51)
acr vdoc project.PrjPcb --dry-run

# Render composable PCB SVGs, illustrated board views, or schematic SVGs
acr pcb-svg board.PcbDoc -o out/pcb_svg
acr toon board.PcbDoc -o out/toon
acr sch-svg project.PrjPcb -o out/sch_svg

# Export populated 3D STEP assemblies or browser-ready GLB (+ standalone HTML viewer)
acr step project.PrjPcb -o out/step
acr glb project.PrjPcb --compression draco --html -o out/glb

# Export BOM, Pick & Place, or a design-review bundle
acr bom project.PrjPcb
acr pnp project.PrjPcb
acr design project.PrjPcb -o out/review

# List every available command and per-command options
acr --help
acr fab --help
```

## Documentation

Full CLI guides, configuration references (`fab.jsonc`, `vdoc.jsonc`,
`pcb.svg.config`, `pcb-layer-step.jsonc`, `board-3d.jsonc`, `bom.config`), and the complete
command catalog are published in the
[CLI documentation](../../docs/cli/index.md) alongside the `altium-monkey`
library guides.

## License

`altium-cruncher` is licensed under the GNU Affero General Public License v3.0
or later. See [LICENSE](../../LICENSE).
