"""Generate per-command CLI Markdown reference pages from live altium-cruncher argparse.

Run from the ``apps/altium_cruncher`` directory:

    uv run python ../../tools/generate_cli_docs.py
    uv run python ../../tools/generate_cli_docs.py --check
"""

from __future__ import annotations

import argparse
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class CommandMeta:
    category: str
    guide_link: tuple[str, str] | None = None  # (label, rel_href_from_commands_dir)
    config_file: str | None = None
    examples: tuple[str, ...] = ()
    related: tuple[tuple[str, str], ...] = ()
    extra_note: str | None = None
    walkthrough: str | None = None


@dataclass(frozen=True)
class NativeOptionSpec:
    flag: str
    default: str
    description: str


@dataclass(frozen=True)
class NativePositionalSpec:
    name: str
    required: str
    description: str


@dataclass(frozen=True)
class NativeCommandSpec:
    name: str
    summary: str
    usage: str
    category: str
    positionals: tuple[NativePositionalSpec, ...] = ()
    options: tuple[NativeOptionSpec, ...] = ()
    guide_link: tuple[str, str] | None = None
    config_file: str | None = None
    extra_note: str | None = None
    examples: tuple[str, ...] = ()
    related: tuple[tuple[str, str], ...] = ()
    walkthrough: str | None = None


NATIVE_COMMANDS: frozenset[str] = frozenset(
    {
        "compile",
        "design",
        "drc",
        "extract",
        "fab",
        "gerbz",
        "glb",
        "inspect",
        "ipc2581",
        "json-dump",
        "mate",
        "odbpp",
        "pcb-layer-step",
        "pcb-svg",
        "refactor",
        "sch-svg",
        "split",
        "step",
        "timing",
        "vdoc",
        "version",
    }
)

# Native commands omitted from public CLI docs (internal helpers or feature-gated off for release).
INTERNAL_OR_UNRELEASED_NATIVE_COMMANDS: frozenset[str] = frozenset(
    {
        "cad-inspect",
        "footprint-inventory",
        "harvest-cad",
        "semantic-compile",
        "viz",
    }
)

NATIVE_ONLY_COMMANDS: dict[str, NativeCommandSpec] = {
    "impedance": NativeCommandSpec(
        name="impedance",
        summary=(
            "Solve controlled-impedance lines, trace cross-sections, routed-trace "
            "parasitic capacitance, and frequency sweeps with the built-in 2D "
            "quasi-TEM field solver"
        ),
        usage="x3 impedance [BOARD | --stackup FILE --layer NAME] [OPTIONS]",
        category="Fabrication & Manufacturing Outputs",
        guide_link=("Impedance Field Solver Deep Dive", "../../impedance_solver.md"),
        config_file="`stackup.json` (`impedance.stackup.a0`), `.stackupx`, or `.stackup`",
        extra_note=(
            "**Native binary only (`x3 impedance`):** Powered by the built-in 2D "
            "quasi-TEM finite-volume field solver (see the "
            "[Impedance Field Solver Deep Dive](../../impedance_solver.md)). When "
            "`BOARD` and `--stackup` are omitted, automatically discovers a `.PrjPcb` "
            "(resolving its `.PcbDoc` member) or `.PcbDoc` in the current directory "
            "or an immediate non-symlink child directory. Supports **Board / StackupX "
            "Profiles** (`[BOARD] [--substack NAME] [--profile NAME]`, accepting "
            "`.PcbDoc`, `.PrjPcb`, or Altium `.stackupx` XML, schema "
            "`impedance.board.a0`; falls back to slicing saved/inferred differential "
            "pairs when no impedance profiles are saved), **Board Inventory** "
            "(`[BOARD] --list`, schema `impedance.list.a0`), **Board Embedded-Stackup "
            "Line / Synthesis** (`[BOARD] --layer NAME (--width-mm MM | --target-ohm OHM)`, "
            "schema `impedance.line.a0`), **Standalone Stackup Line / Synthesis** "
            "(`--stackup FILE --layer NAME [--substack NAME]`, accepting "
            "`impedance.stackup.a0` JSON, Altium `.stackupx` XML, or legacy V8 "
            "`.stackup`, schema `impedance.line.a0`), **Net Trace Slicing** (`[BOARD] "
            "--net NAME`, schema `impedance.trace.a0`), **Differential-Pair Slicing** "
            "(`[BOARD] --diff-pair NAME|all`, supporting saved Altium pairs, inferred "
            "`_P`/`_N`/`+`/`-`/`_DP`/`_DN` routed pairs, explicit `NET_P,NET_N`, and "
            "`all` sweep up to 24 pairs, schemas `impedance.trace.a0` / "
            "`impedance.diff_pairs.a0`), and **Single-Point Cross-Section Slicing** "
            "(`[BOARD] --point X,Y --layer NAME`, schema `impedance.point.a0`, board "
            "user-origin mm). Cumulative trace-slicer capacitance "
            "(`routed_trace_copper_only`) integrates routed trace copper only and "
            "excludes pads, vias, teardrops, pin capacitance, and pours. Exit status "
            "is `0` on valid analysis (including discontinuities or unsolved rows), `1` "
            "on runtime/input errors, and `2` on invalid CLI arguments."
        ),
        positionals=(
            NativePositionalSpec(
                name="BOARD",
                required="No",
                description=(
                    "Optional path to a `.PcbDoc` board file, `.PrjPcb` project file "
                    "(resolves its `.PcbDoc` member), or Altium `.stackupx` file. When "
                    "omitted without `--stackup`, auto-discovers a `.PrjPcb` or `.PcbDoc` "
                    "in the current directory or an immediate child directory (mutually "
                    "exclusive with `--stackup`)."
                ),
            ),
        ),
        options=(
            NativeOptionSpec(
                flag="`--list`",
                default="`False`",
                description=(
                    "List saved impedance profiles, saved Altium differential pairs, "
                    "inferred `_P`/`_N`/`+`/`-`/`_DP`/`_DN` differential pairs, and "
                    "routed nets for an explicit or auto-discovered board (schema "
                    "`impedance.list.a0`)."
                ),
            ),
            NativeOptionSpec(
                flag="`--stackup` `<FILE>`",
                default="—",
                description=(
                    "Stackup file (`impedance.stackup.a0` JSON, Altium `.stackupx` XML, "
                    "or legacy V8 `.stackup`) for standalone line solving, target-"
                    "impedance synthesis, or wideband frequency sweeps."
                ),
            ),
            NativeOptionSpec(
                flag="`--substack` `<NAME>`",
                default="—",
                description=(
                    "Substack name or GUID in multi-substack boards (`[BOARD] --layer "
                    "NAME --width-mm/--target-ohm`) or `.stackupx` / `.stackup` files "
                    "(selects one substack in line mode or filters saved rows in "
                    "positional `.stackupx` audit mode)."
                ),
            ),
            NativeOptionSpec(
                flag="`--layer` `<NAME>`",
                default="—",
                description=(
                    "Signal copper layer name (including `Top`/`Top Layer` and "
                    "`Bottom`/`Bottom Layer` aliases). Required with `--stackup`, "
                    "`--point`, and embedded-stackup board line solving (`[BOARD] "
                    "--layer NAME --width-mm/--target-ohm`); optional layer filter for "
                    "board, `.stackupx`, `--net`, or `--diff-pair` modes."
                ),
            ),
            NativeOptionSpec(
                flag="`--profile` `<NAME>`",
                default="—",
                description=(
                    "With a `.PcbDoc` or `.stackupx`, filter saved impedance profile "
                    "audit to rows belonging to this impedance profile (matches custom "
                    "or auto profile name case-insensitively)."
                ),
            ),
            NativeOptionSpec(
                flag="`--width-mm` `<MM>`",
                default="—",
                description=(
                    "Trace width in millimetres (wide face) for `--stackup` or "
                    "embedded-stackup board line mode (`[BOARD] --layer NAME`); "
                    "optional starting guess when synthesizing width."
                ),
            ),
            NativeOptionSpec(
                flag="`--diff-gap-mm` `<MM>`",
                default="—",
                description=(
                    "Edge-to-edge gap in millimetres for `--stackup` or embedded-"
                    "stackup board line mode (`[BOARD] --layer NAME`); switches the "
                    "solve to an edge-coupled differential pair."
                ),
            ),
            NativeOptionSpec(
                flag="`--etch-factor` `<N>`",
                default="—",
                description=(
                    "Trapezoidal etch factor (copper thickness over one-side undercut) "
                    "for `--stackup` or embedded-stackup board line mode; omit for "
                    "vertical walls."
                ),
            ),
            NativeOptionSpec(
                flag="`--target-ohm` `<OHM>`",
                default="—",
                description=(
                    "Target characteristic impedance in ohms (differential for a pair) "
                    "to synthesize via Brent's method in `--stackup` or embedded-"
                    "stackup board line mode (`[BOARD] --layer NAME`; search bounds "
                    "`0.01`-`10.0 mm`, default starting guess `0.15 mm`)."
                ),
            ),
            NativeOptionSpec(
                flag="`--solve` `<width|gap>`",
                default="`width`",
                description=(
                    "Dimension to vary when `--target-ohm` is specified "
                    "*(choices: `width`, `gap`)*."
                ),
            ),
            NativeOptionSpec(
                flag="`--net` `<NAME>`",
                default="—",
                description=(
                    "Slice cross-sections along a routed single-ended net in `BOARD`, "
                    "reporting `Z0(s)`, discontinuities, and routed-trace parasitic capacitance."
                ),
            ),
            NativeOptionSpec(
                flag="`--diff-pair` `<NAME|all>`",
                default="—",
                description=(
                    "Slice cross-sections along a routed differential pair in `BOARD` "
                    "(matches saved Altium pairs first, then explicit `NET_P,NET_N`, "
                    "then inferred `_P`/`_N`/`+`/`-`/`_DP`/`_DN` routed pairs), or pass "
                    "`all` to sweep up to 24 saved + inferred differential pairs."
                ),
            ),
            NativeOptionSpec(
                flag="`--point` `<X,Y>`",
                default="—",
                description=(
                    "Slice the routed trace nearest to board user-origin coordinates "
                    "`X,Y` (mm) on `--layer NAME` (requires `BOARD` and `--layer`)."
                ),
            ),
            NativeOptionSpec(
                flag="`--step-mm` `<MM>`",
                default="`0.5`",
                description=(
                    "Uniform station sampling interval in mm for `--net` and "
                    "`--diff-pair` trace slicing."
                ),
            ),
            NativeOptionSpec(
                flag="`--discontinuity-pct` `<PCT>`",
                default="`5.0`",
                description=(
                    "Impedance deviation threshold (%) from nominal median used to flag "
                    "discontinuities in `--net` and `--diff-pair` modes."
                ),
            ),
            NativeOptionSpec(
                flag="`--freq-ghz` `<GHZ>`",
                default="`1.0`",
                description=(
                    "Evaluation frequency in GHz (`0.0001`-`1000` GHz) for dispersion, "
                    "skin effect, roughness, and attenuation (supported in line, net, "
                    "diff-pair, and point modes)."
                ),
            ),
            NativeOptionSpec(
                flag="`--sweep-freq` `<LIST>`",
                default="—",
                description=(
                    "Evaluate wideband frequency sweep across comma-separated GHz values "
                    "or `start:stop:step` range (`0.0001`-`1000` GHz, max `200` points; "
                    "reuses vacuum field across frequencies and evaluates the "
                    "nominal/median station in `--net`/`--diff-pair` mode)."
                ),
            ),
            NativeOptionSpec(
                flag="`--repour`",
                default="`False`",
                description=(
                    "Recompute signal-layer polygon pours before extracting coplanar "
                    "ground and reference copper in board slicing modes."
                ),
            ),
            NativeOptionSpec(
                flag="`--limit` `<N>`",
                default="`25`",
                description=(
                    "Maximum trace stations printed in terminal tables for `--net` / "
                    "`--diff-pair` (`0` = all)."
                ),
            ),
            NativeOptionSpec(
                flag="`--all`",
                default="`False`",
                description="Print every trace station row (overrides `--limit`).",
            ),
            NativeOptionSpec(
                flag="`--svg` `<PATH>`",
                default="—",
                description=(
                    "Write a cross-section field-strength SVG (line/point/single-row "
                    "board mode) or along-trace impedance/sweep SVG (net/diff-pair mode); "
                    "must end with `.svg`."
                ),
            ),
            NativeOptionSpec(
                flag="`--no-color`",
                default="`False`",
                description="Disable ANSI terminal colors and spinners.",
            ),
            NativeOptionSpec(
                flag="`--json`",
                default="`False`",
                description=(
                    "Emit structured JSON report on `stdout` (`impedance.board.a0`, "
                    "`impedance.list.a0`, `impedance.diff_pairs.a0`, `impedance.line.a0`, "
                    "`impedance.trace.a0`, or `impedance.point.a0`)."
                ),
            ),
        ),
        examples=(
            "# Auto-discover a board in the current folder, list profiles/pairs/nets, or audit defaults\n"
            "x3 impedance --list\n"
            "x3 impedance\n"
            "x3 impedance board.PcbDoc --layer Top --profile 50Ohm --json\n"
            "x3 impedance rigid_flex.stackupx --substack Flex --profile S50 --json",
            "# Synthesize width/gap directly against the auto-discovered board's embedded stackup or a stackup file\n"
            'x3 impedance --layer "Top Layer" --target-ohm 50\n'
            "x3 impedance --stackup stackup.json --layer Top --width-mm 0.15\n"
            "x3 impedance --stackup board.stackupx --layer Top --target-ohm 50 --svg microstrip.svg\n"
            'x3 impedance --stackup rigid_flex.stackupx --substack Flex --layer "Mid-Layer 1" --width-mm 0.12 --target-ohm 90 --solve gap\n'
            "x3 impedance --stackup legacy.stackup --layer Top --target-ohm 50",
            "# Slice a routed single-ended net, a saved/inferred differential pair, or all diff pairs\n"
            "x3 impedance board.PcbDoc --net DDR4_CLK --step-mm 0.5 --svg ddr4_clk.svg\n"
            "x3 impedance board.PcbDoc --diff-pair USB_DP_N --discontinuity-pct 5 --repour --json\n"
            "x3 impedance --diff-pair all",
            "# Inspect a single board coordinate (user-origin mm) and run a wideband frequency sweep\n"
            "x3 impedance board.PcbDoc --point 42.5,-18.0 --layer Top --freq-ghz 5.0 --svg slice.svg\n"
            "x3 impedance --stackup stackup.json --layer Top --width-mm 0.15 --sweep-freq 0.5,1,2.5,5,10 --json",
        ),
        related=(
            ("Impedance Field Solver Deep Dive", "../../impedance_solver.md"),
            ("3D Z-Stack Timing & Via-Stub Deep Dive", "../../zstack_timing.md"),
            ("DRC, Timing & Semantic Polygon Repour Guide", "../../drc_and_pour.md"),
            ("acr drc", "drc.md"),
            ("acr timing", "timing.md"),
        ),
        walkthrough=(
            "## Visual SVG Output Examples\n"
            "\n"
            "Passing `--svg PATH` renders a self-contained SVG directly from the "
            "2D finite-volume field solution, overlaying the `|E|` field-strength "
            "heatmap with smooth equipotential contours (solid) and charge-weighted "
            "E-field streamlines (dashed).\n"
            "\n"
            "### 50 ohm Microstrip Width Synthesis\n"
            "\n"
            "```powershell\n"
            'x3 impedance --stackup rigid_flex_impedance_backdrill.stackupx --layer "Top Layer" --target-ohm 50 --etch-factor 2.5 --svg microstrip_50ohm.svg\n'
            "```\n"
            "\n"
            "![50 ohm microstrip cross-section with |E| heatmap, equipotential contours, and E-field streamlines](../../../assets/images/impedance_cli/microstrip_50ohm.svg)\n"
            "\n"
            "*Synthesized trapezoidal top-layer microstrip (`W = 0.1223 mm`, `Z0 = 50.00 ohm`, `5.9745 ps/mm`) with conformal solder mask and reference plane below.*\n"
            "\n"
            "### 100 ohm Edge-Coupled Differential Pair Synthesis\n"
            "\n"
            "```powershell\n"
            'x3 impedance --stackup rigid_flex_impedance_backdrill.stackupx --layer "Top Layer" --target-ohm 100 --diff-gap-mm 0.15 --etch-factor 2.5 --svg diffpair_100ohm.svg\n'
            "```\n"
            "\n"
            "![100 ohm edge-coupled differential pair cross-section showing odd-mode |E| field, equipotentials, and streamlines](../../../assets/images/impedance_cli/diffpair_100ohm.svg)\n"
            "\n"
            "*Synthesized odd-mode differential pair (`W = 0.1011 mm`, `gap = 0.1500 mm`, `Zdiff = 100.00 ohm`) showing symmetric dipole field lines bridging the gap and terminating on the return plane.*\n"
            "\n"
            "### Along-Trace Differential-Pair Slicing (`Z0(s)` + Worst-Station Plane Void)\n"
            "\n"
            "```powershell\n"
            "x3 impedance synthetic_6l_serdes.PcbDoc --diff-pair SERDES_TX --step-mm 0.4 --svg slicer_discontinuity_demo.svg\n"
            "```\n"
            "\n"
            "![Along-trace Z0(s) impedance profile and worst-station plane-void cross-section inset for SERDES_TX](../../../assets/images/impedance_cli/slicer_discontinuity_demo.svg)\n"
            "\n"
            "*6-layer synthetic `SERDES_TX` differential pair (`25.00 mm`, nominal `100.04 ohm`) stepping through an uncoupled BGA breakout, coupled neck-down, nominal microstrip, Layer 2 return-plane void (`worst: plane_void`, `124.57 ohm`), and a via transition into Layer 3 inner stripline. The worst-station inset shows the field plunging through the Layer 2 slot down to the solid Layer 4 backing plane.*"
        ),
    ),
}

