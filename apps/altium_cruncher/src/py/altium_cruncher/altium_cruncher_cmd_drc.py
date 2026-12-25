"""`drc` CLI command: runs PCB Design Rule Checks on a .PcbDoc or .PrjPcb."""

from __future__ import annotations

import argparse
from dataclasses import dataclass
import json
import logging
import math
from pathlib import Path
import sys

from altium_monkey.altium_pcb_enums import ViaTimingMode
from altium_monkey.altium_pcbdoc import AltiumPcbDoc
from altium_monkey.altium_prjpcb import AltiumPrjPcb
from altium_monkey.drc import DrcEngine, DrcOptions, DrcReport

from ._drc_console import (
    _BoardRuleDisplay,
    _DrcConsole,
    _DrcRenderConfig,
    _render_board_report,
    _render_header,
    _render_list_rules,
    _render_summary_banner,
)

DRC_CLI_SCHEMA = "drc.cli.a0"
DRC_RULES_SCHEMA = "drc.rules.a0"
DEFAULT_DISPLAY_LIMIT = 25

_LOG_LEVEL_BY_NAME: dict[str, int] = {
    "debug": logging.DEBUG,
    "info": logging.INFO,
    "warning": logging.WARNING,
    "error": logging.ERROR,
    "critical": logging.CRITICAL,
}


@dataclass(frozen=True)
class _DrcCliOptions:
    """Validated CLI options for `altium-cruncher drc`."""

    selected_rules: tuple[str, ...] | None
    via_mode: ViaTimingMode
    repour: bool
    batch_options: bool
    strict_connections: bool
    list_rules: bool
    max_violations: int | None
    tolerance_nm: float
    show_passed: bool
    show_waived: bool
    limit: int
    show_all: bool
    output_path: Path | None
    no_color: bool
    emit_json: bool
    no_fail: bool
    log_level: int

    def effective_limit(self) -> int | None:
        if self.show_all or self.limit == 0:
            return None
        return self.limit

    def to_render_config(self) -> _DrcRenderConfig:
        return _DrcRenderConfig(
            selected_rules=self.selected_rules,
            via_mode=self.via_mode,
            repour=self.repour,
            batch_options=self.batch_options,
            strict_connections=self.strict_connections,
            max_violations=self.max_violations,
            tolerance_nm=self.tolerance_nm,
            show_passed=self.show_passed,
            show_waived=self.show_waived,
            effective_limit=self.effective_limit(),
            output_path=self.output_path,
        )


@dataclass(frozen=True)
class _BoardRuleInventory:
    """Per-board rule counts returned by `--list-rules`."""

    board_path: str
    enabled_built_in_rules: dict[str, int]
    unsupported_rule_kinds: list[str]

    def to_dict(self) -> dict[str, object]:
        return {
            "board_path": self.board_path,
            "enabled_built_in_rules": self.enabled_built_in_rules,
            "unsupported_rule_kinds": self.unsupported_rule_kinds,
        }

    def to_display(self) -> _BoardRuleDisplay:
        return _BoardRuleDisplay(
            board_path=self.board_path,
            enabled_built_in_rules=self.enabled_built_in_rules,
            unsupported_rule_kinds=self.unsupported_rule_kinds,
        )


