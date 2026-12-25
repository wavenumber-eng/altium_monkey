"""Run 3D Z-stack signal timing and via stub analysis on Altium .PcbDoc or .PrjPcb files."""

from __future__ import annotations

import argparse
from collections.abc import Sequence
from dataclasses import dataclass
import json
import math
from pathlib import Path
import sys

from altium_monkey.altium_pcb_enums import VelocitySource, ViaTimingMode
from altium_monkey.altium_pcbdoc import AltiumPcbDoc
from altium_monkey.timing import (
    TimingBoardInventory,
    TimingOptions,
    TimingReport,
    ViaTransitionTiming,
    analyze_timing,
    inspect_timing_inventory,
)

from ._timing_console import (
    _TimingConsole,
    _TimingRenderConfig,
    _render_board_report,
    _render_header,
    _render_inventory,
    _render_summary_banner,
)
from .altium_cruncher_cmd_drc import (
    DEFAULT_DISPLAY_LIMIT,
    _collect_board_paths,
    _discover_inputs,
    _parse_csv_tokens,
    _resolve_log_level,
    _write_json_file,
)

TIMING_CLI_SCHEMA = "timing.cli.a0"
TIMING_LIST_SCHEMA = "timing.list.a0"
DEFAULT_MIN_STUB_MM = 0.0001
_VALID_SORT_KEYS: frozenset[str] = frozenset(
    {"delay", "length", "stub", "delta", "name"}
)


@dataclass(frozen=True)
class _TimingCliOptions:
    """Validated CLI options for `acr timing`."""

    xsignals: tuple[str, ...]
    classes: tuple[str, ...]
    net_classes: tuple[str, ...]
    nets: tuple[str, ...]
    diff_pairs: tuple[str, ...]
    list_mode: bool
    include_nets: bool
    stubs_only: bool
    via_mode: ViaTimingMode
    velocity_source: VelocitySource
    sort_key: str | None
    min_stub_mm: float
    limit: int
    show_all: bool
    back_annotate_vias: bool
    output_path: Path | None
    no_color: bool
    emit_json: bool
    log_level: int

    def effective_limit(self) -> int | None:
        if self.show_all or self.limit == 0:
            return None
        return self.limit

    def has_selectors(self) -> bool:
        return bool(
            self.xsignals
            or self.classes
            or self.net_classes
            or self.nets
            or self.diff_pairs
        )

    def to_render_config(self) -> _TimingRenderConfig:
        return _TimingRenderConfig(
            xsignals=self.xsignals,
            classes=self.classes,
            net_classes=self.net_classes,
            nets=self.nets,
            diff_pairs=self.diff_pairs,
            list_mode=self.list_mode,
            include_nets=self.include_nets,
            stubs_only=self.stubs_only,
            via_mode=self.via_mode,
            velocity_source=self.velocity_source,
            sort_key=self.sort_key,
            min_stub_mm=self.min_stub_mm,
            effective_limit=self.effective_limit(),
            back_annotate_vias=self.back_annotate_vias,
            output_path=self.output_path,
        )


