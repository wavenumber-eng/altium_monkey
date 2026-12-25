"""Shared CruncherUI colored terminal rendering for `acr drc`."""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
import logging
from pathlib import Path

from altium_monkey.altium_pcb_enums import ViaTimingMode
from altium_monkey.drc import DrcReport, DrcRuleSummary, DrcViolation
from colorama import Fore, Style

from ._cruncher_console import CruncherUI


@dataclass(frozen=True)
class _DrcRenderConfig:
    """Display options shared between `altium_cruncher_cmd_drc` and `_drc_console`."""

    selected_rules: tuple[str, ...] | None
    via_mode: ViaTimingMode
    repour: bool
    batch_options: bool
    strict_connections: bool
    max_violations: int | None
    tolerance_nm: float
    show_passed: bool
    show_waived: bool
    effective_limit: int | None
    output_path: Path | None


@dataclass(frozen=True)
class _BoardRuleDisplay:
    """Per-board rule counts displayed by `--list-rules`."""

    board_path: str
    enabled_built_in_rules: dict[str, int]
    unsupported_rule_kinds: list[str]


@dataclass(frozen=True)
class _SummaryTableRow:
    """Prepared row for the colored DRC rule summary table."""

    rule_kind: str
    rule_name: str
    active: str
    waived: str
    status: str
    active_count: int
    waived_count: int


class _DrcConsole:
    """Verbosity-gated wrapper around `CruncherUI` matching Rust `CruncherUi`."""

    def __init__(self, *, no_color: bool, log_level: int) -> None:
        self._ui = CruncherUI(no_color=no_color)
        self._log_level = log_level

    @property
    def is_quiet(self) -> bool:
        return self._log_level >= logging.WARNING

    def paint(self, text: str, *codes: str) -> str:
        return self._ui.paint(text, *codes)

    def write_line(self, line: str = "") -> None:
        self._ui.write_line(line)

    def blank(self) -> None:
        self._ui.blank()

    def header(
        self, title: str, subject: str, rows: Sequence[tuple[str, str]]
    ) -> None:
        if self.is_quiet:
            return
        self._ui.header(title, subject, rows=rows)

    def section(self, title: str, detail: str = "") -> None:
        if self.is_quiet:
            return
        self._ui.section(title, detail)

    @contextmanager
    def spinner(self, message: str) -> Iterator[None]:
        if self.is_quiet:
            yield
            return
        with self._ui.spinner(message, log_when_plain=False):
            yield

    def step_ok(self, label: str, *, detail: str = "", target: str = "") -> None:
        if self.is_quiet:
            return
        self._ui.step_ok(label, detail, target=target)

    def step_info(self, label: str, detail: str = "") -> None:
        if self.is_quiet:
            return
        self._ui.step_info(label, detail)

    def step_warn(self, label: str, detail: str = "") -> None:
        if self._log_level > logging.WARNING:
            return
        self._ui.step_warn(label, detail)

    def table(
        self,
        headers: Sequence[str],
        rows: Sequence[Sequence[str]],
        *,
        right_align: Sequence[int] = (),
    ) -> None:
        if self.is_quiet:
            return
        self._ui.table(headers, rows, right_align=right_align)

    def summary_banner(
        self,
        title: str,
        status: str,
        *,
        ok: bool,
        kv_rows: Sequence[tuple[str, str]],
    ) -> None:
        if self.is_quiet and ok:
            return
        self._ui.summary_banner(title, status, ok=ok, kv_rows=kv_rows)


def _summary_was_evaluated(
    summary: DrcRuleSummary,
    report: DrcReport,
    selected_fold: frozenset[str] | None,
    batch_options: bool,
) -> bool:
    if not summary.enabled:
        return False
    if selected_fold is not None and summary.rule_kind.casefold() not in selected_fold:
        return False
    if (
        batch_options
        and report.board_drc_options is not None
        and not report.board_drc_options.allows_batch_rule_kind(summary.rule_kind)
    ):
        return False
    return True


def _has_evaluated_unrouted_rule(
    report: DrcReport,
    selected_fold: frozenset[str] | None,
    batch_options: bool,
) -> bool:
    return any(
        s.rule_kind.casefold() == "unroutednet"
        and _summary_was_evaluated(s, report, selected_fold, batch_options)
        for s in report.rule_summaries
    )


def _summary_row_state(
    summary: DrcRuleSummary,
    report: DrcReport,
    cfg: _DrcRenderConfig,
    selected_fold: frozenset[str] | None,
) -> str | None:
    if summary.violation_count > 0:
        return "FAIL"
    if summary.waived_count > 0:
        return "WAIVED" if cfg.show_waived else None
    if cfg.show_passed and _summary_was_evaluated(
        summary, report, selected_fold, cfg.batch_options
    ):
        return "PASS"
    return None