def register_parser(
    subparsers: argparse._SubParsersAction[argparse.ArgumentParser],
) -> None:
    """Register the `drc` subcommand on the CLI parser."""
    p = subparsers.add_parser(
        "drc",
        help="Run PCB Design Rule Checks on a .PcbDoc or .PrjPcb",
        description=(
            "Run built-in Design Rule Checks (core electrical/board, copper and drill "
            "fabrication, and high-speed timing/backdrilling rules) on an Altium .PcbDoc "
            "or every .PcbDoc in a .PrjPcb."
        ),
    )
    p.add_argument(
        "file",
        nargs="?",
        default=None,
        help="Path to .PcbDoc or .PrjPcb (default: auto-discover in current directory)",
    )
    p.add_argument(
        "--rules",
        default=None,
        help="Comma-separated list of built-in rule kinds to evaluate (default: all 15)",
    )
    p.add_argument(
        "--exclude-rules",
        default=None,
        help="Comma-separated list of built-in rule kinds to exclude",
    )
    p.add_argument(
        "--list-rules",
        action="store_true",
        help="Print built-in rule kinds (and board-enabled counts when FILE is given)",
    )
    p.add_argument(
        "--via-mode",
        default="altium",
        help="Via timing model for Length/MatchedLengths: altium (default) or true-z",
    )
    p.add_argument(
        "--repour",
        action="store_true",
        help="Semantically repour active signal-layer polygons before running DRC",
    )
    p.add_argument(
        "--batch-options",
        action="store_true",
        help="Honor saved Design Rule Checker Options6 batch checkboxes",
    )
    p.add_argument(
        "--strict-connections",
        action="store_true",
        help="Force strict incomplete-connection checking (CHECKBADCONNECTIONS=TRUE)",
    )
    p.add_argument(
        "--max-violations",
        type=int,
        default=None,
        help="Stop evaluation after emitting N violations per board",
    )
    p.add_argument(
        "--tolerance-nm",
        type=float,
        default=None,
        help="Geometric comparison tolerance in nanometres (default: 100)",
    )
    p.add_argument(
        "--show-passed",
        action="store_true",
        help="Include clean evaluated rules in the terminal summary table",
    )
    p.add_argument(
        "--show-waived",
        action="store_true",
        help="Include waived violations and waived-only rules in terminal output",
    )
    p.add_argument(
        "--limit",
        type=int,
        default=DEFAULT_DISPLAY_LIMIT,
        help="Max violations printed in terminal output per board (default: 25; 0 = all)",
    )
    p.add_argument(
        "--all",
        dest="show_all",
        action="store_true",
        help="Print all visible violations in terminal output (overrides --limit)",
    )
    p.add_argument(
        "-o",
        "--output",
        default=None,
        metavar="PATH",
        help="Write structured JSON report to PATH",
    )
    p.add_argument(
        "--no-color",
        action="store_true",
        help="Disable ANSI colors and terminal spinners",
    )
    p.add_argument(
        "--json",
        action="store_true",
        help="Emit machine-readable JSON report to stdout",
    )
    p.add_argument(
        "--no-fail",
        action="store_true",
        help="Exit 0 even when active violations are found (default: exit 1)",
    )
    p.set_defaults(handler=cmd_drc)


def _resolve_log_level(args: argparse.Namespace) -> int:
    if bool(getattr(args, "quiet", False)):
        return logging.WARNING
    if bool(getattr(args, "verbose", False)):
        return logging.DEBUG
    raw_level = getattr(args, "log_level", None)
    if raw_level:
        return _LOG_LEVEL_BY_NAME.get(str(raw_level).strip().lower(), logging.INFO)
    return logging.INFO


def _parse_csv_tokens(flag: str, raw: str) -> list[str]:
    tokens = [part.strip() for part in raw.split(",") if part.strip()]
    if not tokens:
        raise ValueError(f"{flag} list cannot be empty")
    return tokens


def _canonicalize_tokens(
    flag: str,
    tokens: list[str],
    canonical: dict[str, str],
    registered: tuple[str, ...],
) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    unknown: list[str] = []
    for token in tokens:
        match = canonical.get(token.casefold())
        if match is None:
            unknown.append(token)
        elif match not in seen:
            seen.add(match)
            out.append(match)
    if unknown:
        valid = ", ".join(registered)
        bad = ", ".join(unknown)
        raise ValueError(f"Unknown rule kind(s) for {flag}: {bad}. Valid rules: {valid}")
    return out


