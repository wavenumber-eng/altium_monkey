"""pcb-svg command for explicit PCB SVG views."""

from __future__ import annotations

import argparse
import logging
from pathlib import Path

from altium_cruncher._cruncher_console import CruncherUI
from altium_cruncher.altium_cruncher_common import (
    _resolve_output_dir,
    find_pcbdocs_in_cwd,
    find_prjpcbs_in_cwd,
)
from altium_cruncher.altium_cruncher_pcb_svg_config import (
    PCB_DEFAULT_SVG_SCALE,
    PCB_SVG_CONFIG_FILENAME,
    PCB_SVG_CONFIG_SCHEMA,
    PcbSvgConfig,
    PcbSvgGlobalConfig,
    PcbSvgViewConfig,
    _apply_cli_overrides,
    _apply_pcb_layer_selection,
    _apply_pcb_view_selection,
    pcb_svg_config_text,
    resolve_pcb_svg_config,
)
from altium_cruncher.altium_cruncher_pcb_svg_inventory import (
    PcbSvgComponentInventory,
    load_pcb_svg_component_inventory,
)
from altium_cruncher.config_json import load_json_config
from altium_cruncher.virtual_layers_config import load_sibling_fab_virtual_layers
from .pcb_svg_model_cache import add_model_cache_arguments
from .pcb_svg_outputs import render_pcb_svg_to_output
from .pcb_svg_workers import add_svg_worker_arguments

log = logging.getLogger(__name__)


def _comment_safe(value: object) -> str:
    return " ".join(str(value).replace("\r", " ").replace("\n", " ").split())


def _load_config_template_inventory(
    input_file: Path | None,
    *,
    pcbdoc_selector: Path | str | None,
) -> tuple[tuple[PcbSvgComponentInventory, ...], str | None]:
    if input_file is None:
        return (), None
    try:
        return load_pcb_svg_component_inventory(
            input_file,
            pcbdoc_selector=pcbdoc_selector,
        ), None
    except Exception as exc:
        log.debug(
            "Unable to build pcb-svg config inventory for %s: %s", input_file, exc
        )
        return (), f"{type(exc).__name__}: {exc}"


def _component_inventory_lines(
    inventories: tuple[PcbSvgComponentInventory, ...],
) -> list[str]:
    if not inventories:
        return []
    lines = ["// Component inventory (designator: side, footprint, auto pin-1):\n"]
    for inventory in inventories:
        if len(inventories) > 1:
            lines.append(f"// Board {inventory.board_key}:\n")
        for component in inventory.components:
            pin1 = component.pin1_pad or "none"
            lines.append(
                f"//   {component.designator}: {component.side}, "
                f"footprint={_comment_safe(component.footprint)}, pin1={pin1}\n"
            )
    return lines


def _diode_inventory_lines(
    inventories: tuple[PcbSvgComponentInventory, ...],
) -> list[str]:
    diode_candidates = [
        component
        for inventory in inventories
        for component in inventory.diode_candidates
    ]
    if not diode_candidates:
        return []
    lines = ["// Auto-detected diode candidates:\n"]
    for component in diode_candidates:
        pads = ",".join(component.pad_designators) or "none"
        cathode = component.cathode_pad or "numeric-default"
        diode_kind = "two-pin" if component.is_two_pin_diode else "multi-pin"
        lines.append(
            f"//   {component.designator}: {diode_kind}, side={component.side}, "
            f"pads={pads}, cathode={cathode}, reason={component.diode_reason}\n"
        )
    return lines


def _inventory_hint_lines(
    inventories: tuple[PcbSvgComponentInventory, ...],
    *,
    inventory_error: str | None,
) -> list[str]:
    lines: list[str] = []
    if inventory_error:
        lines.append(
            f"// Component inventory unavailable: {_comment_safe(inventory_error)}\n"
        )
    if not inventories:
        return lines
    lines.extend(_component_inventory_lines(inventories))
    lines.extend(_diode_inventory_lines(inventories))
    return lines


