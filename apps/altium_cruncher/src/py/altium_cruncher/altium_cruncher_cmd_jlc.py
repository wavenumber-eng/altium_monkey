"""JLCPCB manufacturing bundle command for altium_cruncher."""

from __future__ import annotations

import argparse
from collections.abc import Sequence
import logging
from pathlib import Path
import time

from colorama import Fore, Style

from altium_monkey.altium_pnp_position import (
    PNP_POSITION_MODES,
    normalize_pnp_position_mode,
)

from altium_cruncher._cruncher_console import CruncherUI
from altium_cruncher.bom_artifacts import (
    _bom_from_configured_source,
    _configured_bom_artifacts,
)
from altium_cruncher.pnp_artifacts import (
    _configured_pnp_artifacts,
    _pnp_format_option_error,
)
from altium_cruncher.altium_cruncher_common import find_prjpcb_in_cwd
from altium_cruncher.bom_pnp_cli_common import (
    configured_output_root,
    load_optional_bom_pnp_config,
    project_parameters_from_design,
    warn_for_unknown_variants,
    write_config_template,
)
from altium_cruncher.bom_pnp_model import (
    BOM_PNP_DEFAULT_CONFIG_NAME,
    BomPnpConfig,
    GroupedBomLine,
    filter_bom_components,
    group_bom_components,
    normalize_bom_components,
    select_variant_names,
)

log = logging.getLogger(__name__)


def _position_mode_arg(args: argparse.Namespace, config: BomPnpConfig) -> str:
    """Return the effective PnP position mode for JLC CPL output."""
    return normalize_pnp_position_mode(
        getattr(args, "position_mode", None) or config.pnp_position_mode
    )


def _fitted_grouped_bom_lines(
    raw_bom: Sequence[dict],
    config: BomPnpConfig,
) -> list[GroupedBomLine]:
    """Return grouped fitted BOM lines for JLCPCB Part # completeness checks."""
    components = normalize_bom_components(raw_bom, config.field_aliases)
    fitted = filter_bom_components(components, include_dnp=False)
    return group_bom_components(
        fitted,
        group_fields=config.bom_group_fields,
        split_dnp=config.split_dnp,
        prefix_order=config.prefix_order,
    )


def _missing_jlcpcb_bom_lines(
    fitted_lines: Sequence[GroupedBomLine],
) -> list[GroupedBomLine]:
    """Return fitted grouped BOM lines missing a canonical JLCPCB Part #."""
    return [
        line
        for line in fitted_lines
        if not line.fields.get("jlcpcb_part_number", "").strip()
    ]


def _report_missing_jlcpcb_parts(
    ui: CruncherUI,
    fitted_lines: Sequence[GroupedBomLine],
    *,
    variant_label: str,
    show_variant_prefix: bool,
) -> tuple[int, int]:
    """Print the JLCPCB Part # completeness status and missing-parts table to stderr."""
    missing = _missing_jlcpcb_bom_lines(fitted_lines)
    prefix = f" ({variant_label})" if show_variant_prefix else ""
    if not missing:
        ui.step_ok(
            f"JLCPCB Part #{prefix}:",
            f"all {len(fitted_lines)} fitted BOM line(s) populated",
        )
        return 0, 0

    missing_parts = sum(line.quantity for line in missing)
    ui.blank()
    ui.step_warn(
        f"Missing JLCPCB Part #{prefix}:",
        f"{len(missing)} BOM line(s) ({missing_parts} fitted part(s))",
    )
    rows: list[tuple[str, str, str, str, str, str]] = []
    for line in missing:
        fields = line.fields
        rows.append(
            (
                str(line.quantity),
                ", ".join(line.designators),
                fields.get("value", "") or fields.get("description", "") or "-",
                fields.get("footprint", "") or "-",
                fields.get("manufacturer_part_number", "") or "-",
                fields.get("manufacturer", "") or "-",
            )
        )
    ui.table(
        ("QTY", "DESIGNATORS", "VALUE", "FOOTPRINT", "MPN", "MFG"),
        rows,
        right_align=(0,),
        col_colors={
            0: f"{Fore.YELLOW}{Style.BRIGHT}",
            1: Fore.CYAN,
            4: Fore.YELLOW,
        },
        max_widths={1: 32, 2: 24, 3: 24, 4: 28, 5: 22},
    )
    return len(missing), missing_parts