def _active_option_badges(cfg: _DrcRenderConfig) -> list[str]:
    tags: list[str] = []
    if cfg.repour:
        tags.append("repour")
    if cfg.batch_options:
        tags.append("batch-options")
    if cfg.strict_connections:
        tags.append("strict-connections")
    if cfg.via_mode == ViaTimingMode.TRUE_Z:
        tags.append("via-mode=true-z")
    if cfg.max_violations is not None:
        tags.append(f"max-violations={cfg.max_violations}")
    if abs(cfg.tolerance_nm - 100.0) > 1e-12:
        tol = cfg.tolerance_nm
        if abs(tol - round(tol)) <= 1e-9 and abs(tol) < 1e15:
            tags.append(f"tolerance-nm={int(round(tol))}")
        else:
            tags.append(f"tolerance-nm={tol:g}")
    return tags


def _render_header(
    console: _DrcConsole,
    board_paths: Sequence[Path],
    registered_count: int,
    cfg: _DrcRenderConfig,
) -> None:
    single = len(board_paths) == 1
    subject = board_paths[0].name if single else f"{len(board_paths)} boards"
    board_val = str(board_paths[0]) if single else f"{len(board_paths)} boards"
    rules_val = (
        ", ".join(cfg.selected_rules)
        if cfg.selected_rules is not None
        else f"{registered_count} built-in rules"
    )
    rows: list[tuple[str, str]] = [
        ("Board" if single else "Boards", board_val),
        ("Rules", rules_val),
    ]
    option_tags = _active_option_badges(cfg)
    if option_tags:
        rows.append(("Options", ", ".join(option_tags)))
    if cfg.output_path is not None:
        rows.append(("Output", str(cfg.output_path)))
    console.header("DRC", subject, rows)


def _status_codes(status: str) -> tuple[str, ...]:
    if status == "FAIL":
        return (Fore.RED, Style.BRIGHT)
    if status == "WAIVED":
        return (Fore.YELLOW,)
    return (Fore.GREEN,)


def _collect_summary_rows(
    report: DrcReport,
    cfg: _DrcRenderConfig,
    selected_fold: frozenset[str] | None,
) -> list[_SummaryTableRow]:
    rows: list[_SummaryTableRow] = []
    for summary in report.rule_summaries:
        state = _summary_row_state(summary, report, cfg, selected_fold)
        if state is None:
            continue
        rows.append(
            _SummaryTableRow(
                rule_kind=summary.rule_kind,
                rule_name=summary.rule_name,
                active=str(summary.violation_count),
                waived=str(summary.waived_count),
                status=state,
                active_count=summary.violation_count,
                waived_count=summary.waived_count,
            )
        )
    return rows


def _render_summary_table(
    console: _DrcConsole,
    report: DrcReport,
    cfg: _DrcRenderConfig,
    selected_fold: frozenset[str] | None,
) -> None:
    if console.is_quiet:
        return
    rows = _collect_summary_rows(report, cfg, selected_fold)
    if not rows:
        console.step_ok(
            "All evaluated rules clean",
            detail=f"{report.coverage.rules_evaluated} rules evaluated",
        )
        return
    headers = ("Rule Kind", "Rule Name", "Active", "Waived", "Status")
    widths = [len(h) for h in headers]
    for r in rows:
        widths[0] = max(widths[0], len(r.rule_kind))
        widths[1] = max(widths[1], len(r.rule_name))
        widths[2] = max(widths[2], len(r.active))
        widths[3] = max(widths[3], len(r.waived))
        widths[4] = max(widths[4], len(r.status))
    hdr = "  ".join(
        [
            headers[0].ljust(widths[0]),
            headers[1].ljust(widths[1]),
            headers[2].rjust(widths[2]),
            headers[3].rjust(widths[3]),
            headers[4].ljust(widths[4]),
        ]
    )
    rule = "  ".join("-" * w for w in widths)
    console.blank()
    console.write_line(f"  {console.paint(hdr, Style.DIM)}")
    console.write_line(f"  {console.paint(rule, Style.DIM)}")
    for r in rows:
        active_pad = r.active.rjust(widths[2])
        waived_pad = r.waived.rjust(widths[3])
        status_pad = r.status.ljust(widths[4])
        active_p = (
            console.paint(active_pad, Fore.RED, Style.BRIGHT)
            if r.active_count > 0
            else console.paint(active_pad, Style.DIM)
        )
        waived_p = (
            console.paint(waived_pad, Fore.YELLOW)
            if r.waived_count > 0
            else console.paint(waived_pad, Style.DIM)
        )
        status_p = console.paint(status_pad, *_status_codes(r.status))
        console.write_line(
            f"  {r.rule_kind.ljust(widths[0])}  {r.rule_name.ljust(widths[1])}  "
            f"{active_p}  {waived_p}  {status_p}"
        )


def _violation_badge_and_codes(violation: DrcViolation) -> tuple[str, tuple[str, ...]]:
    if violation.waived:
        return ("WAIVED", (Fore.CYAN, Style.DIM))
    if violation.severity == "error":
        return ("ERR", (Fore.RED, Style.BRIGHT))
    if violation.severity == "warning":
        return ("WRN", (Fore.YELLOW,))
    return ("INF", (Fore.CYAN,))