def _default_pcb_svg_config_text(
    inventories: tuple[PcbSvgComponentInventory, ...] = (),
    *,
    inventory_error: str | None = None,
) -> str:
    """Return the JSONC text used for auto-created PCB SVG configs."""
    payload = pcb_svg_config_text(PcbSvgConfig.default()).rstrip()
    inventory_hints = "".join(
        _inventory_hint_lines(inventories, inventory_error=inventory_error)
    )
    return (
        "// altium-cruncher pcb-svg configuration\n"
        "// This file is JSONC: // comments, /* block comments */, and trailing commas are accepted.\n"
        "\n"
        f"// Schema: {PCB_SVG_CONFIG_SCHEMA}\n"
        "\n"
        "// Common physical layer tokens: TOP, BOTTOM, TOPOVERLAY, BOTTOMOVERLAY, TOPPASTE,\n"
        "//   BOTTOMPASTE, TOPSOLDER, BOTTOMSOLDER, and MECHANICAL1..MECHANICAL53.\n"
        "\n"
        "// Synthetic layer tokens (including all 17 virtual fab layers): BOARD_SUBSTRATE,\n"
        "//   BOARD_OUTLINE, BOARD_CUTOUTS, CUTOUTS, DRILLS, SLOTS, SURFACE_COPPER_TOP,\n"
        "//   SURFACE_COPPER_BOTTOM, ASSEMBLY_HLR_TOP, ASSEMBLY_HLR_BOTTOM,\n"
        "//   ASSEMBLY_OUTLINES_TOP, ASSEMBLY_OUTLINES_BOTTOM,\n"
        "//   ASSEMBLY_DESIGNATORS_TOP, ASSEMBLY_DESIGNATORS_BOTTOM, PIN1_TOP, PIN1_BOTTOM,\n"
        "//   POLARITY_TOP, POLARITY_BOTTOM, DIODES_TOP, DIODES_BOTTOM,\n"
        "//   CAPACITORS_TOP, CAPACITORS_BOTTOM, INDUCTORS_TOP, INDUCTORS_BOTTOM,\n"
        "//   RESISTORS_TOP, RESISTORS_BOTTOM, PAD_LABELS_TOP, PAD_LABELS_BOTTOM,\n"
        "//   SOLDERMASK_FILM_TOP, SOLDERMASK_FILM_BOTTOM, BEND_LINES,\n"
        "//   ILLUSTRATION_TOP, ILLUSTRATION_BOTTOM.\n"
        "// virtual_layers: optional top-level section sharing the unified virtual-layer schema\n"
        "//   with `fab.jsonc` and `vdoc.jsonc`. When a sibling `fab.jsonc` exists beside the board,\n"
        "//   its `virtual_layers` block is automatically inherited (read-only) before local overrides.\n"
        '//   Each component-scoped family supports `visibility_mode` ("all", "polarized_only", "explicit"),\n'
        "//   and honours Altium component boolean parameters: PIN1_MARKER, DIODE_SYMBOL,\n"
        "//   CAPACITOR_SYMBOL, INDUCTOR_SYMBOL, RESISTOR_SYMBOL, ASSEMBLY_OUTLINE,\n"
        "//   ASSEMBLY_DESIGNATOR, and PAD_LABELS.\n"
        "// board_substrate: color=auto resolves authored/saved colors and rigid/flex palettes.\n"
        "// soldermask_film: color=auto resolves region-local mask/coverlay appearance;\n"
        "//   opacity=1 is opaque. Override either under global.styles or views[].styles.\n"
        "// drills/slots: outline=true draws unfilled boundaries; outline_width_mm sets\n"
        "//   their width. respect_tenting=true hides mask-covered plated hole marks.\n"
        "\n"
        "// Each view draws its layers in the listed order, synthetic layers\n"
        "//   (DRILLS/SLOTS, HLR, PIN1, designators, illustrations) included.\n"
        "\n"
        "// With .PrjPcb input, add global.pcbdoc to select one specific board.\n"
        "\n"
        "// Default composed views: top_assy_view, bottom_assy_view,\n"
        "//   top_diode_view, and bottom_diode_view.\n"
        "\n"
        "/*\n"
        "HLR modes:\n"
        "  bounding_box - pad-bounds rectangle; no Geometer/STEP projection.\n"
        "  outline      - Geometer silhouette/outline, with pad-bounds fallback when no STEP model is available.\n"
        "  detail       - Geometer detailed visible projection, with pad-bounds fallback when no STEP model is available.\n"
        "  none         - suppress HLR projection.\n"
        "  simple       - alias for outline in legacy `assembly.default_projection`\n"
        "                 (and canonical default in `virtual_layers.assembly_outlines.detail`).\n"
        "\n"
        "Assembly HLR style override example, globally, inside any view.styles,\n"
        "or inside components.<designator>.assembly_hlr for a single part:\n"
        '  "assembly_hlr": {\n'
        '    "enabled": true,\n'
        '    "color": "#009EFF",\n'
        '    "line_width_mm": 0.08,\n'
        '    "projection_algorithm": "fast",\n'
        '    "outline_algorithm": "fast-mesh-shadow",\n'
        '    "round_digits": 3,\n'
        '    "line_mode": "arcs",\n'
        '    "arc_tolerance_mm": 0.005,\n'
        '    "mesh_linear_deflection": 0.01,\n'
        '    "mesh_angular_deflection": 0.5,\n'
        '    "mesh_relative": false\n'
        "  }\n"
        "\n"
        "Geometer pass-through settings currently accepted by assembly_hlr include:\n"
        "  STEP projections use Fast HLR and default to fast-mesh-shadow outlines.\n"
        "  Set outline_algorithm to mesh-shadow to select triangle union outlines.\n"
        "  Set line_mode (lines, arcs, curves) and arc_tolerance_mm (0.000001..1.0) on illustration or assembly_hlr.\n"
        "  Set Fast candidate controls in assembly_hlr.fast.\n"
        "  Tessellation uses mesh_linear_deflection, mesh_angular_deflection, and mesh_relative.\n"
        "\n"
        "Component override examples:\n"
        "\n"
        '  "components": {\n'
        '    "J1": {"projection": "none"},\n'
        '    "U5": {"pin1_pad": "B1", "assembly_hlr": {"color": "#2563EB"}},\n'
        '    "TP1": {"pin1_enabled": false},\n'
        '    "R12": {"pin1_enabled": true},\n'
        '    "D15": {\n'
        '      "projection": "bounding_box",\n'
        '      "cathode_pad": "C",\n'
        '      "assembly_hlr": {"line_width_mm": 0.2, "mesh_linear_deflection": 0.02}\n'
        "    }\n"
        "  }\n"
        "\n"
        "Projection modes: detail, outline, bounding_box, none; simple is accepted as a legacy alias.\n"
        "Use DRILLS/SLOTS plus drills.non_plated_color and slots.non_plated_color\n"
        "to show non-plated holes separately from plated holes.\n"
        "\n"
        "Pin-1 exclusions:\n"
        "  pin1.exclude_designator_prefixes uses the alphabetic refdes prefix.\n"
        '  ["R", "C", "L"] excludes R1/R2, C1/C2, and L1/L2.\n'
        '  A component override such as "R12": {"pin1_enabled": true}\n'
        "  turns pin-1 marking back on for that specific component.\n"
        "*/\n"
        "\n"
        f"{inventory_hints}"
        "\n"
        "// Set layer_outputs.enabled=true to also write one file per physical layer.\n"
        f"{payload}\n"
    )


