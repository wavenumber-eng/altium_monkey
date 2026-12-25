# Altium Cruncher CLI (`acr`)

`altium-cruncher` is the companion command-line application built directly on
`altium-monkey`. It ships as a separate PyPI wheel from the same repository,
providing ready-to-run commands for fabrication packages, mechanical-layer
virtual baking, PCB/schematic visualization, Micro-STEP alignment models,
BOM/PnP/JLCPCB export, compiled design review, library maintenance, Monkey
Change Orders (MCO), and Windows Altium Designer automation.

## Install & Entry Points

Python 3.12 through 3.14 are supported (matching `altium-monkey`). See
[Installation & Packages](../install.md) for full details.

```powershell
uv tool install altium-cruncher
uv tool update-shell
acr version
```

Installing `altium-cruncher` provides three commands:

- `acr` — primary short alias (`acr fab`, `acr vdoc`, `acr pcb-svg`, `acr bom`, `acr mco`, …)
- `altium-cruncher` — full CLI name (identical to `acr`)
- `ad` — direct shortcut for `acr launch` (Windows Altium Designer launcher)

For whole boards, run [`acr step`](commands/step.md) or [`acr glb`](commands/glb.md) from your PCB project folder using the cross-platform Python wheel (`wn-geometer`).

> **Standalone Native CLI (`x3`):** For zero-Python Windows execution alongside
> [Agent Monkey](https://wavenumber-eng.github.io/altium_monkey/agent-monkey/),
> the standalone native `x3.exe` binary closely mirrors `acr` flags, JSONC config
> files, and `CruncherUI` output — and adds native-only
> [`x3 impedance`](commands/impedance.md), [`x3 inspect mba`](commands/inspect.md),
> and `--velocity-source field-solver` on `timing`/`drc`. See
> [Standalone Native CLI (`x3`) — Bundled with Agent Monkey](#standalone-native-cli-x3-bundled-with-agent-monkey)
> below and the full
> [Agent Monkey `x3` Companion CLI Guide](https://wavenumber-eng.github.io/altium_monkey/agent-monkey/guides/x3-cli.html).

## CLI Workflow Map

| Guide | Commands Covered | Typical Use |
| --- | --- | --- |
| [Fabrication & Outputs](fab.md) | [`drc`](commands/drc.md) *(experimental)*, [`timing`](commands/timing.md) *(experimental)*, [`impedance`](commands/impedance.md) *(native `x3`)*, [`fab`](commands/fab.md), [`gerbz`](commands/gerbz.md), [`ipc2581`](commands/ipc2581.md), [`odbpp`](commands/odbpp.md), [`vdoc`](commands/vdoc.md), [`bom`](commands/bom.md), [`pnp`](commands/pnp.md), [`jlc`](commands/jlc.md), [`pcb-layer-step`](commands/pcb-layer-step.md), [`step`](commands/step.md), [`glb`](commands/glb.md) | Experimental 15-rule PCB DRC (`--repour`, `--via-mode`, `--velocity-source`, `--batch-options`, `--show-waived`, `--json`), 3D Z-stack timing & via-stub analysis (`--via-mode compare`, `--back-annotate-vias`), 2D quasi-TEM impedance solving, trace cross-section slicing & frequency sweeps (`x3 impedance`), config-driven Gerber X2/X1, NC drill, IPC-2581B, ODB++, baking virtual layers onto mechanical layers (`vdoc.jsonc`), BOM, Pick & Place, JLCPCB bundles, Micro-STEP alignment models, and whole-board STEP/GLB 3D exports |
| [Rendering & Design Review](rendering.md) | [`pcb-svg`](commands/pcb-svg.md), [`toon`](commands/toon.md), [`sch-svg`](commands/sch-svg.md), [`sch-ir`](commands/sch-ir.md), [`svg`](commands/svg.md), [`design`](commands/design.md) (`dr`) | Composable PCB layer & virtual-layer SVGs, 3D-projected assembly illustrations, schematic SVGs/Paint IR, and agent-first single-board or multi-board design-review bundles |
| [Monkey Change Orders (MCO)](mco.md) | [`mco`](commands/mco.md) (`run`, `init`, `list`) | Declarative JSONC CAD automation across 38 typed operations (`project.*`, `schdoc.*`, `schlib.*`, `pcbdoc.*`, `pcblib.*`, including virtual-layer baking and Micro-STEP export) |
| [Full Command Reference](commands.md) | [`compile`](commands/compile.md), [`inspect`](commands/inspect.md) *(experimental)*, [`refactor`](commands/refactor.md) *(experimental)*, [`clean`](commands/clean.md), [`easyeda-import`](commands/easyeda-import.md), [`extract`](commands/extract.md), [`libraries`](commands/libraries.md), [`merge`](commands/merge.md), [`split`](commands/split.md), [`notes`](commands/notes.md), [`variants`](commands/variants.md), [`json-dump`](commands/json-dump.md), [`pcbdoc`](commands/pcbdoc.md), [`pcblib`](commands/pcblib.md), [`schdoc`](commands/schdoc.md), [`schlib`](commands/schlib.md), [`prjpcb`](commands/prjpcb.md), [`mate`](commands/mate.md), [`megamaid`](commands/megamaid.md), [`launch`](commands/launch.md), [`outjob`](commands/outjob.md), [`installs`](commands/installs.md), [`profiles`](commands/profiles.md), [`version`](commands/version.md) | Complete reference with a dedicated page per command across analysis, library, document authoring, mating-board planning, and Altium desktop workflows |

## Configuration Files (JSONC)

`altium-cruncher` workflows use commented JSONC configuration files (supporting
`//` comments, `/* ... */` blocks, and trailing commas) that can be checked into
your hardware repository alongside `.PrjPcb` and `.PcbDoc`:

| Config File | Commands | Purpose | Starter Command |
| --- | --- | --- | --- |
| **`fab.jsonc`** | `fab`, `gerbz`, `ipc2581`, `odbpp` | Gerber film toggles, dual-key custom extensions, mechanical layer selection, NC drill, IPC-2581B options, ODB++ options, 17 virtual layers (including `pad_labels`), font policy, and opt-in `bake_to_pcbdoc` | `acr fab --init-config --config fab.jsonc` |
| **`vdoc.jsonc`** | `vdoc` (`virtual-doc`) | Mechanical-layer target map (`MECHANICAL35..51` defaults safely above `M1..M32`), `.PcbDoc`/`.PcbLib` baking policies, `.bak` backup, User Unions, and optional `virtual_layers` overrides (inherits sibling `fab.jsonc`) | `acr vdoc --init-config --config vdoc.jsonc` |
| **`pcb.svg.config`** *(or `pcb.svg.jsonc`)* | `pcb-svg` | Composed PCB SVG views, solder-mask film, 3D HLR illustrations, virtual overlays (`PAD_LABELS_*`, `PIN1_*`, `DIODES_*`, …), unified `virtual_layers` overrides, canvas bounds (`all_geometry` / `board_outline`), and color palettes | Auto-created beside board on first `acr pcb-svg` run *(or `--config pcb.svg.jsonc`)* |
| **`toon.config`** *(or `toon.jsonc`)* | `toon` | Illustrated top/bottom PCB assembly SVG presets, styles, and virtual-layer inheritance | `acr toon --write-config toon.jsonc` |
| **`pcb-layer-step.jsonc`** | `pcb-layer-step` | Micro-STEP AP242/AP214 layer selection, pad/track/polygon feature bodies, test-point highlight rules, drill modes (`cut`/`overlay`/`ring`), and multi-output presets | `acr pcb-layer-step --init-config --config pcb-layer-step.jsonc` |
| **`board-3d.jsonc`** | `step`, `glb` | Whole-board STEP/GLB copper ownership & polygon filters, via barrels, drill mode, silkscreen/mask overrides, 3D model toggles & `exclude_component_models`, AP242/AP214 schema, Draco compression, texture/geometry surface mode, baked texture resolution (`texture_pixels_per_mm` / `texture_ppi` / `texture_max_size`), glTF metadata, and standalone `html_viewer` | `acr step --write-config board-3d.jsonc` |
| **`bom.config`** *(or `bom-pnp.jsonc`)* | `bom`, `pnp`, `jlc` | Field aliases, BOM grouping/output columns (`quantity`, `designators`, `mfg`, `mpn`, `description`), DNP placement (`end`), variant selection, PnP position mode, and filename templates | `acr bom --write-config bom-pnp.jsonc` |
| **`altium-clean.json`** / **`altium-pcblib-clean.json`** | `clean` | Schematic/symbol font & color normalization (`--config-type schematic`) and `.PcbLib` vendor mechanical-layer drafting cleanup (`--config-type pcblib`) | `acr clean --init-config --config-type schematic` |
| **`mate.a0.jsonc`** *(fallback `mate.jsonc`)* | `mate` | Mating/interface board project generation, connector projection, and derived MCO planning (`acr mate plan`) | `acr mate` *(auto-creates `mate.a0.jsonc` when absent)* |

Generate starter configurations directly from the CLI:

```powershell
acr fab --init-config --config fab.jsonc
acr vdoc --init-config --config vdoc.jsonc
acr toon --write-config toon.jsonc
acr pcb-layer-step --init-config --config pcb-layer-step.jsonc
acr step --write-config board-3d.jsonc
acr bom --write-config bom-pnp.jsonc
acr clean --init-config --config-type schematic
acr clean --init-config --config-type pcblib
acr mco init change_order.mco.jsonc
```

## Common Patterns

```powershell
# Inspect installed versions of altium-cruncher, altium-monkey, and wn-geometer
acr version

# Inspect options for any command (unknown commands show a full command help summary)
acr --help
acr fab --help
acr vdoc --help
acr mco --help

# Run a full fabrication package from a project or board
acr fab project.PrjPcb -o out/fab

# Bake virtual fab layers onto safe high mechanical layers (MECHANICAL35..51)
acr vdoc project.PrjPcb --dry-run
acr vdoc project.PrjPcb

# Render top and bottom illustrated board previews (or auto-create pcb.svg.config on first run)
acr pcb-svg board.PcbDoc --config pcb.svg.jsonc -o out/pcb_svg
acr toon board.PcbDoc -o out/toon

# Export project BOM, Pick & Place, and JLCPCB bundle (with missing-LCSC check)
acr bom project.PrjPcb
acr pnp project.PrjPcb
acr jlc project.PrjPcb

# Run a declarative Monkey Change Order with dry-run preview
acr mco run change_order.mco.jsonc --dry-run
```

## Standalone Native CLI (`x3`) — Bundled with Agent Monkey

`x3.exe` is the standalone native Rust companion distributed for **Windows (`windows-x64`)** alongside [Agent Monkey](https://wavenumber-eng.github.io/altium_monkey/agent-monkey/) with **zero Python runtime required**:

- **What is bundled:** `x3.exe`, a statically linked `/MT` `geometer.exe` companion (powering `step`, `glb`, `pcb-layer-step`, and `pcb-svg --preset toon` out of the box), `native-build-receipt.json`, and a complete `licenses/` directory (including Rust crate notices and Geometer/OCCT LGPL-2.1 notices). Prebuilt **Agent Monkey** GitHub Release `.zip` archives bundle these directly under `tools\x3\` and `install.ps1` installs them to `%LOCALAPPDATA%\AgentMonkey\bin\` — ready both for live Agent Monkey workflows and for standalone CLI use.
- **Command parity with `acr`:** `x3` closely mirrors Python `acr` commands, flags, JSONC config files, and `CruncherUI` formatting (`stderr` progress/diagnostics, `stdout` `--json`), and adds native-only [`x3 impedance`](commands/impedance.md) (2D quasi-TEM field solver & trace slicer), [`x3 inspect mba`](commands/inspect.md) (headless `.MbaDoc` / `.PrjMbd` audit), and `--velocity-source field-solver` on `timing` and `drc`.
- **Full `x3` CLI Reference:** See the **[Agent Monkey `x3` Companion CLI Guide](https://wavenumber-eng.github.io/altium_monkey/agent-monkey/guides/x3-cli.html)** for complete `x3` command usage, root global flags, impedance & multi-board examples, and Agent Monkey integration, or [Installation & Packages](../install.md#standalone-native-cli-x3) for checksum and build-metadata verification.