NATIVE_EXTRA_OPTIONS: dict[str, tuple[NativeOptionSpec, ...]] = {
    "drc": (
        NativeOptionSpec(
            flag="`--velocity-source` `<SRC>`",
            default="`auto`",
            description=(
                "Trace propagation velocity source for `Length` and `MatchedLengths` "
                "delay evaluation: `auto` (saved impedance profile, else analytic), "
                "`profile`, `analytic`, or `field-solver` (`field_solver`, uses the "
                "[2D quasi-TEM field solver](../../impedance_solver.md))."
            ),
        ),
    ),
    "timing": (
        NativeOptionSpec(
            flag="`--velocity-source` `field-solver`",
            default="`auto`",
            description=(
                "Extends `--velocity-source` beyond Python's `auto`, `profile`, and "
                "`analytic` choices with `field-solver` (`field_solver`), evaluating "
                "per-layer propagation velocity with the "
                "[2D quasi-TEM field solver](../../impedance_solver.md)."
            ),
        ),
    ),
    "fab": (
        NativeOptionSpec(
            flag="`--installed-fonts-list` `<FILE>`",
            default="—",
            description=(
                "Path to a newline-delimited list of font family names treated as "
                "installed when resolving TrueType text."
            ),
        ),
        NativeOptionSpec(
            flag="`--output-moment` `<YYYY-MM-DDTHH:MM:SS>`",
            default="—",
            description=(
                "Fixed local timestamp for deterministic Gerber and IPC-2581 header "
                "generation."
            ),
        ),
    ),
    "gerbz": (
        NativeOptionSpec(
            flag="`--installed-fonts-list` `<FILE>`",
            default="—",
            description=(
                "Path to a newline-delimited list of font family names treated as "
                "installed when resolving TrueType text."
            ),
        ),
        NativeOptionSpec(
            flag="`--output-moment` `<YYYY-MM-DDTHH:MM:SS>`",
            default="—",
            description=(
                "Fixed local timestamp for deterministic Gerber header generation."
            ),
        ),
    ),
    "ipc2581": (
        NativeOptionSpec(
            flag="`--installed-fonts-list` `<FILE>`",
            default="—",
            description=(
                "Path to a newline-delimited list of font family names treated as "
                "installed when resolving TrueType text."
            ),
        ),
        NativeOptionSpec(
            flag="`--output-moment` `<YYYY-MM-DDTHH:MM:SS>`",
            default="—",
            description=(
                "Fixed local timestamp for deterministic IPC-2581 header generation."
            ),
        ),
    ),
    "odbpp": (
        NativeOptionSpec(
            flag="`--installed-fonts-list` `<FILE>`",
            default="—",
            description=(
                "Path to a newline-delimited list of font family names treated as "
                "installed when resolving TrueType text."
            ),
        ),
        NativeOptionSpec(
            flag="`--output-moment` `<YYYY-MM-DDTHH:MM:SS>`",
            default="—",
            description=(
                "Fixed local timestamp for deterministic ODB++ package headers."
            ),
        ),
    ),
    "pcb-svg": (
        NativeOptionSpec(
            flag="`--init-config`",
            default="`False`",
            description="Write a starter `pcb-svg.jsonc` template and exit.",
        ),
        NativeOptionSpec(
            flag="`--preset` `<NAME>`",
            default="`pcb-svg`",
            description="Rendering configuration preset *(choices: `pcb-svg`, `toon`)*.",
        ),
        NativeOptionSpec(
            flag="`--theme` `<NAME>`",
            default="—",
            description="Optional toon illustration theme name.",
        ),
        NativeOptionSpec(
            flag="`--side` `<SIDE>`",
            default="`both`",
            description="Illustration side for the `toon` preset *(choices: `top`, `bottom`, `both`)*.",
        ),
        NativeOptionSpec(
            flag="`--variant` `<NAME>`",
            default="—",
            description="Project assembly variant name.",
        ),
        NativeOptionSpec(
            flag="`--footprints` `<LIST>`",
            default="—",
            description="Comma-separated footprint names to render from a `.PcbLib`.",
        ),
        NativeOptionSpec(
            flag="`--mirror`, `--no-mirror`",
            default="—",
            description="Force or disable horizontal mirroring on bottom views.",
        ),
        NativeOptionSpec(
            flag="`--clip-to-outline`, `--no-clip-to-outline`",
            default="—",
            description="Enable or disable clipping layers to the board profile outline.",
        ),
        NativeOptionSpec(
            flag="`--clip-holes`, `--no-clip-holes`",
            default="—",
            description="Enable or disable clipping physical drill holes from copper layers.",
        ),
        NativeOptionSpec(
            flag="`--no-metadata`",
            default="`False`",
            description="Omit the `<metadata>` block from emitted SVGs.",
        ),
        NativeOptionSpec(
            flag="`--json`",
            default="`False`",
            description="Print the run summary as JSON to `stdout`.",
        ),
    ),
    "vdoc": (
        NativeOptionSpec(
            flag="`--cache-dir` `<DIR>`",
            default="—",
            description="Directory for the persistent 3D model and HLR projection disk cache.",
        ),
        NativeOptionSpec(
            flag="`--no-cache`",
            default="`False`",
            description="Disable the persistent disk HLR projection cache for this run.",
        ),
    ),
    "json-dump": (
        NativeOptionSpec(
            flag="`--tagged`",
            default="`False`",
            description=(
                "Emit tagged schematic JSON output. Native `x3 json-dump` accepts "
                "`.SchDoc` or `.SchLib` and writes JSON directly to `stdout`."
            ),
        ),
    ),
    "inspect": (
        NativeOptionSpec(
            flag="`system-nets --template` `<FILE>`",
            default="—",
            description=(
                "Write a fresh CSV or grouped JSON rename template alongside "
                "`x3 inspect system-nets`."
            ),
        ),
        NativeOptionSpec(
            flag="`system-nets --json` `<FILE>`",
            default="—",
            description=(
                "Write grouped system-net inspection JSON (connections and naming "
                "objects) to `<FILE>`."
            ),
        ),
        NativeOptionSpec(
            flag="`mba [FILE.MbaDoc|PROJECT.PrjMbd] --json`",
            default="`False`",
            description=(
                "**Native `x3` only:** Inspect Multi-Board 3D Assemblies (`.MbaDoc` "
                "or all assembly members of a `.PrjMbd`) headlessly without opening "
                "Altium, emitting `altium_cruncher.mba_inspect.a0` JSON on `stdout` "
                "(engine family, archive size, parts, poses, mates, 3D STEP/cache "
                "health, repeated C0 board groups, and Altium UI stall-risk warnings)."
            ),
        ),
        NativeOptionSpec(
            flag="`mba -o`, `mba --output` `<FILE>`",
            default="—",
            description=(
                "**Native `x3` only:** Write `altium_cruncher.mba_inspect.a0` JSON to "
                "a fresh file (never overwrites existing files)."
            ),
        ),
        NativeOptionSpec(
            flag="`mba --no-color`",
            default="`False`",
            description=(
                "**Native `x3` only:** Disable ANSI colors on `stderr` when rendering "
                "`x3 inspect mba` terminal tables."
            ),
        ),
    ),
    "sch-svg": (
        NativeOptionSpec(
            flag="`--quiet`, `--verbose`, `--log-level` `<LEVEL>`",
            default="`info`",
            description=(
                "Accepted directly after `x3 sch-svg` (in addition to global root "
                "placement) to control progress logging on `stderr` "
                "*(choices: `debug`, `info`, `warning`, `error`, `critical`)*."
            ),
        ),
    ),
}