def _process_jlc_variant(
    *,
    design: object,
    config: BomPnpConfig,
    input_file: Path,
    output_root: Path,
    variant: str | None,
    units: str,
    position_mode: str,
    exclude_no_bom: bool,
    project_parameters: dict[str, str],
    multi_variant: bool,
    ui: CruncherUI,
) -> tuple[int, int, int]:
    variant_label = variant or "base"
    ui.section("Variant", variant_label)
    t_var = time.perf_counter()
    with ui.spinner(f"Generating BOM and CPL ({variant_label})..."):
        bom = _bom_from_configured_source(design, config, variant=variant)  # type: ignore[arg-type]
        pnp = design.to_pnp(  # type: ignore[attr-defined]
            variant=variant,
            units=units,
            position_mode=position_mode,
            exclude_no_bom=exclude_no_bom,
        )
        bom_files = _configured_bom_artifacts(
            output_root,
            bom,
            config=config,
            source=input_file,
            variant=variant,
            project_parameters=project_parameters,
            output_kinds=("jlc-xlsx",),
            command="jlc",
        )
        pnp_files = _configured_pnp_artifacts(
            output_root,
            pnp,
            config=config,
            source=input_file,
            variant=variant,
            units=units,
            position_mode=position_mode,
            project_parameters=project_parameters,
            output_kinds=("jlc-cpl-xlsx",),
            command="jlc",
        )
    var_s = time.perf_counter() - t_var
    for path in bom_files:
        ui.step_ok("JLC BOM", target=path.name, elapsed_s=var_s)
    for path in pnp_files:
        ui.step_ok("JLC CPL", target=path.name)
    fitted_lines = _fitted_grouped_bom_lines(bom, config)
    miss_lines, miss_parts = _report_missing_jlcpcb_parts(
        ui,
        fitted_lines,
        variant_label=variant_label,
        show_variant_prefix=multi_variant,
    )
    return len(bom_files) + len(pnp_files), miss_lines, miss_parts


def _render_jlc_header(
    ui: CruncherUI,
    input_file: Path,
    output_root: Path,
    config_path: Path | None,
    auto_detected: str | None,
) -> None:
    header_rows: list[tuple[str, str]] = []
    if not auto_detected:
        header_rows.append(("Input", str(input_file)))
    header_rows.append(("Output", str(output_root)))
    if config_path is not None:
        header_rows.append(("Config", str(config_path)))
    ui.header("JLCPCB Bundle", input_file.name, rows=header_rows, auto_detected=auto_detected)


def _render_jlc_summary(
    ui: CruncherUI,
    output_root: Path,
    files_written: int,
    total_missing_lines: int,
    total_missing_parts: int,
    elapsed_s: float,
) -> None:
    summary_rows: list[tuple[str, str]] = [
        ("Output", str(output_root)),
        ("Files", f"{files_written} JLC file(s) written"),
    ]
    if total_missing_lines:
        summary_rows.append(
            (
                "Missing LCSC",
                f"{total_missing_lines} BOM line(s) ({total_missing_parts} fitted part(s))",
            )
        )
    ui.summary_banner(
        "JLCPCB Bundle",
        "complete" if total_missing_lines == 0 else "complete (missing LCSC)",
        elapsed_s=elapsed_s,
        ok=(total_missing_lines == 0),
        kv_rows=summary_rows,
    )


def cmd_jlc(args: argparse.Namespace) -> int:
    """Generate JLCPCB BOM and CPL files from one project input."""
    from altium_monkey.altium_design import AltiumDesign

    ui = CruncherUI(no_color=bool(getattr(args, "no_color", False)))
    started = time.perf_counter()

    write_config = getattr(args, "write_config", None)
    if write_config is not None:
        config_path = write_config_template(write_config)
        ui.step_ok("Wrote BOM/PnP config template", target=str(config_path))
        if not getattr(args, "file", None):
            return 0

    input_file, auto_detected = _resolve_input_file(args.file, ui=ui)
    if input_file is None:
        return 1

    config, config_path = load_optional_bom_pnp_config(getattr(args, "config", None))
    units = getattr(args, "units", None) or config.pnp_units
    position_mode = _position_mode_arg(args, config)
    option_error = _pnp_format_option_error("jlc-cpl-xlsx", units)
    if option_error:
        ui.step_err("Option error:", option_error)
        return 1

    output_root = configured_output_root(args.output)
    _render_jlc_header(ui, input_file, output_root, config_path, auto_detected)

    t_load = time.perf_counter()
    with ui.spinner(f"Loading project {input_file.name}..."):
        design = AltiumDesign.from_prjpcb(input_file)
    available_variants = design.get_variants()
    variant_detail = (
        f"{len(available_variants)} variant(s): {', '.join(available_variants)}"
        if available_variants
        else "no variants defined"
    )
    ui.step_ok("Loaded project", variant_detail, elapsed_s=time.perf_counter() - t_load)

    variants_to_process = select_variant_names(
        available_variants,
        config,
        cli_variant=getattr(args, "variant", None),
        cli_all_variants=getattr(args, "all_variants", False),
    )
    warn_for_unknown_variants(log, variants_to_process, available_variants)

    project_parameters = project_parameters_from_design(design)
    exclude_no_bom = getattr(args, "exclude_no_bom", False) or config.pnp_exclude_no_bom
    files_written = 0
    total_missing_lines = 0
    total_missing_parts = 0
    multi_variant = len(variants_to_process) > 1
    for variant in variants_to_process:
        written_i, miss_l, miss_p = _process_jlc_variant(
            design=design,
            config=config,
            input_file=input_file,
            output_root=output_root,
            variant=variant,
            units=units,
            position_mode=position_mode,
            exclude_no_bom=exclude_no_bom,
            project_parameters=project_parameters,
            multi_variant=multi_variant,
            ui=ui,
        )
        files_written += written_i
        total_missing_lines += miss_l
        total_missing_parts += miss_p

    _render_jlc_summary(
        ui,
        output_root,
        files_written,
        total_missing_lines,
        total_missing_parts,
        time.perf_counter() - started,
    )
    return 0