def _write_default_pcb_svg_config(
    config_path: Path,
    *,
    input_file: Path | None = None,
    pcbdoc_selector: Path | str | None = None,
) -> None:
    """Write an editable PCB SVG config template."""
    config_path.parent.mkdir(parents=True, exist_ok=True)
    inventories, inventory_error = _load_config_template_inventory(
        input_file,
        pcbdoc_selector=pcbdoc_selector,
    )
    config_path.write_text(
        _default_pcb_svg_config_text(
            inventories,
            inventory_error=inventory_error,
        ),
        encoding="utf-8",
    )


def _load_pcb_svg_config(config_path: Path) -> PcbSvgConfig:
    try:
        raw_data = load_json_config(config_path)
    except Exception as exc:
        raise ValueError(
            f"Failed to parse pcb-svg config '{config_path}': {exc}"
        ) from exc
    return resolve_pcb_svg_config(raw_data)


def _validate_view_cutout_settings(
    cutout_style: dict[str, object], view_name: str
) -> None:
    if cutout_style.get("scope", "all") not in ("all", "interior"):
        raise ValueError("board_cutouts.scope must be 'all' or 'interior'")
    outline_style = str(cutout_style.get("outline_style", "solid")).lower()
    if outline_style not in {"solid", "dashed"}:
        raise ValueError(
            f"Invalid board_cutouts.outline_style '{outline_style}' for view '{view_name}'"
        )
    for field_name in (
        "hatch_spacing_mm",
        "hatch_line_width_mm",
        "outline_dash_mm",
        "outline_width_mm",
        "label_max_font_size_mm",
        "label_fill_ratio",
    ):
        value = cutout_style.get(field_name, 0.01)
        if not isinstance(value, (int, float, str)) or float(value) <= 0:
            raise ValueError(
                f"Invalid board_cutouts.{field_name} for view '{view_name}'"
            )
    for field_name in (
        "outline_opacity",
        "hatch_opacity",
        "label_opacity",
        "label_fill_ratio",
    ):
        value = cutout_style.get(field_name, 1.0)
        if not isinstance(value, (int, float)) or not 0 <= value <= 1:
            raise ValueError(
                f"Invalid board_cutouts.{field_name} for view '{view_name}'"
            )