def _resolve_selected_rules(
    raw_rules: str | None,
    raw_exclude: str | None,
    registered: tuple[str, ...],
) -> tuple[str, ...] | None:
    if raw_rules is None and raw_exclude is None:
        return None
    canonical = {name.casefold(): name for name in registered}
    base = (
        _canonicalize_tokens(
            "--rules", _parse_csv_tokens("--rules", raw_rules), canonical, registered
        )
        if raw_rules is not None
        else list(registered)
    )
    if raw_exclude is not None:
        excluded = set(
            _canonicalize_tokens(
                "--exclude-rules",
                _parse_csv_tokens("--exclude-rules", raw_exclude),
                canonical,
                registered,
            )
        )
        base = [name for name in base if name not in excluded]
    if not base:
        raise ValueError("No rules remain after applying --rules and --exclude-rules")
    return tuple(base)


def _parse_via_mode(raw: str) -> ViaTimingMode:
    mode = raw.strip().lower()
    if mode == "altium":
        return ViaTimingMode.ALTIUM
    if mode in {"true-z", "true_z"}:
        return ViaTimingMode.TRUE_Z
    raise ValueError(f"Invalid --via-mode '{mode}': expected 'altium' or 'true-z'")


def _parse_numeric_limits(args: argparse.Namespace) -> tuple[int | None, float, int]:
    max_v: int | None = getattr(args, "max_violations", None)
    if max_v is not None and max_v < 0:
        raise ValueError("--max-violations must be a non-negative integer")
    raw_tol = getattr(args, "tolerance_nm", None)
    if raw_tol is not None and (not math.isfinite(float(raw_tol)) or float(raw_tol) < 0.0):
        raise ValueError("--tolerance-nm must be a finite non-negative number")
    tol = float(raw_tol) if raw_tol is not None else 100.0
    limit = int(getattr(args, "limit", DEFAULT_DISPLAY_LIMIT))
    if limit < 0:
        raise ValueError("--limit must be a non-negative integer")
    return max_v, tol, limit


def _parse_output_path(args: argparse.Namespace) -> Path | None:
    raw_out = getattr(args, "output", None)
    if raw_out is None:
        return None
    text = str(raw_out).strip()
    if not text:
        raise ValueError("--output path cannot be empty")
    return Path(text)


def _parse_drc_cli_options(
    args: argparse.Namespace, registered: tuple[str, ...]
) -> _DrcCliOptions | None:
    try:
        selected = _resolve_selected_rules(
            getattr(args, "rules", None),
            getattr(args, "exclude_rules", None),
            registered,
        )
        via_mode = _parse_via_mode(str(getattr(args, "via_mode", "altium")))
        max_v, tol, limit = _parse_numeric_limits(args)
        output_path = _parse_output_path(args)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return None
    return _DrcCliOptions(
        selected_rules=selected,
        via_mode=via_mode,
        repour=bool(getattr(args, "repour", False)),
        batch_options=bool(getattr(args, "batch_options", False)),
        strict_connections=bool(getattr(args, "strict_connections", False)),
        list_rules=bool(getattr(args, "list_rules", False)),
        max_violations=max_v,
        tolerance_nm=tol,
        show_passed=bool(getattr(args, "show_passed", False)),
        show_waived=bool(getattr(args, "show_waived", False)),
        limit=limit,
        show_all=bool(getattr(args, "show_all", False)),
        output_path=output_path,
        no_color=bool(getattr(args, "no_color", False)),
        emit_json=bool(getattr(args, "json", False)),
        no_fail=bool(getattr(args, "no_fail", False)),
        log_level=_resolve_log_level(args),
    )