def _runtime_label(name: str) -> str:
    if name in NATIVE_ONLY_COMMANDS:
        return "`Native (x3)`"
    if name in NATIVE_COMMANDS:
        return "`Python (acr)` · `Native (Rust)`"
    return "`Python (acr)`"


CATEGORIES: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    (
        "Fabrication & Manufacturing Outputs",
        "See [Fabrication & Outputs](fab.md) for board exports and settings in `fab.jsonc`, `vdoc.jsonc`, `pcb-layer-step.jsonc`, `board-3d.jsonc`, and `bom.config`, and [DRC & Semantic Polygon Repour](../drc_and_pour.md) for experimental DRC, Z-stack timing, and `--repour` usage.",
        (
            "drc",
            "timing",
            "impedance",
            "fab",
            "gerbz",
            "ipc2581",
            "odbpp",
            "vdoc",
            "bom",
            "pnp",
            "jlc",
            "pcb-layer-step",
            "step",
            "glb",
        ),
    ),
    (
        "PCB & Schematic Visualization",
        "See [Rendering & Design Review](rendering.md) for detailed workflows, `pcb.svg.config`, and `toon.config`.",
        ("pcb-svg", "toon", "sch-svg", "sch-ir", "svg", "design"),
    ),
    (
        "Compilation & Project Analysis",
        "Project compilation, inspection, refactoring, variants, notes, and structured dumps.",
        (
            "compile",
            "inspect",
            "refactor",
            "json-dump",
            "notes",
            "variants",
            "megamaid",
        ),
    ),
    (
        "Libraries, Assets & Importers",
        "Library inventory, extraction, splitting, merging, cleanup, and EasyEDA import.",
        ("extract", "libraries", "merge", "split", "easyeda-import", "clean"),
    ),
    (
        "Document Authoring, Change Orders & Board Planning",
        "See [Monkey Change Orders (MCO)](mco.md) for the complete 38-operation catalog, JSONC envelope schema, and recipes.",
        ("mco", "prjpcb", "schdoc", "schlib", "pcbdoc", "pcblib", "mate"),
    ),
    (
        "Windows Altium Designer Automation & Utilities",
        "Desktop automation commands require an installed copy of Altium Designer on Windows; all other `acr` commands run cross-platform. See [Launcher & OutJobs](../launcher_outjob.md).",
        ("launch", "outjob", "installs", "profiles", "version"),
    ),
)