def _resolve_view_render_settings(
    global_options: PcbSvgGlobalConfig,
    view: PcbSvgViewConfig,
    *,
    default_svg_scale: float | None = None,
) -> dict[str, object]:
    """Return the effective render settings for one view."""
    config = PcbSvgConfig(global_options=global_options, views=[view])
    styles = config.resolved_styles_for_view(view)
    _validate_view_cutout_settings(styles.get("board_cutouts", {}), view.name)
    svg_scale = (
        global_options.svg_scale if default_svg_scale is None else default_svg_scale
    )
    return {
        "layers": list(view.layers),
        "mirror": view.mirror,
        "assembly_hlr_mode": view.assembly_hlr_mode,
        "styles": styles,
        "svg_scale": float(svg_scale),
    }


def _attach_sibling_fab_virtual_layers(
    config: PcbSvgConfig,
    input_file: Path,
) -> PcbSvgConfig:
    raw_vl, fab_path = load_sibling_fab_virtual_layers(input_file)
    if raw_vl is not None and fab_path is not None:
        config.inherited_virtual_layers = raw_vl
        config.inherited_virtual_layers_source = fab_path
    return config


def _resolve_pcb_svg_configs(
    args: object,
    input_files: list[Path],
) -> tuple[dict[Path, PcbSvgConfig], list[Path]]:
    """Resolve one runtime PCB SVG config per input file."""
    resolved_input_files = [path.resolve() for path in input_files]
    created_paths: list[Path] = []
    config_by_input: dict[Path, PcbSvgConfig] = {}
    config_cache: dict[tuple[Path, Path], PcbSvgConfig] = {}

    raw_config = getattr(args, "config", None)
    pcbdoc_selector = getattr(args, "pcbdoc", None)
    if raw_config:
        explicit_config_path = Path(raw_config).resolve()
        if not explicit_config_path.exists():
            first_input = resolved_input_files[0] if resolved_input_files else None
            _write_default_pcb_svg_config(
                explicit_config_path,
                input_file=first_input,
                pcbdoc_selector=pcbdoc_selector,
            )
            created_paths.append(explicit_config_path)
        for input_file in resolved_input_files:
            cache_key = (explicit_config_path, input_file.parent)
            loaded = config_cache.get(cache_key)
            if loaded is None:
                loaded = _load_pcb_svg_config(explicit_config_path)
                _attach_sibling_fab_virtual_layers(loaded, input_file)
                _apply_cli_overrides(loaded, args)
                config_cache[cache_key] = loaded
            config_by_input[input_file] = loaded
        return config_by_input, created_paths

    for input_file in resolved_input_files:
        auto_config_path = input_file.parent / PCB_SVG_CONFIG_FILENAME
        if not auto_config_path.exists():
            _write_default_pcb_svg_config(
                auto_config_path,
                input_file=input_file,
                pcbdoc_selector=pcbdoc_selector,
            )
            created_paths.append(auto_config_path)

    for input_file in resolved_input_files:
        auto_config_path = input_file.parent / PCB_SVG_CONFIG_FILENAME
        cache_key = (auto_config_path, input_file.parent)
        loaded = config_cache.get(cache_key)
        if loaded is None:
            loaded = _load_pcb_svg_config(auto_config_path)
            _attach_sibling_fab_virtual_layers(loaded, input_file)
            _apply_cli_overrides(loaded, args)
            config_cache[cache_key] = loaded
        config_by_input[input_file] = loaded

    return config_by_input, sorted(set(created_paths))


def resolve_pcb_svg_configs(
    args: object,
    input_files: list[Path],
) -> tuple[dict[Path, PcbSvgConfig], list[Path]]:
    """Public wrapper for resolving PCB SVG configs."""
    return _resolve_pcb_svg_configs(args, input_files)


def render_pcb_views_from_inputs(
    args: object,
    input_files: list[Path],
    output_dir: Path,
    config_by_input: dict[Path, PcbSvgConfig],
    *,
    ui: CruncherUI | None = None,
) -> int:
    """Render PCB SVG outputs from resolved inputs/config."""
    return render_pcb_svg_to_output(
        args, input_files, output_dir, config_by_input, ui=ui
    )