def _render_violations(
    console: _DrcConsole, report: DrcReport, cfg: _DrcRenderConfig
) -> None:
    if console.is_quiet:
        return
    visible = [v for v in report.violations if cfg.show_waived or not v.waived]
    if not visible:
        return
    cap = cfg.effective_limit if cfg.effective_limit is not None else len(visible)
    shown = visible[:cap]
    detail = (
        f"showing {len(shown)} of {len(visible)}"
        if len(visible) > len(shown)
        else f"{len(visible)} total"
    )
    console.section("Violations", detail)
    for idx, v in enumerate(shown, start=1):
        badge, codes = _violation_badge_and_codes(v)
        layer = v.layer or "-"
        p_badge = console.paint(f"[{badge}]", *codes)
        p_kind = console.paint(f"[{v.rule_kind}]", Fore.CYAN)
        p_layer = console.paint(f"({layer})", Style.DIM)
        console.write_line(f"  {idx:3d}. {p_badge} {p_kind} {p_layer} {v.message}")
    if len(visible) > len(shown):
        remaining = len(visible) - len(shown)
        hint = (
            f"... and {remaining} more violation(s) "
            "(pass --all, --limit N, or --json / -o FILE)"
        )
        console.write_line(f"  {console.paint(hint, Style.DIM)}")


def _render_notes(
    console: _DrcConsole,
    report: DrcReport,
    cfg: _DrcRenderConfig,
    selected_fold: frozenset[str] | None,
) -> None:
    if report.truncated:
        console.step_warn(
            "Truncated:", "evaluation stopped at --max-violations limit"
        )
    if report.coverage.unsupported_rule_kinds:
        skipped = ", ".join(report.coverage.unsupported_rule_kinds)
        console.step_info("Not built-in (skipped):", skipped)
    if report.coverage.rules_passed_over > 0:
        console.step_warn(
            "Passed over:",
            f"{report.coverage.rules_passed_over} rule evaluation(s) with unresolved scopes",
        )
    if cfg.strict_connections and not _has_evaluated_unrouted_rule(
        report, selected_fold, cfg.batch_options
    ):
        console.step_warn(
            "Strict connections:",
            "no enabled UnRoutedNet rule evaluated on this board",
        )


def _render_board_report(
    console: _DrcConsole,
    report: DrcReport,
    cfg: _DrcRenderConfig,
    selected_fold: frozenset[str] | None,
    *,
    multi_board: bool,
) -> None:
    if multi_board:
        name = Path(report.board_path).name if report.board_path else "<board>"
        detail = (
            f"{report.active_violation_count} active, "
            f"{report.waived_violation_count} waived, "
            f"{report.coverage.rules_evaluated} rules, "
            f"{report.elapsed_ms} ms"
        )
        console.section(name, detail)
    _render_summary_table(console, report, cfg, selected_fold)
    _render_violations(console, report, cfg)
    _render_notes(console, report, cfg, selected_fold)


def _render_summary_banner(
    console: _DrcConsole,
    reports: Sequence[DrcReport],
    cfg: _DrcRenderConfig,
) -> None:
    if cfg.output_path is not None:
        console.step_ok("Wrote JSON report", target=str(cfg.output_path))
    total_active = sum(r.active_violation_count for r in reports)
    total_waived = sum(r.waived_violation_count for r in reports)
    total_evaluated = sum(r.coverage.rules_evaluated for r in reports)
    total_ms = sum(r.elapsed_ms for r in reports)
    ok = total_active == 0
    kv_rows: list[tuple[str, str]] = []
    if len(reports) > 1:
        kv_rows.append(("Boards", str(len(reports))))
    kv_rows.append(("Active", str(total_active)))
    if total_waived > 0 or cfg.show_waived:
        kv_rows.append(("Waived", str(total_waived)))
    kv_rows.append(("Evaluated", f"{total_evaluated} rules"))
    kv_rows.append(("Elapsed", f"{total_ms} ms"))
    console.summary_banner("DRC", "PASS" if ok else "FAIL", ok=ok, kv_rows=kv_rows)


def _render_list_rules(
    console: _DrcConsole,
    built_ins: Sequence[str],
    boards: Sequence[_BoardRuleDisplay] | None,
    output_path: Path | None,
) -> None:
    console.header("DRC Rules", f"{len(built_ins)} built-in", ())
    rows = [[str(idx), kind] for idx, kind in enumerate(built_ins, start=1)]
    if not console.is_quiet:
        console.blank()
    console.table(("#", "Rule Kind"), rows, right_align=(0,))
    for board in boards or ():
        console.section("Board Rules", board.board_path)
        if not board.enabled_built_in_rules:
            console.step_info("No enabled built-in rules on this board")
        else:
            b_rows = [
                [kind, str(count)]
                for kind, count in board.enabled_built_in_rules.items()
            ]
            console.table(("Rule Kind", "Enabled"), b_rows, right_align=(1,))
        if board.unsupported_rule_kinds:
            console.step_info(
                "Not built-in (skipped):", ", ".join(board.unsupported_rule_kinds)
            )
    if output_path is not None:
        console.step_ok("Wrote JSON report", target=str(output_path))