COMMAND_META: dict[str, CommandMeta] = {
    "drc": CommandMeta(
        category="Fabrication & Manufacturing Outputs",
        guide_link=(
            "DRC, Timing & Semantic Polygon Repour Guide (Experimental)",
            "../../drc_and_pour.md",
        ),
        extra_note=(
            "**Experimental (first release):** Headless PCB Design Rule Check (`acr drc` / "
            "`x3 drc`) and semantic polygon repour (`--repour`) are new in this "
            "release. Built-in evaluators cover 15 rule families (`Clearance`, `ShortCircuit`, "
            "`BoardOutlineClearance`, `UnpouredPolygon`, `UnRoutedNet`, `Width`, `HoleSize`, "
            "`HoleToHoleClearance`, `MinimumAnnularRing`, `AcuteAngle`, `NetAntennae`, "
            "`Creepage`, `Length`, `MatchedLengths`, and `BackDrilling`); other Altium rule "
            "kinds are explicitly reported in `coverage.unsupported_rule_kinds` rather than "
            "silently passed. Terminal runs render a colorized `CruncherUI` summary table on "
            "`stderr` showing violating rules by default (pass `--show-passed` to include clean "
            "evaluated rules, `--show-waived` for waived entries, `--limit N` / `--all` to "
            "control displayed violations, and `--no-color` for plain text). Pass `--rules` or "
            "`--exclude-rules` to select built-in rules (unknown names fail fast with exit `2`), "
            "`--list-rules` to inspect built-in rules (and board-enabled counts when `FILE` is "
            "passed, `schema: drc.rules.a0`), `--strict-connections` to force "
            "`CHECKBADCONNECTIONS=TRUE` on `UnRoutedNet`, `--via-mode true-z` to evaluate "
            "`Length` and `MatchedLengths` with layer-to-layer Z-axis via delays "
            "([AOD-092](../../altium_output_differences.md#aod-092)), and `-o PATH` or `--json` "
            "to emit structured `drc.cli.a0` JSON (including `status`, `active_violation_count`, "
            "`waived_violation_count`, and `error_count`). Exit code is `0` when clean (or with "
            "`--no-fail`), `1` when active non-waived violations are found or I/O fails, and "
            "`2` on invalid arguments. **Sign-off & tapeout note:** `acr drc` and `x3 drc` are "
            "high-speed offline, routing, and CI companions; always run Altium Designer's "
            "built-in Design Rule Checker before final design sign-off and tapeout (see the "
            "[DRC Guide](../../drc_and_pour.md))."
        ),
        examples=(
            "# Run all 15 built-in DRC rules with colored CruncherUI summary output\nacr drc board.PcbDoc",
            "# Include clean evaluated rules in the summary table and print every violation\nacr drc board.PcbDoc --show-passed --all",
            "# List the 15 built-in rule kinds (or inspect enabled counts on a board)\nacr drc --list-rules\nacr drc --list-rules board.PcbDoc --json",
            "# Evaluate Length / MatchedLengths under true layer-to-layer Z-axis via delays\nacr drc board.PcbDoc --via-mode true-z --rules Length,MatchedLengths,BackDrilling",
            "# Force strict incomplete-connection checking and exclude silkscreen-independent rules\nacr drc board.PcbDoc --strict-connections --exclude-rules AcuteAngle",
            "# Run DRC against semantically repoured signal-layer polygons and save JSON to disk\nacr drc board.PcbDoc --repour -o out/drc_report.json",
            "# Run a focused rule subset and emit structured JSON (drc.cli.a0) on stdout\nacr drc project.PrjPcb --rules Clearance,ShortCircuit,UnRoutedNet --json",
            "# Honor saved Design Rule Checker batch checkboxes and also print waived violations\nacr drc board.PcbDoc --batch-options --show-waived --no-fail",
        ),
        related=(
            ("DRC & Semantic Polygon Repour Guide", "../../drc_and_pour.md"),
            ("3D Z-Stack Timing & Via-Stub Deep Dive", "../../zstack_timing.md"),
            ("Impedance Field Solver Deep Dive", "../../impedance_solver.md"),
            ("acr timing", "timing.md"),
            ("x3 impedance", "impedance.md"),
            ("Fab & FabView Python Guide", "../../fab.md"),
            ("Known Limitations", "../../known_limitations.md"),
            ("acr fab", "fab.md"),
            ("acr gerbz", "gerbz.md"),
            ("acr odbpp", "odbpp.md"),
            ("acr ipc2581", "ipc2581.md"),
        ),
    ),
    "timing": CommandMeta(
        category="Fabrication & Manufacturing Outputs",
        guide_link=(
            "DRC, Timing & Semantic Polygon Repour Guide (Experimental)",
            "../../drc_and_pour.md",
        ),
        extra_note=(
            "**Experimental (first release):** 3D Z-stack timing, multi-hop xSignal delay "
            "budgeting, net-class and differential-pair P/N skew summaries, backdrill-aware "
            "via-stub resonance (`f_qtr`), zero-trace board inventory (`--list`, schema "
            "`timing.list.a0`), and `Vias6` true-Z back-annotation (`acr timing` / `x3 timing`, "
            "schema `timing.cli.a0`). Terminal runs render colorized `CruncherUI` tables on "
            "`stderr` with `--sort`, `--min-stub-mm`, `--limit` / `--all`, and `--no-color`. "
            "Select targets with comma-separated `--xsignal`, `--class` (prefers xSignal class "
            "on match, else falls back to net class), `--net-class`, `--net`, `--diff-pair`, or "
            "`--include-nets`. Defaults to `--via-mode true-z` (layer-to-layer Z-axis via delay "
            "across dielectric plies, [AOD-092](../../altium_output_differences.md#aod-092)); "
            "pass `--via-mode compare` to inspect Altium-compatible (`0.0 ps` for unannotated "
            "vias) vs. True-Z deltas side by side. See the "
            "[3D Z-Stack Timing & Via-Stub Deep Dive](../../zstack_timing.md) for equations, "
            "stub resonance physics, and back-annotation scaling details. Mode-dispatched `-o` / "
            "`--output PATH` writes a structured JSON report by default, or writes the updated "
            "`.PcbDoc` when combined with `--back-annotate-vias`."
        ),
        examples=(
            "# Inspect available xSignals, classes, and differential pairs without tracing\nacr timing board.PcbDoc --list",
            "# Analyze 3D Z-stack timing and via stubs across xSignals\nacr timing board.PcbDoc",
            "# Compare True-Z vs. Altium-compatible timing for an xSignal class or net class\nacr timing board.PcbDoc --via-mode compare --class SERDES_10G_LANE0\nacr timing board.PcbDoc --net-class DDR4_DQ --sort delay",
            "# Report differential-pair P/N intra-pair skew and save timing.cli.a0 JSON\nacr timing board.PcbDoc --diff-pair PCIEC_TX0,PCIEC_RX0 -o out/timing.json",
            "# Back-annotate true layer-to-layer Z-axis delay into routed signal vias\nacr timing board.PcbDoc --back-annotate-vias -o board_back_annotated.PcbDoc",
            "# Emit structured timing.cli.a0 JSON report to stdout\nacr timing board.PcbDoc --via-mode compare --json",
        ),
        related=(
            ("3D Z-Stack Timing & Via-Stub Deep Dive", "../../zstack_timing.md"),
            ("DRC, Timing & Semantic Polygon Repour Guide", "../../drc_and_pour.md"),
            ("Impedance Field Solver Deep Dive", "../../impedance_solver.md"),
            ("acr drc", "drc.md"),
            ("x3 impedance", "impedance.md"),
            (
                "Altium Output Differences (AOD-092)",
                "../../altium_output_differences.md#aod-092",
            ),
            ("Known Limitations", "../../known_limitations.md"),
        ),
    ),
    "fab": CommandMeta(
        category="Fabrication & Manufacturing Outputs",
        guide_link=(
            "Fabrication & Outputs: acr fab",
            "../fab.md#acr-fab-acr-gerbz-acr-ipc2581-and-acr-odbpp",
        ),
        config_file="`fab.jsonc` (`fab_config.a0`)",
        examples=(
            "# Generate a starter commented fab.jsonc template\nacr fab --init-config --config fab.jsonc",
            "# Run all configured outputs (Gerber X2, NC drill, optional IPC-2581B and ODB++)\nacr fab project.PrjPcb --config fab.jsonc -o out/fab",
            "# Override to plain Gerber X1 and force IPC-2581B + ODB++ on for one run\nacr fab board.PcbDoc --x1 --ipc2581 --odbpp -o out/fab",
            "# Recompute active signal-layer polygon pours before lowering outputs (experimental)\nacr fab board.PcbDoc --repour -o out/fab",
        ),
        related=(
            ("Fab & FabView Python Guide", "../../fab.md"),
            ("Gerber & NC Drill Guide", "../../gerber.md"),
            ("IPC-2581B Guide", "../../ipc2581.md"),
            ("ODB++ Guide", "../../odbpp.md"),
            ("Virtual Fab Layers", "../../virtual_layers.md"),
            ("Gerber Format Contract", "../../format_contracts/gerber.md"),
            ("acr gerbz", "gerbz.md"),
            ("acr ipc2581", "ipc2581.md"),
            ("acr odbpp", "odbpp.md"),
            ("acr vdoc", "vdoc.md"),
        ),
    ),
    "gerbz": CommandMeta(
        category="Fabrication & Manufacturing Outputs",
        guide_link=(
            "Fabrication & Outputs: acr gerbz",
            "../fab.md#acr-fab-acr-gerbz-acr-ipc2581-and-acr-odbpp",
        ),
        config_file="`fab.jsonc` (`fab_config.a0`)",
        examples=(
            "# Emit Gerber X2 + Excellon NC drill only (ignoring outputs.ipc2581 and outputs.odbpp)\nacr gerbz board.PcbDoc -o out/gerbers",
            "# Emit plain Gerber X1 using an explicit fab.jsonc\nacr gerbz project.PrjPcb --config fab.jsonc --x1 -o out/gerbers",
        ),
        related=(
            ("Gerber & NC Drill Guide", "../../gerber.md"),
            ("Gerber Format Contract", "../../format_contracts/gerber.md"),
            ("Virtual Fab Layers", "../../virtual_layers.md"),
            ("acr fab", "fab.md"),
            ("acr ipc2581", "ipc2581.md"),
            ("acr odbpp", "odbpp.md"),
        ),
    ),
    "ipc2581": CommandMeta(
        category="Fabrication & Manufacturing Outputs",
        guide_link=(
            "Fabrication & Outputs: acr ipc2581",
            "../fab.md#acr-fab-acr-gerbz-acr-ipc2581-and-acr-odbpp",
        ),
        config_file="`fab.jsonc` (`fab_config.a0`)",
        examples=(
            "# Emit IPC-2581B (.cvg) package only\nacr ipc2581 board.PcbDoc -o out/ipc2581",
            "# Emit IPC-2581B with a custom fab.jsonc configuration\nacr ipc2581 project.PrjPcb --config fab.jsonc -o out/ipc2581",
        ),
        related=(
            ("IPC-2581B Guide", "../../ipc2581.md"),
            ("Fab & FabView: IPC-2581B", "../../fab.md#ipc-2581b-to_ipc2581"),
            ("Virtual Fab Layers", "../../virtual_layers.md"),
            ("acr fab", "fab.md"),
            ("acr gerbz", "gerbz.md"),
            ("acr odbpp", "odbpp.md"),
        ),
    ),
    "odbpp": CommandMeta(
        category="Fabrication & Manufacturing Outputs",
        guide_link=(
            "Fabrication & Outputs: acr odbpp",
            "../fab.md#acr-fab-acr-gerbz-acr-ipc2581-and-acr-odbpp",
        ),
        config_file="`fab.jsonc` (`fab_config.a0`)",
        examples=(
            "# Emit an ODB++ .tgz package (default: inch, tgz, positive planes)\nacr odbpp board.PcbDoc -o out/odbpp",
            "# Emit metric ODB++ .zip with negative internal planes and JSON summary\nacr odbpp board.PcbDoc -o out/odbpp --units mm --archive zip --plane-mode negative --json",
            "# Include explicit virtual layers or omit them for a run\nacr odbpp board.PcbDoc -o out/odbpp --virtual-layers CUTOUTS --virtual-layers PIN1_TOP\nacr odbpp board.PcbDoc -o out/odbpp --no-virtual-layers",
            "# Emit an unpacked ODB++ directory tree with explicit job name\nacr odbpp project.PrjPcb -o out/odbpp --archive directory --job-name rev_c",
        ),
        related=(
            ("ODB++ Guide", "../../odbpp.md"),
            ("Fab & FabView: ODB++", "../../fab.md#odb-to_odbpp"),
            ("Virtual Fab Layers", "../../virtual_layers.md"),
            ("acr fab", "fab.md"),
            ("acr gerbz", "gerbz.md"),
            ("acr ipc2581", "ipc2581.md"),
        ),
    ),
    "vdoc": CommandMeta(
        category="Fabrication & Manufacturing Outputs",
        guide_link=(
            "Fabrication & Outputs: acr vdoc",
            "../fab.md#acr-vdoc-and-vdocjsonc",
        ),
        config_file="`vdoc.jsonc` (`vdoc_config.a0`; inherits sibling `fab.jsonc` read-only)",
        examples=(
            "# Create a starter vdoc.jsonc with safe MECHANICAL35..51 defaults\nacr vdoc --init-config --config vdoc.jsonc",
            "# Preview baking without writing files\nacr vdoc project.PrjPcb --dry-run",
            "# Bake in place (writes <board>.PcbDoc.bak first, blocks on occupied layers)\nacr vdoc project.PrjPcb",
            "# Bake specific layers to a separate output file\nacr vdoc board.PcbDoc -o out/board_vdoc.PcbDoc --layers CUTOUTS,PIN1_TOP,PAD_LABELS_TOP",
            "# Clear previously baked virtual layers and hide emptied mechanical layers\nacr vdoc project.PrjPcb --clear",
        ),
        related=(
            ("Virtual Fab Layers Guide", "../../virtual_layers.md"),
            ("Monkey Change Orders (MCO)", "../mco.md"),
            ("acr fab", "fab.md"),
        ),
    ),
    "bom": CommandMeta(
        category="Fabrication & Manufacturing Outputs",
        guide_link=(
            "Fabrication & Outputs: acr bom",
            "../fab.md#acr-bom-acr-pnp-acr-jlc-and-bomconfig",
        ),
        config_file="`bom.config` / `bom-pnp.jsonc` (`altium_cruncher.bom.config.a0`)",
        examples=(
            "# Write a starter BOM/PnP JSONC config template\nacr bom --write-config bom-pnp.jsonc",
            "# Export grouped BOM (raw JSON + formatted XLSX, DNP rows at end)\nacr bom project.PrjPcb --config bom-pnp.jsonc -o out/bom",
        ),
        related=(
            ("acr pnp", "pnp.md"),
            ("acr jlc", "jlc.md"),
            ("AltiumDesign & Compiled Design", "../../altium_design.md"),
        ),
    ),
    "pnp": CommandMeta(
        category="Fabrication & Manufacturing Outputs",
        guide_link=(
            "Fabrication & Outputs: acr pnp",
            "../fab.md#acr-bom-acr-pnp-acr-jlc-and-bomconfig",
        ),
        config_file="`bom.config` / `bom-pnp.jsonc` (`altium_cruncher.bom.config.a0`)",
        examples=(
            "# Export Pick & Place table from an Altium project\nacr pnp project.PrjPcb -o out/pnp",
            "# Export Pick & Place with an explicit bom-pnp.jsonc config\nacr pnp project.PrjPcb --config bom-pnp.jsonc -o out/pnp",
        ),
        related=(
            ("acr bom", "bom.md"),
            ("acr jlc", "jlc.md"),
            ("Fab & FabView", "../../fab.md"),
        ),
    ),
    "jlc": CommandMeta(
        category="Fabrication & Manufacturing Outputs",
        guide_link=(
            "Fabrication & Outputs: acr jlc",
            "../fab.md#acr-bom-acr-pnp-acr-jlc-and-bomconfig",
        ),
        config_file="`bom.config` / `bom-pnp.jsonc` (`altium_cruncher.bom.config.a0`)",
        examples=(
            "# Generate JLCPCB BOM + CPL XLSX bundle and inspect missing LCSC parts\nacr jlc project.PrjPcb -o out/jlc",
            "# Run with an explicit bom-pnp.jsonc configuration\nacr jlc project.PrjPcb --config bom-pnp.jsonc -o out/jlc",
        ),
        related=(
            ("acr bom", "bom.md"),
            ("acr pnp", "pnp.md"),
        ),
    ),
    "pcb-layer-step": CommandMeta(
        category="Fabrication & Manufacturing Outputs",
        guide_link=(
            "Fabrication & Outputs: acr pcb-layer-step",
            "../fab.md#acr-pcb-layer-step-and-pcb-layer-stepjsonc",
        ),
        config_file="`pcb-layer-step.jsonc` (`altium_cruncher.pcb_layer_step.config.a0`)",
        examples=(
            "# Generate a commented starter pcb-layer-step.jsonc config\nacr pcb-layer-step --init-config --config pcb-layer-step.jsonc",
            "# Export 3D alignment STEP models using sibling pcb-layer-step.jsonc\nacr pcb-layer-step board.PcbDoc -o out/step",
            "# Emit board outline only\nacr pcb-layer-step board.PcbDoc --outline-only -o out/outline",
        ),
        related=(
            ("Monkey Change Orders: pcbdoc.export_layer_step", "../mco.md"),
            ("acr mate", "mate.md"),
        ),
    ),
    "step": CommandMeta(
        category="Fabrication & Manufacturing Outputs",
        guide_link=("Board export settings", "../fab.md#whole-board-step-and-glb"),
        config_file="`board-3d.jsonc`",
        extra_note=(
            "Run `acr step` (pure Python + `wn-geometer`) or `x3 step` (native Rust + `geometer`) "
            "in your PCB project folder. For a board named `foo_board.PcbDoc`, "
            "open `output/step/foo_board.step` in your mechanical CAD tool."
        ),
        examples=(
            "# Export a populated board with compact STEP defaults (inner copper, designators, and via barrels off)\n"
            "acr step",
            "# Opt in to internal copper and printed reference designators, and exclude shield models\n"
            'acr step --inner-copper --designators --exclude-component-model "SH*"',
            "# Export component pads only, skip pours, and include plated via barrels\n"
            "x3 step --no-board-copper --no-copper-polygons --via-barrels",
            "# Make a shared AP214 assembly with blue, partly transparent solder mask\n"
            'acr step --step-schema ap214 --mask-color "#245DA5" --mask-opacity 0.65',
            "# Write a commented starter board-3d.jsonc template\n"
            "acr step --write-config board-3d.jsonc",
            "# Make a bare board for an enclosure fit check\n"
            "x3 step product.PrjPcb --doc foo_board.PcbDoc --no-component-models --no-board-models -o fit-check",
        ),
        walkthrough="""## Find a component in CAD

Expand the assembly tree and search for `foo_board__U1`. The prefix is the PcbDoc filename without its extension. Repeated packages share their stored model, and each placement has its own name and position. A component with several 3D bodies has one entry for the component with its bodies underneath.

`acr step` runs in pure Python using `wn-geometer` (no `x3` binary required); `x3 step` is the standalone native Rust equivalent. Both build the analytic board stack via Geometer's Micro-STEP writer (`geometer.micro_step` / `geometer-micro-step`). Single-board bare exports write Micro-STEP directly without launching `geometer`, while populated boards and instanced panels invoke Geometer (`step-assembly`) to merge component and free board-level 3D bodies (including cylinders, spheres and extrusions drawn in Altium). Place the matching Geometer executable beside `x3`, install `wn-geometer` in your Python environment, or set `GEOMETER_EXE` to its full path.

The board contains the dielectric stack, copper, solder mask and printed silk. For compact mechanical CAD assemblies, `inner_copper`, `designators`, and `via_barrels` all default to **off** in STEP; pass `--inner-copper`, `--designators`, or `--via-barrels` to include them, or `--drills none` to skip cutting holes. Removing copper layers leaves board thickness and component heights unchanged. Mask opacity runs from `0` (clear) to `1` (opaque) in both AP242 and AP214. If a supplier needs AP214, use `--step-schema ap214`.

### Embedded board array panels

When exporting a panel `.PcbDoc` with embedded board array steps, each unique child `.PcbDoc` is built once and instanced at every array placement (including rotated and mirrored copies) with its footprint subtracted from the parent panel slab. If a child `.PcbDoc` is missing on disk or cyclic, the command emits a warning and falls back gracefully to the flattened geometry stored inside the panel `.PcbDoc`.

The main board's top copper surface is at Z = 0. A film takes its thickness from the stack. If the board has film artwork without a saved thickness, the export uses 0.015 mm for mask and 0.010 mm for silk. Counterbores use their saved depth and diameter. A countersunk hole keeps its cylindrical bore and the command reports the missing conical recess.""",
        related=(
            ("Open the board in Three.js with acr glb", "glb.md"),
            (
                "Make a fixture alignment model with acr pcb-layer-step",
                "pcb-layer-step.md",
            ),
        ),
    ),
    "glb": CommandMeta(
        category="Fabrication & Manufacturing Outputs",
        guide_link=("Board export settings", "../fab.md#whole-board-step-and-glb"),
        config_file="`board-3d.jsonc`",
        extra_note=(
            "Run `acr glb` (pure Python + `wn-geometer`) or `x3 glb` (native Rust + `geometer`) "
            "in your PCB project folder. For `foo_board.PcbDoc`, "
            "choose `output/glb/foo_board.glb` in the [PCB viewer](../../../assets/board-viewer.html)."
        ),
        examples=(
            "# Export a textured GLB with a standalone single-file HTML viewer\n"
            "acr glb --compression draco --html -o output/glb-draco",
            "# Raise baked PNG face-texture density to 80 px/mm (up to 4096 px)\n"
            "acr glb --texture-ppm 80 --texture-max-size 4096 -o output/glb-hi",
            "# Show the board artwork and include free 3D bodies, such as a mounting bracket\n"
            "acr glb --no-component-models --no-designators --no-footprint-graphics",
            "# Render outer copper, mask, and silk as 3D triangles instead of face textures\n"
            "x3 glb --surface-mode geometry --compression draco -o output/glb-geo",
        ),
        walkthrough="""## Show the board on your page

`acr glb` runs in pure Python using `wn-geometer` (no `x3` binary required); `x3 glb` is the standalone native Rust equivalent. Both pass the board stack, surface artwork, and 3D bodies to Geometer (`glb-assembly`), which handles native C++ 2D face-texture rasterization, triangle extrusion, STEP tessellation, and optional Google Draco mesh compression.

By default (`--surface-mode texture`), one GLB holds the board, its parts, and embedded PNG face textures painting outer copper, solder mask, and silkscreen while edges and drilled holes remain real 3D geometry. Control texture density with `--texture-ppm` (`1..500`, default `40`), mutually exclusive `--texture-ppi` (`25..12700`, where `1016 ppi = 40 ppm`), and `--texture-max-size` (`16..8192`, default `4096`). Mask opacity changes how much copper shows through the paint. Pass `--surface-mode geometry` to extrude outer copper, solder mask, and silkscreen (plus optional `--inner-copper`) as 3D triangle meshes instead of textures.

Pass `--html` (or set `"html_viewer": true` in `board-3d.jsonc`) to emit a minimal standalone single-file Three.js viewer (`<board>.html`) beside `<board>.glb` with the GLB embedded inline, orbit/arcball camera controls with inertia, a filterable scene tree, and a node metadata inspector that opens directly in a browser without a local server.

### Embedded board array panels

For panel `.PcbDoc` files with embedded board arrays, each unique child `.PcbDoc` is built once with its own shared textured slab (or extruded geometry) and instanced at every array placement, including rotated and mirrored copies. If a child `.PcbDoc` is missing on disk or cyclic, a warning is emitted and the exporter falls back to the flattened geometry stored inside the panel `.PcbDoc`.

In a Three.js app, add the loaded board to your existing scene. With the default `--metadata component`, each placed component node carries glTF `extras` (`occurrence`, `kind`, `designator`, `side`, plus optional `footprint`, `comment`, `description`, and `model_name`) exposed on `object.userData`, and board nodes carry `occurrence` and `kind: "board"`. Pass `--metadata minimal` to keep only `occurrence`.

```javascript
import { GLTFLoader } from "three/addons/loaders/GLTFLoader.js";

const loader = new GLTFLoader();
const board = await loader.loadAsync("./output/glb/foo_board.glb");
scene.add(board.scene);
```

### Open a Draco file

Draco compresses the mesh geometry (`KHR_draco_mesh_compression`) per primitive while preserving glTF instancing and embedded PNG face textures. Copy the contents of `three/examples/jsm/libs/draco/gltf/` from your installed Three.js package to a `draco/` folder on your site. Set the decoder path before calling `loadAsync`.

```javascript
import { DRACOLoader } from "three/addons/loaders/DRACOLoader.js";
import { GLTFLoader } from "three/addons/loaders/GLTFLoader.js";

const decoder = new DRACOLoader().setDecoderPath("./draco/");
const loader = new GLTFLoader().setDRACOLoader(decoder);
const board = await loader.loadAsync("./output/glb-draco/foo_board.glb");
scene.add(board.scene);
```

### Try the viewer offline

Save the [viewer HTML](../../../assets/board-viewer.html) as `board-viewer.html` in an empty folder. Run the following there, then open `http://localhost:8000/board-viewer.html?local` and choose a GLB. The browser reads both Three.js and the Draco decoder from that folder. To open a file beside the viewer directly, use `?local&model=foo_board.glb`.

```shell
npm install --no-save --package-lock=false three@0.161.0
python -m http.server 8000 --bind 127.0.0.1
```""",
        related=(
            (
                "Inspect the board with the PCB viewer",
                "../../../assets/board-viewer.html",
            ),
            ("Get a mechanical assembly with acr step", "step.md"),
            ("Three.js GLTFLoader", "https://threejs.org/docs/pages/GLTFLoader.html"),
            ("Three.js DRACOLoader", "https://threejs.org/docs/pages/DRACOLoader.html"),
        ),
    ),
    "pcb-svg": CommandMeta(
        category="PCB & Schematic Visualization",
        guide_link=(
            "Rendering & Design Review: acr pcb-svg",
            "../rendering.md#acr-pcb-svg-and-acr-toon",
        ),
        config_file="`pcb.svg.config` / `pcb.svg.jsonc` (`pcb.svg.config.a1`; inherits sibling `fab.jsonc` read-only)",
        examples=(
            "# Render configured PCB SVG views (auto-creates pcb.svg.config on first run)\nacr pcb-svg board.PcbDoc -o out/pcb_svg --workers 4",
            "# Use an explicit config path and select specific layers\nacr pcb-svg board.PcbDoc --config pcb.svg.jsonc --views layers --layers TOP,PIN1_TOP,PAD_LABELS_TOP -o out/pcb_svg",
        ),
        related=(
            ("Virtual Fab Layers", "../../virtual_layers.md"),
            ("SVG Format Contract", "../../format_contracts/svg.md"),
            ("acr toon", "toon.md"),
            ("acr svg", "svg.md"),
        ),
    ),
    "toon": CommandMeta(
        category="PCB & Schematic Visualization",
        guide_link=(
            "Rendering & Design Review: acr toon",
            "../rendering.md#acr-pcb-svg-and-acr-toon",
        ),
        config_file="`toon.config` / `toon.jsonc` (inherits sibling `fab.jsonc` read-only)",
        examples=(
            "# Render top and bottom illustrated PCB SVGs with built-in presets\nacr toon board.PcbDoc -o out/toon",
            "# Write an editable starter toon.jsonc configuration\nacr toon --write-config toon.jsonc",
        ),
        related=(
            ("acr pcb-svg", "pcb-svg.md"),
            ("Virtual Fab Layers", "../../virtual_layers.md"),
        ),
    ),
    "sch-svg": CommandMeta(
        category="PCB & Schematic Visualization",
        guide_link=(
            "Rendering & Design Review: acr sch-svg",
            "../rendering.md#acr-sch-svg-acr-sch-ir-and-acr-svg",
        ),
        examples=(
            "# Render schematic sheets or symbols to SVG via Paint IR A0\nacr sch-svg project.PrjPcb -o out/sch_svg",
            "# Render a single schematic sheet\nacr sch-svg sheet.SchDoc -o out/sch_svg",
        ),
        related=(
            ("Schematic Rendering & Paint IR", "../../sch_paint_ir.md"),
            ("acr sch-ir", "sch-ir.md"),
            ("acr svg", "svg.md"),
        ),
    ),
    "sch-ir": CommandMeta(
        category="PCB & Schematic Visualization",
        guide_link=(
            "Rendering & Design Review: acr sch-ir",
            "../rendering.md#acr-sch-svg-acr-sch-ir-and-acr-svg",
        ),
        examples=(
            "# Export Schematic Paint IR A0 JSON display lists to an output directory\nacr sch-ir sheet.SchDoc -o out/sch_ir",
            "# Export Paint IR for every sheet in a project\nacr sch-ir project.PrjPcb -o out/sch_ir",
        ),
        related=(
            ("Schematic Rendering & Paint IR", "../../sch_paint_ir.md"),
            ("acr sch-svg", "sch-svg.md"),
        ),
    ),
    "svg": CommandMeta(
        category="PCB & Schematic Visualization",
        guide_link=(
            "Rendering & Design Review: acr svg",
            "../rendering.md#acr-sch-svg-acr-sch-ir-and-acr-svg",
        ),
        examples=(
            "# Combined schematic + PCB SVG export for a full project\nacr svg project.PrjPcb -o out/svg",
            "# Export SVG for a single schematic or PCB document\nacr svg board.PcbDoc -o out/svg",
        ),
        related=(
            ("acr pcb-svg", "pcb-svg.md"),
            ("acr sch-svg", "sch-svg.md"),
        ),
    ),
    "design": CommandMeta(
        category="PCB & Schematic Visualization",
        guide_link=(
            "Rendering & Design Review: acr design",
            "../rendering.md#acr-design-aliases-design-review-dr",
        ),
        examples=(
            "# Generate an agent-first single-board design-review bundle\nacr dr project.PrjPcb -o out/review",
            "# Generate a multi-board system review bundle (.PrjMbd)\nacr dr system.PrjMbd -o out/system_review",
            "# Include raw parsed schematic source JSONs for deep debugging\nacr dr project.PrjPcb --include-source-docs -o out/review",
        ),
        related=(
            ("Multi-Board Systems", "../../multiboard.md"),
            ("AltiumDesign & Compiled Design", "../../altium_design.md"),
            ("acr compile", "compile.md"),
        ),
    ),
    "compile": CommandMeta(
        category="Compilation & Project Analysis",
        guide_link=("AltiumDesign & Compiled Design", "../../altium_design.md"),
        examples=(
            "# Export checked Design Compilation C0 JSON from a project\nacr compile project.PrjPcb -o out/compilation.json",
            "# Export checked Multi-Board System Compilation C0 JSON\nacr compile system.PrjMbd -o out/system_compilation.json",
        ),
        related=(
            ("AltiumDesign & Compiled Design", "../../altium_design.md"),
            ("Multi-Board Systems", "../../multiboard.md"),
            ("acr design", "design.md"),
        ),
    ),
    "inspect": CommandMeta(
        category="Compilation & Project Analysis",
        extra_note=(
            "**Experimental:** Read-only project, net, connector, and multi-board "
            "system endpoint inspection commands. Native `x3 inspect mba` additionally "
            "inspects `.MbaDoc` 3D assemblies (or all `.MbaDoc` members of a `.PrjMbd`) "
            "headlessly — reporting engine family, poses, mates, 3D STEP vs `.xbf`/`.c3d` "
            "cache health, repeated C0 board groups, and Altium UI stall-risk warnings "
            "without touching Altium."
        ),
        examples=(
            "# List projects discovered in a folder\nacr inspect projects .",
            "# Inspect compiled nets in a project\nacr inspect nets project.PrjPcb",
            "# Inspect cross-board system nets in a .PrjMbd\nacr inspect system-nets system.PrjMbd",
            "# Headlessly inspect a Multi-Board 3D Assembly (.MbaDoc or .PrjMbd) with native x3\nx3 inspect mba system.PrjMbd\nx3 inspect mba assembly.MbaDoc --json",
        ),
        related=(
            ("acr refactor", "refactor.md"),
            ("acr compile", "compile.md"),
            ("Multi-Board Systems", "../../multiboard.md"),
        ),
    ),
    "refactor": CommandMeta(
        category="Compilation & Project Analysis",
        extra_note="**Experimental:** Preview or stage verified schematic name refactors without directly overwriting source documents unless explicitly applied.",
        examples=(
            "# Preview a schematic name refactor on a project\nacr refactor project.PrjPcb --help",
        ),
        related=(
            ("acr inspect", "inspect.md"),
            ("Monkey Change Orders: schdoc.rename_source_fields", "../mco.md"),
        ),
    ),
    "json-dump": CommandMeta(
        category="Compilation & Project Analysis",
        examples=(
            "# Dump a parsed Altium document or library to developer inspection JSON\nacr json-dump board.PcbDoc -o out/dump",
        ),
        related=(
            ("Core API Patterns", "../../api_patterns/index.md"),
            ("JSON Schemas & TypeSpec", "../../schemas/index.md"),
        ),
    ),
    "notes": CommandMeta(
        category="Compilation & Project Analysis",
        examples=(
            "# Extract schematic notes, text frames, and free text to JSONC\nacr notes project.PrjPcb -o out/notes.jsonc",
        ),
        related=(
            ("SchDoc Guide", "../../schdoc.md"),
            ("acr design", "design.md"),
        ),
    ),
    "variants": CommandMeta(
        category="Compilation & Project Analysis",
        guide_link=("PrjPcb Guide: Variants", "../../prjpcb.md"),
        examples=(
            "# List assembly variants and DNP parts on a project\nacr variants list project.PrjPcb",
            "# Clone an assembly variant\nacr variants clone project.PrjPcb --source Prototype --name Production",
            "# Toggle one designator between fitted and DNP\nacr variants toggle-dnp project.PrjPcb --variant Production --designator J7",
        ),
        related=(
            ("PrjPcb Guide", "../../prjpcb.md"),
            (
                "Monkey Change Orders: Project & Variants",
                "../mco.md#project-variants-10-operations",
            ),
        ),
    ),
    "megamaid": CommandMeta(
        category="Compilation & Project Analysis",
        examples=(
            "# Decompose a PrjPcb into extracted libraries, BOM, netlist, and embedded assets\nacr megamaid project.PrjPcb -o out/megamaid",
        ),
        related=(
            ("Asset & Library Extraction", "../../api_patterns/assets.md"),
            ("acr extract", "extract.md"),
        ),
    ),
    "extract": CommandMeta(
        category="Libraries, Assets & Importers",
        guide_link=("Asset & Library Extraction", "../../api_patterns/assets.md"),
        examples=(
            "# Extract symbols and footprints from a project or document\nacr extract project.PrjPcb -o out/extracted",
            "# Extract source .SchLib and .PcbLib libraries from an .IntLib\nacr extract parts.IntLib -o out/intlib_sources",
        ),
        related=(
            ("Asset & Library Extraction", "../../api_patterns/assets.md"),
            ("IntLib Guide", "../../intlib.md"),
            ("acr megamaid", "megamaid.md"),
        ),
    ),
    "libraries": CommandMeta(
        category="Libraries, Assets & Importers",
        examples=(
            "# Scan a folder for .SchLib and .PcbLib libraries and inventory parts\nacr libraries ./libs",
        ),
        related=(
            ("SchLib Guide", "../../schlib.md"),
            ("PcbLib Guide", "../../pcblib.md"),
            ("acr merge", "merge.md"),
            ("acr split", "split.md"),
        ),
    ),
    "merge": CommandMeta(
        category="Libraries, Assets & Importers",
        examples=(
            "# Merge multiple .SchLib or .PcbLib files into one library\nacr merge ./libs -o out/merged.PcbLib",
        ),
        related=(
            ("acr split", "split.md"),
            ("acr libraries", "libraries.md"),
        ),
    ),
    "split": CommandMeta(
        category="Libraries, Assets & Importers",
        examples=(
            "# Split a multi-footprint .PcbLib into one file per footprint\nacr split parts.PcbLib -o out/split_footprints",
        ),
        related=(
            ("acr merge", "merge.md"),
            ("acr libraries", "libraries.md"),
        ),
    ),
    "easyeda-import": CommandMeta(
        category="Libraries, Assets & Importers",
        examples=(
            "# Import EasyEDA/LCSC symbol, footprint, and 3D model into Altium libraries\nacr easyeda-import C123456 -o out/easyeda",
        ),
        related=(
            ("SchLib Guide", "../../schlib.md"),
            ("PcbLib Guide", "../../pcblib.md"),
        ),
    ),
    "clean": CommandMeta(
        category="Libraries, Assets & Importers",
        config_file="`altium-clean.json` (`--config-type schematic`) or `altium-pcblib-clean.json` (`--config-type pcblib`)",
        examples=(
            "# Generate starter schematic or PcbLib cleanup config templates\nacr clean --init-config --config-type schematic\nacr clean --init-config --config-type pcblib",
            "# Run config-driven cleanup on a library or folder\nacr clean parts.PcbLib --config altium-pcblib-clean.json",
        ),
        related=(
            ("SchDoc Guide", "../../schdoc.md"),
            ("PcbLib Guide", "../../pcblib.md"),
        ),
    ),
    "mco": CommandMeta(
        category="Document Authoring, Change Orders & Board Planning",
        guide_link=("Monkey Change Orders (MCO) Guide", "../mco.md"),
        config_file="`*.mco.jsonc` (`altium_cruncher.mco.a0`)",
        examples=(
            "# Generate an editable starter MCO JSONC file\nacr mco init change_order.mco.jsonc",
            "# List all 38 built-in MCO operations\nacr mco list",
            "# Dry-run and execute an MCO file with JSON receipt\nacr mco run change_order.mco.jsonc --dry-run\nacr mco run change_order.mco.jsonc --json-output out/mco-report.json",
        ),
        related=(
            ("Monkey Change Orders (MCO) Full Catalog", "../mco.md"),
            ("acr vdoc", "vdoc.md"),
            ("acr mate", "mate.md"),
        ),
    ),
    "prjpcb": CommandMeta(
        category="Document Authoring, Change Orders & Board Planning",
        guide_link=("PrjPcb Guide", "../../prjpcb.md"),
        examples=(
            "# Create a new minimal .PrjPcb project\nacr prjpcb create out/board.PrjPcb",
            "# Add a schematic sheet to an existing project\nacr prjpcb add-sheet out/board.PrjPcb sheet1.SchDoc",
        ),
        related=(
            ("PrjPcb Guide", "../../prjpcb.md"),
            ("Monkey Change Orders (MCO)", "../mco.md"),
        ),
    ),
    "schdoc": CommandMeta(
        category="Document Authoring, Change Orders & Board Planning",
        guide_link=("SchDoc Guide", "../../schdoc.md"),
        examples=(
            "# Create a new .SchDoc document through MCO\nacr schdoc create out/sheet.SchDoc",
        ),
        related=(
            ("SchDoc Guide", "../../schdoc.md"),
            ("Monkey Change Orders (MCO)", "../mco.md"),
        ),
    ),
    "schlib": CommandMeta(
        category="Document Authoring, Change Orders & Board Planning",
        guide_link=("SchLib Guide", "../../schlib.md"),
        examples=(
            "# Create a new .SchLib library through MCO\nacr schlib create out/symbols.SchLib",
        ),
        related=(
            ("SchLib Guide", "../../schlib.md"),
            ("Monkey Change Orders (MCO)", "../mco.md"),
        ),
    ),
    "pcbdoc": CommandMeta(
        category="Document Authoring, Change Orders & Board Planning",
        guide_link=("PcbDoc Guide", "../../pcbdoc.md"),
        examples=(
            "# Create a new .PcbDoc board through MCO\nacr pcbdoc create out/board.PcbDoc",
        ),
        related=(
            ("PcbDoc Guide", "../../pcbdoc.md"),
            ("Monkey Change Orders (MCO)", "../mco.md"),
        ),
    ),
    "pcblib": CommandMeta(
        category="Document Authoring, Change Orders & Board Planning",
        guide_link=("PcbLib Guide", "../../pcblib.md"),
        examples=(
            "# Create a new .PcbLib footprint library through MCO\nacr pcblib create out/footprints.PcbLib",
        ),
        related=(
            ("PcbLib Guide", "../../pcblib.md"),
            ("Monkey Change Orders (MCO)", "../mco.md"),
        ),
    ),
    "mate": CommandMeta(
        category="Document Authoring, Change Orders & Board Planning",
        config_file="`mate.a0.jsonc` (fallback `mate.jsonc`; auto-created on first `acr mate` run)",
        examples=(
            "# Initialize or preview a mating-board plan\nacr mate init\nacr mate plan --config mate.a0.jsonc",
            "# Run mating-board project generation with dry-run first\nacr mate run --config mate.a0.jsonc --dry-run",
        ),
        related=(
            ("Monkey Change Orders (MCO)", "../mco.md"),
            ("acr pcb-layer-step", "pcb-layer-step.md"),
        ),
    ),
    "launch": CommandMeta(
        category="Windows Altium Designer Automation & Utilities",
        guide_link=("Launcher & OutJobs Guide", "../../launcher_outjob.md"),
        extra_note="**Windows only:** Requires a locally installed copy of Altium Designer (`X2.EXE`). Also installed as the standalone shortcut command **`ad`**.",
        examples=(
            "# Launch Altium Designer with a project or board (or use the `ad` shortcut)\nacr launch project.PrjPcb\nad project.PrjPcb",
        ),
        related=(
            ("Launcher & OutJobs Guide", "../../launcher_outjob.md"),
            ("acr installs", "installs.md"),
            ("acr outjob", "outjob.md"),
        ),
    ),
    "outjob": CommandMeta(
        category="Windows Altium Designer Automation & Utilities",
        guide_link=("Launcher & OutJobs Guide", "../../launcher_outjob.md"),
        extra_note="**Windows only:** Executes a project-bound `.OutJob` through locally installed Altium Designer (`X2.EXE`). Prefer `acr fab` for headless cross-platform Gerber/NC drill/IPC-2581B/ODB++ outputs.",
        examples=(
            "# Run a project-bound OutJob through Altium Designer\nacr outjob run project.PrjPcb --outjob fab.OutJob",
        ),
        related=(
            (
                "Launcher & OutJobs: Known Limitations",
                "../../launcher_outjob.md#4-known-limitations-and-operational-hazards",
            ),
            ("acr fab", "fab.md"),
        ),
    ),
    "installs": CommandMeta(
        category="Windows Altium Designer Automation & Utilities",
        guide_link=("Launcher & OutJobs Guide", "../../launcher_outjob.md"),
        extra_note="**Windows only:** Discovers installed Altium Designer versions.",
        examples=(
            "# List discovered local Altium Designer installs\nacr installs\nacr installs --json",
        ),
        related=(
            ("acr launch", "launch.md"),
            ("acr profiles", "profiles.md"),
        ),
    ),
    "profiles": CommandMeta(
        category="Windows Altium Designer Automation & Utilities",
        guide_link=("Launcher & OutJobs Guide", "../../launcher_outjob.md"),
        extra_note="**Windows only:** Inspects or cleans Altium ProgramData profile extension state.",
        examples=("# List Altium Designer profile state\nacr profiles list",),
        related=(
            ("acr installs", "installs.md"),
            ("acr launch", "launch.md"),
        ),
    ),
    "version": CommandMeta(
        category="Windows Altium Designer Automation & Utilities",
        examples=(
            "# Report installed versions of altium-cruncher, altium-monkey, and wn-geometer\nacr version",
        ),
        related=(
            ("CLI Quick Start & Configuration", "../index.md"),
            ("Installation & Packages", "../../install.md"),
        ),
    ),
}


