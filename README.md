# altium-monkey

```text
          ▓▓▓▓▓▓▓▓▓▓
        ▓▓▓▓▓▓▓▓▓▓▓▓▓▓
      ▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓
    ▓▓▓▓░░░░░░▓▓░░░░░░▓▓▓▓
░░░░▓▓░░░░░░░░░░░░░░░░░░▓▓░░░░
░░░░▓▓░░    ░░░░░░    ░░▓▓░░░░
  ░░▓▓░░██  ░░░░░░██  ░░▓▓░░
    ▓▓░░░░░░░░░░░░░░░░░░▓▓
      ▓▓░░░░░░░░░░░░░░▓▓
        ▓▓▓▓░░░░░░▓▓▓▓
            ▓▓▓▓▓▓        ░░
          ▓▓▓▓▓▓▓▓▓▓      ▓▓
          ▓▓▓▓▓▓▓▓▓▓    ▓▓▓▓
        ▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓
        ▓▓▓▓░░▓▓░░▓▓▓▓
```

`altium-monkey` is a Python toolkit for reading, authoring, compiling,
manufacturing, and rendering Altium Designer files directly from automation —
shipped alongside its companion CLI **`altium-cruncher`** (`acr`) and the live
in-Altium Designer (`24.10.1+`) MCP extension
**[Agent Monkey](https://wavenumber-eng.github.io/altium_monkey/agent-monkey/)**
(whose Windows release `.zip` also bundles the standalone zero-Python `x3.exe`
and `geometer.exe` companion CLI for offline DRC, Z-stack timing, impedance, 3D,
and Multi-Board workflows).

> **Documentation:** Browse the full guides, CLI reference, runnable examples,
> JSON schemas, AOD register, and Python API reference at
> **[wavenumber-eng.github.io/altium_monkey](https://wavenumber-eng.github.io/altium_monkey/)**.

---

## Install

Two PyPI packages version and release together (CPython **3.12–3.14**,
Windows `amd64`, macOS `arm64`, Linux `x86_64`/`aarch64`):

```sh
# Python library
pip install altium-monkey
# or: uv add altium-monkey

# Companion CLI (acr / altium-cruncher / ad)
uv tool install altium-cruncher
uv tool update-shell
acr version
```

Optional example dependencies (CadQuery for STEP-synthesis examples):

```sh
pip install "altium-monkey[examples]"
```

See [Installation & Packages](https://wavenumber-eng.github.io/altium_monkey/guides/install.html)
([docs/install.md](docs/install.md)) for full platform and environment details.

## What It Covers

- **Documents & Libraries:** Read, author, and mutate `.SchDoc`, `.SchLib`,
  `.PcbDoc`, `.PcbLib`, `.PrjPcb`, `.IntLib` (extraction & transactional
  authoring), and `.OutJob` files, plus experimental `.PCBDwf` Draftsman and
  experimental `.PrjMbd`/`.MbsDoc`/`.MbaDoc` Multi-Board Systems support (including
  `.MbaDoc` physical assembly inspection and targeted pose editing).
- **Unified Fabrication (`Fab` / `FabView`) & 17 Virtual Fab Layers:**
  Headless, Altium-free Gerber X2/X1, NC Drill, IPC-2581B (including `<Bom>` /
  `<Avl>` and documentation layers), ODB++, PCB/footprint SVGs,
  Pick & Place, PCB BOM, and mechanical-layer baking (`acr vdoc`) with cutouts,
  Pin 1/polarity, diodes/LEDs, passives, 3D STEP HLR outlines, designators, and
  pad labels, plus **experimental (first release)** headless 15-rule PCB DRC
  (`altium_monkey.drc`), 3D Z-stack xSignal timing & via-stub analysis
  (`altium_monkey.timing`), and opt-in semantic signal-layer polygon repour
  (`altium_monkey.pour`, `Fab.with_repour_polygons(True)`).
- **Schematic Paint IR A0 & Compilation:** Deterministic schematic SVG and PNG
  rendering (`to_svg`, `to_paint_png`), `AltiumDesign` (`design.b0`) and checked
  C0 compilation (`AltiumCompilation`), plus pure-Python **Micro-STEP** export.
- **Companion CLI (`altium-cruncher` / `acr` & Native `x3`):** Ready-to-run commands for
  fabrication (`acr fab`, `gerbz`, `ipc2581`, `odbpp`, `vdoc`, `bom`, `pnp`,
  `jlc`), experimental PCB DRC and 3D Z-stack timing (`acr drc`, `acr timing`,
  `x3 drc`, `x3 timing`, plus opt-in `--repour`), experimental 2D quasi-TEM
  controlled-impedance solving & along-trace slicing (`x3 impedance`), visuals
  (`acr pcb-svg`, `toon`, `sch-svg`, `dr`), and declarative CAD automation
  (`acr mco`).

## Quick Start

**Python (`altium-monkey`):**

```python
from altium_monkey import AltiumDesign, AltiumPcbDoc

design = AltiumDesign.from_prjpcb("example.PrjPcb")
bom = design.to_bom()

board = AltiumPcbDoc.from_file("example.PcbDoc")
board.fab().to_gerbers().write("output/gerbers")
```

**CLI (`altium-cruncher` / `acr`):**

```sh
acr fab example.PrjPcb        # Gerber X2, NC drill, IPC-2581B, and ODB++
acr odbpp example.PcbDoc      # Standalone ODB++ package
acr drc example.PcbDoc        # Experimental 15-rule PCB DRC (add --repour or --via-mode true-z)
acr timing example.PcbDoc     # Experimental 3D Z-stack timing, via stubs & --back-annotate-vias
acr toon example.PcbDoc       # Opaque top/bottom PCB illustration SVGs
acr vdoc example.PcbDoc       # Bake virtual assembly layers onto mechanical layers
acr bom example.PrjPcb        # Grouped BOM (CSV / JSON / XLSX)
```

## Documentation

Full searchable HTML docs live at
**[https://wavenumber-eng.github.io/altium_monkey/](https://wavenumber-eng.github.io/altium_monkey/)**
(or build locally with `uv run python tools/build_docs.py --serve`):

| Area | Online Docs | Local Markdown |
| --- | --- | --- |
| Overview & Getting Started | [Guides](https://wavenumber-eng.github.io/altium_monkey/guides/index.html) | [docs/index.md](docs/index.md) |
| Live Altium Extension (Agent Monkey) | [Agent Monkey Docs](https://wavenumber-eng.github.io/altium_monkey/agent-monkey/) | [extensions/agent-monkey/README.md](https://github.com/wavenumber-eng/altium_monkey/blob/main/extensions/agent-monkey/README.md) |
| CLI (`altium-cruncher` / `acr`) | [CLI Docs](https://wavenumber-eng.github.io/altium_monkey/cli/index.html) | [docs/cli/index.md](docs/cli/index.md) |
| Fab, FabView & Outputs | [Fab](https://wavenumber-eng.github.io/altium_monkey/guides/fab.html) · [DRC & Repour (Experimental)](https://wavenumber-eng.github.io/altium_monkey/guides/drc_and_pour.html) · [Impedance Solver](https://wavenumber-eng.github.io/altium_monkey/guides/impedance_solver.html) · [3D Z-Stack Timing](https://wavenumber-eng.github.io/altium_monkey/guides/zstack_timing.html) · [Gerber](https://wavenumber-eng.github.io/altium_monkey/guides/gerber.html) · [IPC-2581B](https://wavenumber-eng.github.io/altium_monkey/guides/ipc2581.html) · [ODB++](https://wavenumber-eng.github.io/altium_monkey/guides/odbpp.html) · [Virtual Layers](https://wavenumber-eng.github.io/altium_monkey/guides/virtual_layers.html) | [docs/fab.md](docs/fab.md) · [docs/drc_and_pour.md](docs/drc_and_pour.md) · [docs/impedance_solver.md](docs/impedance_solver.md) · [docs/zstack_timing.md](docs/zstack_timing.md) · [docs/gerber.md](docs/gerber.md) · [docs/ipc2581.md](docs/ipc2581.md) · [docs/odbpp.md](docs/odbpp.md) · [docs/virtual_layers.md](docs/virtual_layers.md) |
| Examples & Python API Reference | [Examples](https://wavenumber-eng.github.io/altium_monkey/examples/index.html) · [API](https://wavenumber-eng.github.io/altium_monkey/api/index.html) | [docs/examples/index.md](docs/examples/index.md) |
| Format Contracts & JSON Schemas | [Contracts](https://wavenumber-eng.github.io/altium_monkey/contracts/index.html) · [Schemas](https://wavenumber-eng.github.io/altium_monkey/schemas/index.html) | [docs/format_contracts/index.md](docs/format_contracts/index.md) · [docs/schemas/index.md](docs/schemas/index.md) |
| Known Limitations & Boundaries | [Known Limitations](https://wavenumber-eng.github.io/altium_monkey/guides/known_limitations.html) | [docs/known_limitations.md](docs/known_limitations.md) |
| Altium Output Differences (AOD) | [AOD Register](https://wavenumber-eng.github.io/altium_monkey/aod.html) | [docs/altium_output_differences.md](docs/altium_output_differences.md) |
| Releases & Style Foundation | [Releases](https://wavenumber-eng.github.io/altium_monkey/releases/index.html) · [Style](https://wavenumber-eng.github.io/altium_monkey/guides/style.html) | [RELEASE_NOTES.md](RELEASE_NOTES.md) · [docs/style.md](docs/style.md) |

## Contributing & License

This repository is a published mirror. Issues, minimal reproduction files,
documentation improvements, and focused PRs are welcome — see
[CONTRIBUTING.md](CONTRIBUTING.md).

Licensed under the GNU Affero General Public License v3.0 or later. See
[LICENSE](LICENSE).