def _resolve_input_file(
    file_arg: str | None, *, ui: CruncherUI
) -> tuple[Path | None, str | None]:
    """Resolve an explicit or auto-detected project input."""
    auto_detected: str | None = None
    if file_arg:
        input_file = Path(file_arg).resolve()
        if not input_file.exists():
            ui.step_err("File not found:", str(input_file))
            return None, None
    else:
        input_file = find_prjpcb_in_cwd()
        if input_file is None:
            ui.step_err("No file specified and no .PrjPcb found in current directory")
            ui.step_info("Usage:", "altium-cruncher jlc [project.PrjPcb]")
            return None, None
        auto_detected = input_file.name

    if input_file.suffix.lower() != ".prjpcb":
        ui.step_err(f"JLC output requires a .PrjPcb file, got: {input_file.suffix}")
        return None, None
    return input_file, auto_detected


def register_parser(subparsers: argparse._SubParsersAction) -> argparse.ArgumentParser:
    """Register the jlc subcommand."""
    parser = subparsers.add_parser(
        "jlc",
        help="generate JLCPCB BOM and CPL outputs from an Altium project",
        description="Generate a JLCPCB BOM XLSX and CPL XLSX from one PrjPcb. "
        "The command reuses the BOM/PnP config for aliases, sorting, variants, "
        "and output naming.",
        epilog="Examples:\n"
        "  altium-cruncher jlc project.PrjPcb\n"
        "  altium-cruncher jlc project.PrjPcb --variant B4\n"
        "  altium-cruncher jlc project.PrjPcb --all-variants\n"
        "  altium-cruncher jlc project.PrjPcb --position-mode component-origin\n"
        "  altium-cruncher jlc project.PrjPcb --config bom.config\n"
        "  altium-cruncher jlc --write-config bom.config",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "file",
        nargs="?",
        help="PrjPcb file (optional if PrjPcb in CWD)",
    )
    parser.add_argument(
        "-o",
        "--output",
        type=Path,
        help="output root directory (default: ./output)",
    )
    parser.add_argument(
        "--config",
        type=Path,
        help="BOM/PnP JSON/JSONC config (default: ./bom.config if present)",
    )
    parser.add_argument(
        "--write-config",
        nargs="?",
        const=Path(BOM_PNP_DEFAULT_CONFIG_NAME),
        type=Path,
        metavar="PATH",
        help="write a default BOM/PnP config template",
    )
    parser.add_argument("--variant", type=str, help="filter by specific variant name")
    parser.add_argument(
        "--all-variants",
        action="store_true",
        help="generate outputs for all variants plus base",
    )
    parser.add_argument(
        "--units",
        choices=["mm", "mils"],
        default=None,
        help="coordinate units (JLC CPL requires mm)",
    )
    parser.add_argument(
        "--position-mode",
        choices=list(PNP_POSITION_MODES),
        default=None,
        help="placement position mode (default: config value or altium-pick-place)",
    )
    parser.add_argument(
        "--exclude-no-bom",
        action="store_true",
        help="exclude STANDARD_NO_BOM components from CPL generation",
    )
    parser.add_argument(
        "--no-color",
        action="store_true",
        help="disable ANSI colors and spinners in console output",
    )
    parser.set_defaults(handler=cmd_jlc)
    return parser