def _escape_cell(text: str) -> str:
    cleaned = " ".join(text.replace("\r", " ").replace("\n", " ").split())
    return cleaned.replace("|", "\\|")


def _clean_usage(raw_usage: str) -> str:
    text = raw_usage.strip()
    if text.lower().startswith("usage:"):
        text = text[len("usage:") :].strip()
    text = re.sub(r"^altium-cruncher\b", "acr", text)
    return " ".join(text.split())


def _format_default(action: argparse.Action) -> str:
    if action.default is None or action.default is argparse.SUPPRESS:
        return "—"
    if isinstance(action, (argparse._StoreTrueAction, argparse._StoreFalseAction)):
        return f"`{action.default}`"
    if isinstance(action.default, (list, tuple)) and not action.default:
        return "—"
    if isinstance(action.default, bool):
        return f"`{action.default}`"
    return f"`{_escape_cell(repr(action.default))}`"


def _format_help(action: argparse.Action) -> str:
    raw = action.help or ""
    if raw == argparse.SUPPRESS:
        return ""
    # Replace %(default)s / %(prog)s cleanly if present
    raw = raw.replace("%(prog)s", "acr")
    if "%(default)s" in raw:
        raw = raw.replace("%(default)s", str(action.default))
    choices = action.choices
    extra = ""
    if choices is not None:
        choice_str = ", ".join(f"`{c}`" for c in choices)
        if "choices:" not in raw.lower():
            extra = f" *(choices: {choice_str})*"
    return _escape_cell(raw) + extra