def _discover_inputs(file_arg: str | None, cwd: Path) -> list[Path]:
    if file_arg is not None:
        target = (cwd / file_arg).resolve()
        if not target.exists():
            raise FileNotFoundError(f"File not found: {target}")
        if target.suffix.lower() not in {".pcbdoc", ".prjpcb"}:
            raise ValueError(
                f"Unsupported file type {target.suffix}; use .PcbDoc or .PrjPcb"
            )
        return [target]
    projects = sorted(p for p in cwd.iterdir() if p.is_file() and p.suffix.lower() == ".prjpcb")
    if projects:
        return [p.resolve() for p in projects]
    boards = sorted(p for p in cwd.iterdir() if p.is_file() and p.suffix.lower() == ".pcbdoc")
    if boards:
        return [p.resolve() for p in boards]
    raise FileNotFoundError(f"No .PrjPcb or .PcbDoc found in {cwd}")


def _collect_board_paths(inputs: list[Path]) -> list[Path]:
    out: list[Path] = []
    for path in inputs:
        if path.suffix.lower() != ".prjpcb":
            out.append(path)
            continue
        project = AltiumPrjPcb(path)
        for doc in project.get_pcbdoc_paths():
            if doc.is_file():
                out.append(doc.resolve())
    return out


def _board_report_payload(report: DrcReport) -> dict[str, object]:
    active = report.active_violation_count
    return {
        "status": "pass" if active == 0 else "fail",
        "active_violation_count": active,
        "waived_violation_count": report.waived_violation_count,
        "error_count": report.error_count,
        **report.to_dict(),
    }


def _encode_reports_json(reports: list[DrcReport]) -> str:
    if len(reports) == 1:
        payload: dict[str, object] = {
            "schema": DRC_CLI_SCHEMA,
            **_board_report_payload(reports[0]),
        }
    else:
        boards = [_board_report_payload(r) for r in reports]
        active = sum(r.active_violation_count for r in reports)
        waived = sum(r.waived_violation_count for r in reports)
        errors = sum(r.error_count for r in reports)
        payload = {
            "schema": DRC_CLI_SCHEMA,
            "status": "pass" if active == 0 else "fail",
            "active_violation_count": active,
            "waived_violation_count": waived,
            "error_count": errors,
            "boards": boards,
        }
    return json.dumps(payload, indent=2)


def _write_json_file(path: Path, encoded: str) -> None:
    if path.parent and str(path.parent) not in {"", "."}:
        path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"{encoded}\n", encoding="utf-8")


def _emit_encoded_json(encoded: str, opts: _DrcCliOptions) -> int:
    if opts.output_path is not None:
        try:
            _write_json_file(opts.output_path, encoded)
        except OSError as exc:
            print(f"error: failed to write {opts.output_path}: {exc}", file=sys.stderr)
            return 1
    if opts.emit_json:
        print(encoded)
    return 0


def _inspect_explicit_boards(
    engine: DrcEngine, file_arg: str, cwd: Path, batch_options: bool
) -> list[_BoardRuleInventory]:
    discovered = _discover_inputs(file_arg, cwd)
    board_paths = _collect_board_paths(discovered)
    if not board_paths:
        raise FileNotFoundError("No .PcbDoc found to inspect")
    infos: list[_BoardRuleInventory] = []
    for path in board_paths:
        pcbdoc = AltiumPcbDoc.from_file(path)
        enabled_map, unsupported = engine.inspect_board_rules(
            pcbdoc, respect_board_drc_options=batch_options
        )
        infos.append(
            _BoardRuleInventory(
                board_path=str(path),
                enabled_built_in_rules=enabled_map,
                unsupported_rule_kinds=list(unsupported),
            )
        )
    return infos