def _resolve_pcb_svg_inputs(
    raw_file: object, ui: CruncherUI
) -> tuple[list[Path] | None, str | None]:
    if raw_file:
        input_file = Path(str(raw_file)).resolve()
        if not input_file.exists():
            ui.step_err("File not found:", str(input_file))
            return None, None
        suffix = input_file.suffix.lower()
        if suffix not in {".pcbdoc", ".prjpcb"}:
            ui.step_err(f"Unsupported file type: {suffix}")
            ui.step_info("Supported PCB SVG types:", ".PcbDoc, .PrjPcb")
            return None, None
        return [input_file], None

    prjpcbs = find_prjpcbs_in_cwd()
    if prjpcbs:
        label = prjpcbs[0].name if len(prjpcbs) == 1 else f"{len(prjpcbs)} project file(s)"
        return prjpcbs, label
    pcbdocs = find_pcbdocs_in_cwd()
    if not pcbdocs:
        ui.step_err("No file specified and no .PrjPcb/.PcbDoc found in current directory")
        ui.step_info("Usage:", "altium-cruncher pcb-svg [project.PrjPcb | board.PcbDoc]")
        return None, None
    label = pcbdocs[0].name if len(pcbdocs) == 1 else f"{len(pcbdocs)} standalone PcbDoc file(s)"
    return pcbdocs, label


def _render_pcb_svg_header(
    ui: CruncherUI,
    args: object,
    input_files: list[Path],
    output_dir: Path,
    auto_detected: str | None,
) -> None:
    raw_config = getattr(args, "config", None)
    single = len(input_files) == 1
    if raw_config:
        config_display = str(Path(raw_config).resolve())
    elif single:
        config_display = str(input_files[0].parent / PCB_SVG_CONFIG_FILENAME)
    else:
        config_display = f"{PCB_SVG_CONFIG_FILENAME} beside each input"

    subject = input_files[0].name if single else f"{len(input_files)} input(s)"
    header_rows: list[tuple[str, str]] = []
    if not auto_detected:
        header_rows.append(
            ("Input" if single else "Inputs", str(input_files[0]) if single else f"{len(input_files)} file(s)")
        )
    header_rows.extend([("Output", str(output_dir)), ("Config", config_display)])
    ui.header("PCB SVG", subject, rows=header_rows, auto_detected=auto_detected)


def cmd_pcb_svg(args: object) -> int:
    """Handle pcb-svg subcommand."""
    ui = CruncherUI(no_color=bool(getattr(args, "no_color", False)))
    input_files, auto_detected = _resolve_pcb_svg_inputs(getattr(args, "file", None), ui)
    if input_files is None:
        return 1

    output_dir = _resolve_output_dir(getattr(args, "output", None), "pcb-svg")
    _render_pcb_svg_header(ui, args, input_files, output_dir, auto_detected)

    try:
        config_by_input, created_configs = resolve_pcb_svg_configs(args, input_files)
    except ValueError as exc:
        ui.step_err("Configuration error:", str(exc))
        return 1

    for config_path in created_configs:
        ui.step_info("Created config template:", str(config_path))

    seen_fab: set[Path] = set()
    for resolved_cfg in config_by_input.values():
        fab_src = resolved_cfg.inherited_virtual_layers_source
        if fab_src is not None and fab_src not in seen_fab:
            seen_fab.add(fab_src)
            ui.step_info("Virtual opts", str(fab_src))

    return render_pcb_views_from_inputs(
        args, input_files, output_dir, config_by_input, ui=ui
    )