def _format_flag_spec(action: argparse.Action) -> str:
    flags = ", ".join(f"`{opt}`" for opt in action.option_strings)
    if action.nargs == 0 or isinstance(
        action,
        (
            argparse._StoreTrueAction,
            argparse._StoreFalseAction,
            argparse._CountAction,
            argparse._VersionAction,
        ),
    ):
        return flags
    metavar = action.metavar
    if metavar is None:
        metavar = action.dest.upper()
    if isinstance(metavar, tuple):
        mv = " ".join(metavar)
    else:
        mv = str(metavar)
    return f"{flags} `<{mv}>`"


def _render_args_tables(parser: argparse.ArgumentParser) -> list[str]:
    lines: list[str] = []
    positionals = [
        a
        for a in parser._actions
        if not a.option_strings
        and not isinstance(a, (argparse._HelpAction, argparse._SubParsersAction))
        and a.help != argparse.SUPPRESS
    ]
    optionals = [
        a
        for a in parser._actions
        if a.option_strings
        and not isinstance(a, argparse._HelpAction)
        and a.help != argparse.SUPPRESS
    ]

    if positionals:
        lines.append("### Positional Arguments")
        lines.append("")
        lines.append("| Argument | Required | Description |")
        lines.append("| --- | --- | --- |")
        for a in positionals:
            mv = a.metavar if isinstance(a.metavar, str) else a.dest
            required = "No" if a.nargs in ("?", "*") else "Yes"
            desc = _format_help(a) or "—"
            lines.append(f"| `{_escape_cell(str(mv))}` | {required} | {desc} |")
        lines.append("")

    if optionals:
        lines.append("### Options")
        lines.append("")
        lines.append("| Flag | Default | Description |")
        lines.append("| --- | --- | --- |")
        for a in optionals:
            spec = _format_flag_spec(a)
            default_str = _format_default(a)
            desc = _format_help(a) or "—"
            lines.append(f"| {spec} | {default_str} | {desc} |")
        lines.append("")

    return lines