def register_parser(
    subparsers: argparse._SubParsersAction[argparse.ArgumentParser],
) -> None:
    """Register the `timing` subcommand."""
    parser = subparsers.add_parser(
        "timing",
        help="Analyze 3D Z-stack xSignal/net timing, true layer-to-layer via delay, and via stubs",
        description=(
            "Run 3D Z-stack signal timing, multi-hop xSignal flight-time, net-class/diff-pair "
            "skew, and via stub analysis on an Altium .PcbDoc or .PrjPcb."
        ),
    )
    parser.add_argument(
        "file",
        nargs="?",
        default=None,
        help="Path to a .PcbDoc or .PrjPcb file (auto-detected if omitted)",
    )
    parser.add_argument(
        "--xsignal",
        action="append",
        default=None,
        metavar="LIST",
        help="Comma-separated xSignal names (case-insensitive)",
    )
    parser.add_argument(
        "--class",
        dest="class_name",
        action="append",
        default=None,
        metavar="LIST",
        help="Comma-separated xSignal class or net class names (case-insensitive)",
    )
    parser.add_argument(
        "--net-class",
        action="append",
        default=None,
        metavar="LIST",
        help="Comma-separated net class names only (case-insensitive)",
    )
    parser.add_argument(
        "--net",
        action="append",
        default=None,
        metavar="LIST",
        help="Comma-separated net names (case-insensitive)",
    )
    parser.add_argument(
        "--diff-pair",
        action="append",
        default=None,
        metavar="LIST",
        help="Comma-separated differential pair names (case-insensitive)",
    )
    parser.add_argument(
        "--list",
        dest="list_mode",
        action="store_true",
        help="List board xSignals, classes, and differential pairs without tracing",
    )
    parser.add_argument(
        "--include-nets",
        action="store_true",
        help="Include standalone net timing entries for routed nets",
    )
    parser.add_argument(
        "--stubs-only",
        action="store_true",
        help="Report only plated barrel (via / TH pad) stub metrics",
    )
    parser.add_argument(
        "--via-mode",
        default="true-z",
        metavar="MODE",
        help="Via Z-axis delay mode: true-z (default; aliases true, true_z), altium, or compare",
    )
    parser.add_argument(
        "--velocity-source",
        default="auto",
        metavar="SRC",
        help="Trace velocity source: auto (default), profile, or analytic",
    )
    parser.add_argument(
        "--sort",
        default=None,
        metavar="KEY",
        help="Sort displayed signals by delay, length, stub, delta, or name",
    )
    parser.add_argument(
        "--min-stub-mm",
        type=float,
        default=DEFAULT_MIN_STUB_MM,
        metavar="MM",
        help="Minimum stub length in mm for displayed stub rows (default: 0.0001)",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=DEFAULT_DISPLAY_LIMIT,
        metavar="N",
        help="Max signal/stub rows printed per section per board (default: 25; 0 = all)",
    )
    parser.add_argument(
        "--all",
        dest="show_all",
        action="store_true",
        help="Print all signal and stub rows (overrides --limit)",
    )
    parser.add_argument(
        "--back-annotate-vias",
        action="store_true",
        help="Write true layer-to-layer Z-axis via delay (ps) into Vias6 (requires -o PATH)",
    )
    parser.add_argument(
        "-o",
        "--output",
        default=None,
        metavar="PATH",
        help="Destination .PcbDoc (with --back-annotate-vias) or JSON report path",
    )
    parser.add_argument(
        "--no-color",
        action="store_true",
        help="Disable ANSI colors and terminal spinners",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Emit machine-readable JSON report to stdout",
    )
    parser.set_defaults(handler=cmd_timing)


def _parse_via_mode(raw: str) -> ViaTimingMode:
    low = raw.strip().lower()
    if low in {"true", "true-z", "true_z"}:
        return ViaTimingMode.TRUE_Z
    if low == "altium":
        return ViaTimingMode.ALTIUM
    if low == "compare":
        return ViaTimingMode.COMPARE
    raise ValueError(f"Invalid --via-mode '{raw}': expected true-z, altium, or compare")


def _parse_velocity_source(raw: str) -> VelocitySource:
    low = raw.strip().lower()
    if low == "auto":
        return VelocitySource.AUTO
    if low == "profile":
        return VelocitySource.PROFILE
    if low == "analytic":
        return VelocitySource.ANALYTIC
    raise ValueError(
        f"Invalid --velocity-source '{raw}': expected auto, profile, or analytic"
    )


def _parse_sort_key(raw: str | None) -> str | None:
    if raw is None:
        return None
    low = raw.strip().lower()
    if low not in _VALID_SORT_KEYS:
        raise ValueError(
            f"Invalid --sort '{raw}': expected delay, length, stub, delta, or name"
        )
    return low


def _collect_csv_arg(flag: str, values: Sequence[str] | None) -> tuple[str, ...]:
    if not values:
        return ()
    out: list[str] = []
    for raw in values:
        out.extend(_parse_csv_tokens(flag, str(raw)))
    return tuple(out)