def add_pcb_svg_option_arguments(
    parser: argparse.ArgumentParser,
    *,
    include_legacy_pcb_flag: bool = False,
) -> None:
    """Add shared PCB SVG flags to pcb-svg and the combined svg command."""
    if include_legacy_pcb_flag:
        parser.add_argument(
            "--pcb",
            action="store_true",
            help="legacy compatibility flag for svg shortcut (no-op for pcb-svg)",
        )
    parser.add_argument(
        "--config",
        type=Path,
        help=(
            f"path to {PCB_SVG_CONFIG_SCHEMA} JSON/JSONC config. If omitted, pcb-svg "
            f"uses {PCB_SVG_CONFIG_FILENAME} next to each input file, creating "
            "a template when missing."
        ),
    )
    parser.add_argument(
        "--doc",
        "--pcbdoc",
        dest="pcbdoc",
        type=str,
        help="with .PrjPcb input, select a specific PcbDoc by filename, stem, or relative path",
    )
    parser.add_argument(
        "--views",
        "--pcb-views",
        dest="pcb_views",
        type=str,
        help="comma-separated view names plus layers, all, or none",
    )
    parser.add_argument(
        "--layers",
        "--pcb-layers",
        dest="pcb_layers",
        type=str,
        help="comma-separated physical PCB layers for layer outputs",
    )
    parser.add_argument(
        "--scale",
        dest="pcb_svg_scale",
        type=float,
        default=None,
        help=f"display scale multiplier for SVG width/height attrs (default: {PCB_DEFAULT_SVG_SCALE})",
    )
    parser.add_argument(
        "--clean-output",
        "--pcb-clean-output",
        dest="pcb_clean_output",
        action="store_true",
        help="reserved for output cleanup; current renderer overwrites configured outputs",
    )
    parser.add_argument(
        "--export",
        "--pcb-export",
        dest="pcb_export",
        choices=["board", "layers", "bundle", "outline"],
        default="board",
        help="legacy compatibility option; output selection is config-driven",
    )
    parser.add_argument(
        "--parameter-source",
        choices=("pcb_then_schematic", "pcb_only"),
        default=None,
        help=(
            "component parameter source policy for virtual layers and visibility "
            "overlays: pcb_then_schematic (default; read .PcbDoc first and fall back "
            "to compiled .SchDoc parameters from the owning .PrjPcb) or pcb_only "
            "(read .PcbDoc parameters only)"
        ),
    )


def register_parser(subparsers: argparse._SubParsersAction) -> argparse.ArgumentParser:
    pcb_svg_parser = subparsers.add_parser(
        "pcb-svg",
        help="generate PCB SVG views from Altium PcbDoc/PrjPcb",
        description=(
            "Generate config-driven PCB SVG layer outputs and explicit composed "
            f"views using {PCB_SVG_CONFIG_SCHEMA}."
        ),
        epilog=(
            "Examples:\n"
            "  altium-cruncher pcb-svg board.PcbDoc\n"
            f"  altium-cruncher pcb-svg project.PrjPcb --config {PCB_SVG_CONFIG_FILENAME}\n"
            "  altium-cruncher pcb-svg board.PcbDoc --views top,bottom,layers\n"
            "  altium-cruncher pcb-svg -o output_dir/"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    pcb_svg_parser.add_argument(
        "file",
        nargs="?",
        help="PcbDoc or PrjPcb file (optional if auto-detected in CWD)",
    )
    pcb_svg_parser.add_argument(
        "-o",
        "--output",
        type=Path,
        help="output directory (default: ./output/pcb-svg)",
    )
    add_pcb_svg_option_arguments(pcb_svg_parser)
    pcb_svg_parser.add_argument(
        "--timings",
        type=Path,
        help="write SVG job/layer/view wall timings and cache outcomes as JSON",
    )
    pcb_svg_parser.add_argument(
        "--warnings",
        dest="warning_mode",
        choices=("summary", "all", "none"),
        default="summary",
        help="nonfatal warning presentation at completion (default: summary)",
    )
    pcb_svg_parser.add_argument(
        "--warning-report",
        type=Path,
        help="write complete deterministic toon.warning_report.a0 JSON",
    )
    add_model_cache_arguments(pcb_svg_parser)
    add_svg_worker_arguments(pcb_svg_parser)
    pcb_svg_parser.add_argument(
        "--repour",
        action="store_true",
        help="recompute signal-layer polygon pours from semantic rules",
    )
    pcb_svg_parser.add_argument(
        "--no-color",
        action="store_true",
        help="disable ANSI colors and spinners in console output",
    )
    pcb_svg_parser.set_defaults(handler=cmd_pcb_svg)
    return pcb_svg_parser


__all__ = [
    "PCB_SVG_CONFIG_FILENAME",
    "PCB_SVG_CONFIG_SCHEMA",
    "PcbSvgConfig",
    "PcbSvgGlobalConfig",
    "PcbSvgViewConfig",
    "_apply_pcb_layer_selection",
    "_apply_pcb_view_selection",
    "_resolve_view_render_settings",
    "add_pcb_svg_option_arguments",
    "cmd_pcb_svg",
    "render_pcb_views_from_inputs",
    "resolve_pcb_svg_configs",
]