def _extract_subcommands(
    parser: argparse.ArgumentParser,
) -> list[tuple[str, list[str], str, argparse.ArgumentParser]]:
    sub_actions = [
        a for a in parser._actions if isinstance(a, argparse._SubParsersAction)
    ]
    if not sub_actions:
        return []
    sub_action = sub_actions[0]
    help_by_name = {ca.dest: (ca.help or "") for ca in sub_action._choices_actions}
    seen: dict[int, tuple[str, list[str], str, argparse.ArgumentParser]] = {}
    ordered: list[tuple[str, list[str], str, argparse.ArgumentParser]] = []
    for name, subp in sub_action.choices.items():
        raw_help = help_by_name.get(name, "")
        if raw_help == argparse.SUPPRESS:
            continue
        pid = id(subp)
        if pid not in seen:
            entry = (name, [], raw_help, subp)
            seen[pid] = entry
            ordered.append(entry)
        else:
            seen[pid][1].append(name)
    return ordered


def _render_command_page(
    name: str,
    aliases: list[str],
    short_help: str,
    parser: argparse.ArgumentParser,
) -> str:
    meta = COMMAND_META.get(name, CommandMeta(category="CLI Commands"))
    lines: list[str] = [
        f"# `acr {name}`",
        "",
        "<!-- generated by tools/generate_cli_docs.py from live altium-cruncher argparse -->",
        "",
    ]

    summary = (parser.description or short_help or "").strip()
    if summary:
        lines.append(
            summary[0].upper()
            + summary[1:]
            + ("." if not summary.endswith(".") else "")
        )
        lines.append("")

    if meta.extra_note:
        lines.append(f"> {meta.extra_note}")
        lines.append("")

    # Quick facts table
    lines.append("| Property | Value |")
    lines.append("| --- | --- |")
    lines.append(f"| **Command** | `acr {name}` *(or `altium-cruncher {name}`)* |")
    if aliases:
        alias_list = ", ".join(f"`{a}`" for a in aliases)
        lines.append(f"| **Aliases** | {alias_list} |")
    lines.append(f"| **Category** | {meta.category} |")
    lines.append(f"| **Runtime** | {_runtime_label(name)} |")
    if meta.config_file:
        lines.append(f"| **Config File** | {meta.config_file} |")
    if meta.guide_link:
        g_label, g_href = meta.guide_link
        lines.append(f"| **Workflow Guide** | [{g_label}]({g_href}) |")
    lines.append("")

    # Synopsis
    lines.append("## Usage")
    lines.append("")
    lines.append("```text")
    lines.append(_clean_usage(parser.format_usage()))
    lines.append("```")
    lines.append("")

    # Top-level args/options
    arg_lines = _render_args_tables(parser)
    native_extras = NATIVE_EXTRA_OPTIONS.get(name, ())
    if arg_lines or native_extras:
        lines.append("## Arguments And Options")
        lines.append("")
        lines.extend(arg_lines)
        if native_extras:
            lines.append("### Native `x3`-Only Options")
            lines.append("")
            lines.append("| Flag | Default | Description |")
            lines.append("| --- | --- | --- |")
            for opt in native_extras:
                lines.append(
                    f"| {_escape_cell(opt.flag)} | {_escape_cell(opt.default)} | {_escape_cell(opt.description)} |"
                )
            lines.append("")

    # Nested subcommands
    subcommands = _extract_subcommands(parser)
    if subcommands:
        lines.append("## Subcommands")
        lines.append("")
        lines.append("| Subcommand | Summary |")
        lines.append("| --- | --- |")
        for sub_name, sub_aliases, sub_help, _subp in subcommands:
            alias_suffix = (
                f" *(aliases: {', '.join(f'`{a}`' for a in sub_aliases)})*"
                if sub_aliases
                else ""
            )
            anchor = f"acr-{name}-{sub_name}".lower().replace("_", "-")
            lines.append(
                f"| [`acr {name} {sub_name}`](#{anchor}){alias_suffix} | {_escape_cell(sub_help or '—')} |"
            )
        lines.append("")

        for sub_name, sub_aliases, sub_help, subp in subcommands:
            lines.append(f"### `acr {name} {sub_name}`")
            lines.append("")
            sub_desc = (subp.description or sub_help or "").strip()
            if sub_desc:
                lines.append(
                    sub_desc[0].upper()
                    + sub_desc[1:]
                    + ("." if not sub_desc.endswith(".") else "")
                )
                lines.append("")
            if sub_aliases:
                lines.append(f"Aliases: {', '.join(f'`{a}`' for a in sub_aliases)}")
                lines.append("")
            lines.append("```text")
            lines.append(_clean_usage(subp.format_usage()))
            lines.append("```")
            lines.append("")
            sub_arg_lines = _render_args_tables(subp)
            # Demote ### -> #### inside subcommand sections
            for sline in sub_arg_lines:
                if sline.startswith("### "):
                    lines.append("#" + sline)
                else:
                    lines.append(sline)

    # Examples
    if meta.examples:
        lines.append("## Examples")
        lines.append("")
        lines.append("```powershell")
        lines.append("\n\n".join(meta.examples))
        lines.append("```")
        lines.append("")

    if meta.walkthrough:
        lines.extend((meta.walkthrough, ""))

    # Related
    lines.append("## Related")
    lines.append("")
    lines.append("- [Full Command Reference](../commands.md)")
    lines.append("- [CLI Quick Start & Configuration](../index.md)")
    for r_label, r_href in meta.related:
        lines.append(f"- [{r_label}]({r_href})")
    lines.append("")
    return "\n".join(lines)


def _render_native_command_page(spec: NativeCommandSpec) -> str:
    lines: list[str] = [
        f"# `x3 {spec.name}`",
        "",
        "<!-- generated by tools/generate_cli_docs.py from native x3 command spec -->",
        "",
    ]

    summary = spec.summary.strip()
    if summary:
        lines.append(
            summary[0].upper()
            + summary[1:]
            + ("." if not summary.endswith(".") else "")
        )
        lines.append("")

    if spec.extra_note:
        lines.append(f"> {spec.extra_note}")
        lines.append("")

    lines.append("| Property | Value |")
    lines.append("| --- | --- |")
    lines.append(f"| **Command** | `x3 {spec.name}` *(native binary only)* |")
    lines.append(f"| **Category** | {spec.category} |")
    lines.append(f"| **Runtime** | {_runtime_label(spec.name)} |")
    if spec.config_file:
        lines.append(f"| **Config File** | {spec.config_file} |")
    if spec.guide_link:
        g_label, g_href = spec.guide_link
        lines.append(f"| **Workflow Guide** | [{g_label}]({g_href}) |")
    lines.append("")

    lines.append("## Usage")
    lines.append("")
    lines.append("```text")
    lines.append(spec.usage)
    lines.append("```")
    lines.append("")

    if spec.positionals or spec.options:
        lines.append("## Arguments And Options")
        lines.append("")
        if spec.positionals:
            lines.append("### Positional Arguments")
            lines.append("")
            lines.append("| Argument | Required | Description |")
            lines.append("| --- | --- | --- |")
            for pos in spec.positionals:
                lines.append(
                    f"| `{_escape_cell(pos.name)}` | {_escape_cell(pos.required)} | {_escape_cell(pos.description)} |"
                )
            lines.append("")
        if spec.options:
            lines.append("### Options")
            lines.append("")
            lines.append("| Flag | Default | Description |")
            lines.append("| --- | --- | --- |")
            for opt in spec.options:
                lines.append(
                    f"| {_escape_cell(opt.flag)} | {_escape_cell(opt.default)} | {_escape_cell(opt.description)} |"
                )
            lines.append("")

    if spec.examples:
        lines.append("## Examples")
        lines.append("")
        lines.append("```powershell")
        lines.append("\n\n".join(spec.examples))
        lines.append("```")
        lines.append("")

    if spec.walkthrough:
        lines.extend((spec.walkthrough, ""))

    lines.append("## Related")
    lines.append("")
    lines.append("- [Full Command Reference](../commands.md)")
    lines.append("- [CLI Quick Start & Configuration](../index.md)")
    for r_label, r_href in spec.related:
        lines.append(f"- [{r_label}]({r_href})")
    lines.append("")
    return "\n".join(lines)