def _parse_output_and_limits(
    args: argparse.Namespace,
) -> tuple[float, int, Path | None]:
    min_stub = float(getattr(args, "min_stub_mm", DEFAULT_MIN_STUB_MM))
    if not math.isfinite(min_stub) or min_stub < 0.0:
        raise ValueError("--min-stub-mm must be a finite non-negative number")
    limit = int(getattr(args, "limit", DEFAULT_DISPLAY_LIMIT))
    if limit < 0:
        raise ValueError("--limit must be a non-negative integer")
    raw_out = getattr(args, "output", None)
    output_path: Path | None = None
    if raw_out is not None:
        trimmed = str(raw_out).strip()
        if not trimmed:
            raise ValueError("--output value cannot be empty")
        output_path = Path(trimmed)
    return (min_stub, limit, output_path)


def _validate_mode_combo(
    list_mode: bool, back_annotate: bool, output_path: Path | None
) -> None:
    if list_mode and back_annotate:
        raise ValueError("--list cannot be combined with --back-annotate-vias")
    if back_annotate and output_path is None:
        raise ValueError("--back-annotate-vias requires -o/--output <PATH>")


def _parse_cli_options(args: argparse.Namespace) -> _TimingCliOptions | None:
    try:
        xsignals = _collect_csv_arg("--xsignal", getattr(args, "xsignal", None))
        classes = _collect_csv_arg("--class", getattr(args, "class_name", None))
        net_classes = _collect_csv_arg("--net-class", getattr(args, "net_class", None))
        nets = _collect_csv_arg("--net", getattr(args, "net", None))
        diff_pairs = _collect_csv_arg("--diff-pair", getattr(args, "diff_pair", None))
        via_mode = _parse_via_mode(str(getattr(args, "via_mode", "true-z")))
        vel_src = _parse_velocity_source(str(getattr(args, "velocity_source", "auto")))
        sort_key = _parse_sort_key(getattr(args, "sort", None))
        min_stub, limit, output_path = _parse_output_and_limits(args)
        list_mode = bool(getattr(args, "list_mode", False))
        back_annotate = bool(getattr(args, "back_annotate_vias", False))
        _validate_mode_combo(list_mode, back_annotate, output_path)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return None
    return _TimingCliOptions(
        xsignals=xsignals,
        classes=classes,
        net_classes=net_classes,
        nets=nets,
        diff_pairs=diff_pairs,
        list_mode=list_mode,
        include_nets=bool(getattr(args, "include_nets", False)),
        stubs_only=bool(getattr(args, "stubs_only", False)),
        via_mode=via_mode,
        velocity_source=vel_src,
        sort_key=sort_key,
        min_stub_mm=min_stub,
        limit=limit,
        show_all=bool(getattr(args, "show_all", False)),
        back_annotate_vias=back_annotate,
        output_path=output_path,
        no_color=bool(getattr(args, "no_color", False)),
        emit_json=bool(getattr(args, "json", False)),
        log_level=_resolve_log_level(args),
    )


def _record_via_update(via: ViaTransitionTiming, updates: dict[int, float]) -> None:
    if via.kind == "via" and via.true_z_delay_ps > 0.0:
        updates[via.record_index] = max(
            updates.get(via.record_index, 0.0), via.true_z_delay_ps
        )


def _record_xsignal_via_updates(
    report: TimingReport,
    net_only_filter: frozenset[str] | None,
    updates: dict[int, float],
) -> None:
    for sig in report.xsignals:
        for via in sig.vias:
            if (
                net_only_filter is None
                or (via.net or "").strip().lower() in net_only_filter
            ):
                _record_via_update(via, updates)


def _record_net_and_barrel_via_updates(
    report: TimingReport, opts: _TimingCliOptions, updates: dict[int, float]
) -> None:
    if not opts.stubs_only:
        for sig in report.nets:
            for via in sig.vias:
                _record_via_update(via, updates)
    if opts.stubs_only or not opts.has_selectors():
        for barrel in report.barrels:
            if len(barrel.connected_layers) >= 2:
                _record_via_update(barrel, updates)