def _run_list_rules(
    engine: DrcEngine, file_arg: str | None, opts: _DrcCliOptions
) -> int:
    built_ins = engine.registered_rule_kinds()
    boards: list[_BoardRuleInventory] | None = None
    if file_arg is not None:
        try:
            boards = _inspect_explicit_boards(engine, file_arg, Path.cwd(), opts.batch_options)
        except Exception as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
    if opts.emit_json or opts.output_path is not None:
        payload: dict[str, object] = {
            "schema": DRC_RULES_SCHEMA,
            "built_in_rules": list(built_ins),
        }
        if boards is not None:
            payload["boards"] = [b.to_dict() for b in boards]
        if _emit_encoded_json(json.dumps(payload, indent=2), opts) != 0:
            return 1
        if opts.emit_json:
            return 0
    console = _DrcConsole(no_color=opts.no_color, log_level=opts.log_level)
    display_boards = [b.to_display() for b in boards] if boards is not None else None
    _render_list_rules(console, built_ins, display_boards, opts.output_path)
    return 0


def _run_single_board(
    engine: DrcEngine,
    path: Path,
    opts: _DrcCliOptions,
    console: _DrcConsole | None,
) -> DrcReport:
    drc_opts = DrcOptions(
        enabled_rule_kinds=opts.selected_rules,
        max_violations=opts.max_violations,
        tolerance_nm=opts.tolerance_nm,
        board_path=str(path),
        respect_board_drc_options=opts.batch_options,
        use_repoured_copper=opts.repour,
        via_timing_mode=opts.via_mode,
        force_check_bad_connections=opts.strict_connections,
    )
    if console is None:
        return engine.run(AltiumPcbDoc.from_file(path), drc_opts)
    with console.spinner(f"Checking {path.name}..."):
        return engine.run(AltiumPcbDoc.from_file(path), drc_opts)


def _emit_drc_outputs(
    reports: list[DrcReport],
    opts: _DrcCliOptions,
    console: _DrcConsole | None,
) -> int:
    if opts.emit_json or opts.output_path is not None:
        if _emit_encoded_json(_encode_reports_json(reports), opts) != 0:
            return 1
        if opts.emit_json:
            return 0
    if console is not None:
        cfg = opts.to_render_config()
        selected_fold = (
            frozenset(rk.casefold() for rk in opts.selected_rules)
            if opts.selected_rules is not None
            else None
        )
        multi = len(reports) > 1
        for report in reports:
            _render_board_report(console, report, cfg, selected_fold, multi_board=multi)
        _render_summary_banner(console, reports, cfg)
    return 0


def _run_all_boards(
    engine: DrcEngine,
    board_paths: list[Path],
    opts: _DrcCliOptions,
    console: _DrcConsole | None,
) -> list[DrcReport] | None:
    reports: list[DrcReport] = []
    for path in board_paths:
        try:
            reports.append(_run_single_board(engine, path, opts, console))
        except Exception as exc:
            print(f"error: {path}: {exc}", file=sys.stderr)
            return None
    return reports


def _resolve_board_paths(file_arg: str | None) -> list[Path] | None:
    try:
        board_paths = _collect_board_paths(_discover_inputs(file_arg, Path.cwd()))
    except Exception as exc:
        print(f"error: {exc}", file=sys.stderr)
        return None
    if not board_paths:
        print("error: No .PcbDoc found to check", file=sys.stderr)
        return None
    return board_paths


def cmd_drc(args: argparse.Namespace) -> int:
    """Execute the `drc` command."""
    engine = DrcEngine.with_defaults()
    registered = engine.registered_rule_kinds()
    opts = _parse_drc_cli_options(args, registered)
    if opts is None:
        return 2
    if opts.list_rules:
        return _run_list_rules(engine, getattr(args, "file", None), opts)

    board_paths = _resolve_board_paths(getattr(args, "file", None))
    if board_paths is None:
        return 1

    console = (
        None
        if opts.emit_json
        else _DrcConsole(no_color=opts.no_color, log_level=opts.log_level)
    )
    if console is not None:
        _render_header(console, board_paths, len(registered), opts.to_render_config())

    reports = _run_all_boards(engine, board_paths, opts, console)
    if reports is None or _emit_drc_outputs(reports, opts, console) != 0:
        return 1
    total = sum(r.active_violation_count for r in reports)
    return 1 if (total > 0 and not opts.no_fail) else 0