def _render_commands_index(
    cmd_map: dict[str, tuple[list[str], str, argparse.ArgumentParser]],
) -> str:
    lines: list[str] = [
        "# CLI: Full Command Reference",
        "",
        "<!-- generated by tools/generate_cli_docs.py from live altium-cruncher argparse -->",
        "",
        "Complete catalog of public commands exposed by",
        "`altium-cruncher` (`acr` / `altium-cruncher` / `ad`) and the standalone native",
        "binary (`x3`), organized by domain.",
        "Click any command to open its dedicated reference page with exact live-synced",
        "synopsis, positional arguments, flags, native `x3`-only options, subcommands,",
        "and examples. Run `acr <command> --help` or `x3 <command> --help` at any time",
        "(passing an unrecognized command prints a full command help summary).",
        "",
    ]

    covered: set[str] = set()
    for heading, intro, names in CATEGORIES:
        lines.append(f"## {heading}")
        lines.append("")
        lines.append(intro)
        lines.append("")
        lines.append("| Command | Runtime | Guide / Config | Summary |")
        lines.append("| --- | --- | --- | --- |")
        for name in names:
            if name in cmd_map:
                covered.add(name)
                aliases, short_help, _parser = cmd_map[name]
                meta = COMMAND_META.get(name, CommandMeta(category=heading))
                guide_link = meta.guide_link
                config_file = meta.config_file
            elif name in NATIVE_ONLY_COMMANDS:
                covered.add(name)
                spec = NATIVE_ONLY_COMMANDS[name]
                aliases = []
                short_help = spec.summary
                guide_link = spec.guide_link
                config_file = spec.config_file
            else:
                continue

            cmd_cell = f"[`{name}`](commands/{name}.md)"
            if aliases:
                cmd_cell += " (" + ", ".join(f"`{a}`" for a in aliases) + ")"
            if name == "launch":
                cmd_cell += " *(standalone `ad`)*"

            guide_parts: list[str] = []
            if guide_link:
                g_label, g_href = guide_link
                if g_href.startswith("../"):
                    adj_href = g_href[3:]
                else:
                    adj_href = g_href
                guide_parts.append(f"[{g_label}]({adj_href})")
            if config_file:
                first_cfg = config_file.split("(")[0].strip()
                guide_parts.append(first_cfg)
            guide_cell = " · ".join(guide_parts) if guide_parts else "—"

            summary = _escape_cell(short_help)
            if summary:
                summary = summary[0].upper() + summary[1:]
            lines.append(
                f"| {cmd_cell} | {_runtime_label(name)} | {guide_cell} | {summary} |"
            )
        lines.append("")

    all_names = set(cmd_map) | set(NATIVE_ONLY_COMMANDS)
    extras = sorted(all_names - covered)
    if extras:
        lines.append("## Additional Commands")
        lines.append("")
        lines.append("| Command | Runtime | Guide / Config | Summary |")
        lines.append("| --- | --- | --- | --- |")
        for name in extras:
            if name in cmd_map:
                _aliases, short_help, _parser = cmd_map[name]
            else:
                short_help = NATIVE_ONLY_COMMANDS[name].summary
            cmd_cell = f"[`{name}`](commands/{name}.md)"
            lines.append(
                f"| {cmd_cell} | {_runtime_label(name)} | — | {_escape_cell(short_help)} |"
            )
        lines.append("")

    return "\n".join(lines)


_ANSI_ESCAPE_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
_ROOT_CMD_LINE_RE = re.compile(r"^  ([a-z][a-z0-9_-]*)(?:,|\s|$)")
_LONG_FLAG_RE = re.compile(r"(?<![A-Za-z0-9_-])(--[a-z][a-z0-9-]*)")


def _strip_ansi(text: str) -> str:
    return _ANSI_ESCAPE_RE.sub("", text)


def _parse_x3_root_commands(help_text: str) -> set[str]:
    commands: set[str] = set()
    in_commands = False
    for raw_line in _strip_ansi(help_text).splitlines():
        stripped = raw_line.strip()
        if stripped == "Commands:":
            in_commands = True
            continue
        if in_commands and stripped == "Options:":
            break
        if not in_commands:
            continue
        match = _ROOT_CMD_LINE_RE.match(raw_line)
        if match is not None:
            commands.add(match.group(1))
    return commands


def _extract_x3_help_flags(help_text: str) -> set[str]:
    flags: set[str] = set()
    for raw_line in _strip_ansi(help_text).splitlines():
        stripped = raw_line.strip()
        if stripped.startswith("Usage:") or raw_line.startswith(("  -", "    -")):
            flags.update(_LONG_FLAG_RE.findall(raw_line))
    flags.discard("--help")
    return flags


def _page_documents_flag(page_text: str, flag: str) -> bool:
    pattern = re.compile(rf"(?<![A-Za-z0-9_-]){re.escape(flag)}(?![A-Za-z0-9_-])")
    return pattern.search(page_text) is not None


def _verify_against_x3(
    x3_exe: str,
    expected_files: dict[Path, str],
    commands_dir: Path,
) -> int:
    resolved = shutil.which(x3_exe) if not Path(x3_exe).is_file() else x3_exe
    if not resolved:
        print(f"x3 binary not found: {x3_exe}", file=sys.stderr)
        return 1

    root_proc = subprocess.run(
        [resolved, "--help"],
        capture_output=True,
        text=True,
        check=False,
    )
    if root_proc.returncode != 0:
        print(f"failed to run '{resolved} --help': {root_proc.stderr}", file=sys.stderr)
        return 1

    live_commands = _parse_x3_root_commands(root_proc.stdout)
    published_native = NATIVE_COMMANDS | set(NATIVE_ONLY_COMMANDS)
    allowed_commands = published_native | INTERNAL_OR_UNRELEASED_NATIVE_COMMANDS
    findings: list[str] = []
    missing_from_docs = sorted(live_commands - allowed_commands)
    missing_from_binary = sorted(published_native - live_commands)
    if missing_from_docs:
        findings.append(f"undocumented x3 commands: {', '.join(missing_from_docs)}")
    if missing_from_binary:
        findings.append(
            f"x3 commands declared in docs but absent in binary: {', '.join(missing_from_binary)}"
        )

    documented_native = sorted(published_native & live_commands)
    for cmd_name in documented_native:
        cmd_proc = subprocess.run(
            [resolved, cmd_name, "--help"],
            capture_output=True,
            text=True,
            check=False,
        )
        if cmd_proc.returncode != 0:
            findings.append(
                f"x3 {cmd_name} --help exited with status {cmd_proc.returncode}"
            )
            continue
        help_text = cmd_proc.stdout or cmd_proc.stderr
        page_text = expected_files.get(commands_dir / f"{cmd_name}.md", "")
        live_flags = _extract_x3_help_flags(help_text)
        for flag in sorted(live_flags):
            if not _page_documents_flag(page_text, flag):
                findings.append(
                    f"x3 {cmd_name} flag {flag} missing from docs/cli/commands/{cmd_name}.md"
                )

    if findings:
        print("x3 CLI parity check failed:", file=sys.stderr)
        for item in findings:
            print(f"  {item}", file=sys.stderr)
        return 1

    print(
        f"OK: verified {len(documented_native)} live x3 commands and flags against {resolved}."
    )
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description="Generate per-command CLI docs under docs/cli/commands/."
    )
    ap.add_argument(
        "--check",
        action="store_true",
        help="Fail if generated files differ from disk.",
    )
    ap.add_argument(
        "--verify-x3",
        nargs="?",
        const="x3",
        default=None,
        metavar="PATH",
        help="Verify documented native commands and flags against a live x3 binary.",
    )
    args = ap.parse_args(argv)

    from altium_cruncher._cli import build_parser

    parser = build_parser()
    sub_action = next(
        a for a in parser._actions if isinstance(a, argparse._SubParsersAction)
    )
    help_by_name = {ca.dest: (ca.help or "") for ca in sub_action._choices_actions}
    seen_ids: dict[int, str] = {}
    cmd_map: dict[str, tuple[list[str], str, argparse.ArgumentParser]] = {}
    for name, subp in sub_action.choices.items():
        pid = id(subp)
        if pid not in seen_ids:
            seen_ids[pid] = name
            cmd_map[name] = ([], help_by_name.get(name, ""), subp)
        else:
            cmd_map[seen_ids[pid]][0].append(name)

    docs_repo_root = Path(__file__).resolve().parents[1]
    cli_docs_dir = docs_repo_root / "docs" / "cli"
    commands_dir = cli_docs_dir / "commands"

    expected_files: dict[Path, str] = {
        cli_docs_dir / "commands.md": _render_commands_index(cmd_map)
    }
    for name in sorted(cmd_map):
        aliases, short_help, subp = cmd_map[name]
        expected_files[commands_dir / f"{name}.md"] = _render_command_page(
            name, aliases, short_help, subp
        )
    for name, spec in sorted(NATIVE_ONLY_COMMANDS.items()):
        expected_files[commands_dir / f"{name}.md"] = _render_native_command_page(spec)

    if args.verify_x3 is not None:
        status = _verify_against_x3(args.verify_x3, expected_files, commands_dir)
        if status != 0:
            return status

    total_commands = len(cmd_map) + len(NATIVE_ONLY_COMMANDS)
    if args.check:
        diffs: list[str] = []
        for path, expected in sorted(expected_files.items()):
            if not path.is_file():
                diffs.append(f"MISSING: {path.relative_to(docs_repo_root)}")
                continue
            actual = path.read_text(encoding="utf-8")
            if actual != expected:
                diffs.append(f"DRIFT:   {path.relative_to(docs_repo_root)}")
        if commands_dir.is_dir():
            for existing in sorted(commands_dir.glob("*.md")):
                if existing not in expected_files:
                    diffs.append(f"STALE:   {existing.relative_to(docs_repo_root)}")
        if diffs:
            print("CLI reference docs out of sync:", file=sys.stderr)
            for item in diffs:
                print(f"  {item}", file=sys.stderr)
            return 1
        print(
            f"OK: {total_commands} per-command CLI docs and commands.md match live parser."
        )
        return 0

    commands_dir.mkdir(parents=True, exist_ok=True)
    # Remove any stale files
    for existing in sorted(commands_dir.glob("*.md")):
        if existing not in expected_files:
            existing.unlink()
    for path, content in sorted(expected_files.items()):
        path.write_text(content, encoding="utf-8", newline="\n")
    print(
        f"Generated {total_commands} per-command pages in {commands_dir} and updated {cli_docs_dir / 'commands.md'}."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