def _requested_xsignal_class(report: TimingReport, opts: _TimingCliOptions) -> bool:
    if not opts.classes:
        return False
    requested = frozenset(c.strip().lower() for c in opts.classes)
    return any(cls.class_name.strip().lower() in requested for cls in report.classes)


def _collect_via_back_annotation_updates(
    report: TimingReport, opts: _TimingCliOptions
) -> dict[int, float]:
    updates: dict[int, float] = {}
    net_only_filter = (
        frozenset(n.strip().lower() for n in opts.nets)
        if opts.nets
        and not opts.xsignals
        and not _requested_xsignal_class(report, opts)
        else None
    )
    if not opts.stubs_only:
        _record_xsignal_via_updates(report, net_only_filter, updates)
    _record_net_and_barrel_via_updates(report, opts, updates)
    return updates


def _apply_via_back_annotation(
    doc: AltiumPcbDoc,
    output_path: Path,
    report: TimingReport,
    opts: _TimingCliOptions,
) -> int:
    updates = _collect_via_back_annotation_updates(report, opts)
    modified = 0
    for idx, delay_ps in sorted(updates.items()):
        if 0 <= idx < len(doc.vias):
            doc.vias[idx].propagation_delay_ps = delay_ps
            modified += 1
    if output_path.parent != Path(""):
        output_path.parent.mkdir(parents=True, exist_ok=True)
    doc.save(output_path)
    return modified


def _encode_inventory_json(inventories: Sequence[TimingBoardInventory]) -> str:
    if len(inventories) == 1:
        payload: dict[str, object] = {"schema": TIMING_LIST_SCHEMA}
        payload.update(inventories[0].to_dict())
    else:
        payload = {
            "schema": TIMING_LIST_SCHEMA,
            "boards": [inv.to_dict() for inv in inventories],
        }
    return json.dumps(payload, indent=2)


def _encode_reports_json(
    reports: Sequence[TimingReport],
    back_annotated: tuple[int, str] | None,
) -> str:
    if len(reports) == 1:
        payload: dict[str, object] = {"schema": TIMING_CLI_SCHEMA}
        if back_annotated is not None:
            payload["back_annotated_vias"] = back_annotated[0]
            payload["output"] = back_annotated[1]
        payload.update(reports[0].to_dict())
    else:
        payload = {
            "schema": TIMING_CLI_SCHEMA,
            "boards": [r.to_dict() for r in reports],
        }
    return json.dumps(payload, indent=2)


def _emit_json_if_requested(
    encoded: str, *, emit_json: bool, json_out_path: Path | None
) -> int | None:
    if json_out_path is not None:
        try:
            _write_json_file(json_out_path, encoded)
        except OSError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
    if emit_json:
        print(encoded)
        return 0
    return None


def _run_list_mode(board_paths: Sequence[Path], opts: _TimingCliOptions) -> int:
    console = (
        None
        if opts.emit_json
        else _TimingConsole(no_color=opts.no_color, log_level=opts.log_level)
    )
    cfg = opts.to_render_config()
    if console is not None:
        _render_header(console, board_paths, cfg)
    inventories: list[TimingBoardInventory] = []
    for path in board_paths:
        try:
            doc = AltiumPcbDoc.from_file(path)
            inventories.append(inspect_timing_inventory(doc, str(path)))
        except Exception as exc:  # noqa: BLE001
            print(f"error: {path}: {exc}", file=sys.stderr)
            return 1
    if opts.emit_json or opts.output_path is not None:
        rc = _emit_json_if_requested(
            _encode_inventory_json(inventories),
            emit_json=opts.emit_json,
            json_out_path=opts.output_path,
        )
        if rc is not None:
            return rc
    if console is not None:
        _render_inventory(console, inventories, cfg, opts.output_path)
    return 0


def _analyze_single_board(
    path: Path, opts: _TimingCliOptions, console: _TimingConsole | None
) -> tuple[TimingReport, AltiumPcbDoc]:
    timing_opts = TimingOptions(
        via_mode=opts.via_mode,
        velocity_source=opts.velocity_source,
        include_nets=opts.include_nets,
        stubs_only=opts.stubs_only,
        board_label=str(path),
        xsignals=opts.xsignals,
        classes=opts.classes,
        net_classes=opts.net_classes,
        nets=opts.nets,
        diff_pairs=opts.diff_pairs,
    )
    if console is None:
        doc = AltiumPcbDoc.from_file(path)
        return (analyze_timing(doc, timing_opts), doc)
    with console.spinner(f"Analyzing {path.name}..."):
        doc = AltiumPcbDoc.from_file(path)
        return (analyze_timing(doc, timing_opts), doc)


def _analyze_all_boards(
    board_paths: Sequence[Path],
    opts: _TimingCliOptions,
    console: _TimingConsole | None,
) -> tuple[list[TimingReport], list[AltiumPcbDoc]] | None:
    reports: list[TimingReport] = []
    docs: list[AltiumPcbDoc] = []
    for path in board_paths:
        try:
            rep, doc = _analyze_single_board(path, opts, console)
            reports.append(rep)
            docs.append(doc)
        except Exception as exc:  # noqa: BLE001
            print(f"error: {path}: {exc}", file=sys.stderr)
            return None
    return (reports, docs)


def _emit_analysis_outputs(
    reports: Sequence[TimingReport],
    opts: _TimingCliOptions,
    console: _TimingConsole | None,
    back_annotated: tuple[int, str] | None,
) -> int:
    json_out_path = None if opts.back_annotate_vias else opts.output_path
    if opts.emit_json or json_out_path is not None:
        rc = _emit_json_if_requested(
            _encode_reports_json(reports, back_annotated),
            emit_json=opts.emit_json,
            json_out_path=json_out_path,
        )
        if rc is not None:
            return rc
    if console is not None:
        cfg = opts.to_render_config()
        multi = len(reports) > 1
        for rep in reports:
            _render_board_report(console, rep, cfg, multi_board=multi)
        _render_summary_banner(
            console,
            reports,
            back_annotated=back_annotated,
            json_output=json_out_path,
        )
    return 0


def _maybe_back_annotate(
    doc: AltiumPcbDoc, report: TimingReport, opts: _TimingCliOptions
) -> tuple[tuple[int, str] | None, int]:
    if not opts.back_annotate_vias or opts.output_path is None:
        return (None, 0)
    try:
        count = _apply_via_back_annotation(doc, opts.output_path, report, opts)
    except Exception as exc:  # noqa: BLE001
        print(f"error: back-annotation failed: {exc}", file=sys.stderr)
        return (None, 1)
    return ((count, str(opts.output_path)), 0)


def _run_analysis_mode(board_paths: Sequence[Path], opts: _TimingCliOptions) -> int:
    if opts.back_annotate_vias and len(board_paths) != 1:
        print(
            "error: --back-annotate-vias requires a single .PcbDoc input",
            file=sys.stderr,
        )
        return 2
    console = (
        None
        if opts.emit_json
        else _TimingConsole(no_color=opts.no_color, log_level=opts.log_level)
    )
    if console is not None:
        _render_header(console, board_paths, opts.to_render_config())
    analyzed = _analyze_all_boards(board_paths, opts, console)
    if analyzed is None:
        return 1
    reports, docs = analyzed
    back_annotated, ba_rc = _maybe_back_annotate(docs[0], reports[0], opts)
    if ba_rc != 0:
        return ba_rc
    return _emit_analysis_outputs(reports, opts, console, back_annotated)


def cmd_timing(args: argparse.Namespace) -> int:
    """Execute the `timing` subcommand."""
    opts = _parse_cli_options(args)
    if opts is None:
        return 2
    try:
        board_paths = _collect_board_paths(
            _discover_inputs(getattr(args, "file", None), Path.cwd())
        )
    except (FileNotFoundError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    if not board_paths:
        print("error: No .PcbDoc found to analyze", file=sys.stderr)
        return 1
    if opts.list_mode:
        return _run_list_mode(board_paths, opts)
    return _run_analysis_mode(board_paths, opts)
