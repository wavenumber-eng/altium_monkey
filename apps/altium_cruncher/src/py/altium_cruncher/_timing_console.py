"""Shared CruncherUI colored terminal rendering for `acr timing`."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from altium_monkey.altium_pcb_enums import VelocitySource, ViaTimingMode
from altium_monkey.timing import (
    ClassSkewSummary,
    DiffPairSkewSummary,
    SignalTimingEntry,
    TimingBoardInventory,
    TimingReport,
    ViaTransitionTiming,
)
from colorama import Fore, Style

from ._drc_console import _DrcConsole

_TimingConsole = _DrcConsole


@dataclass(frozen=True)
class _TimingRenderConfig:
    """Display options shared between `altium_cruncher_cmd_timing` and `_timing_console`."""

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
    effective_limit: int | None
    back_annotate_vias: bool
    output_path: Path | None


def _pad_left(text: str, width: int) -> str:
    return text + (" " * max(0, width - len(text)))


def _pad_right(text: str, width: int) -> str:
    return (" " * max(0, width - len(text))) + text


def _via_mode_label(mode: ViaTimingMode) -> str:
    if mode is ViaTimingMode.ALTIUM:
        return "altium"
    if mode is ViaTimingMode.COMPARE:
        return "compare"
    return "true-z"


def _format_mode_summary(cfg: _TimingRenderConfig) -> str:
    parts = [f"via={_via_mode_label(cfg.via_mode)}", f"vel={cfg.velocity_source.value}"]
    if cfg.list_mode:
        parts.append("list")
    if cfg.stubs_only:
        parts.append("stubs-only")
    if cfg.include_nets:
        parts.append("include-nets")
    if cfg.back_annotate_vias:
        parts.append("back-annotate-vias")
    return ", ".join(parts)


def _format_filter_summary(cfg: _TimingRenderConfig) -> str:
    parts: list[str] = []
    for label, items in (
        ("xsignal", cfg.xsignals),
        ("class", cfg.classes),
        ("net-class", cfg.net_classes),
        ("net", cfg.nets),
        ("diff-pair", cfg.diff_pairs),
    ):
        if items:
            parts.append(f"{label}={','.join(items)}")
    return "; ".join(parts)


def _render_header(
    console: _TimingConsole, board_paths: Sequence[Path], cfg: _TimingRenderConfig
) -> None:
    single = len(board_paths) == 1
    subject = board_paths[0].name if single else f"{len(board_paths)} boards"
    board_val = str(board_paths[0]) if single else f"{len(board_paths)} boards"
    rows: list[tuple[str, str]] = [
        ("Board" if single else "Boards", board_val),
        ("Mode", _format_mode_summary(cfg)),
    ]
    filter_val = _format_filter_summary(cfg)
    if filter_val:
        rows.append(("Filter", filter_val))
    if cfg.output_path is not None:
        rows.append(("Output", str(cfg.output_path)))
    console.header("Timing", subject, rows)


def _signal_sort_tuple(
    entry: SignalTimingEntry, mode: ViaTimingMode, sort_key: str
) -> tuple[float | str, str]:
    low = entry.name.lower()
    if sort_key == "name":
        return (low, entry.name)
    if sort_key == "delay":
        val = (
            entry.total_delay_altium_ps
            if mode is ViaTimingMode.ALTIUM
            else entry.total_delay_true_z_ps
        )
        return (-val, low)
    if sort_key == "length":
        val = (
            entry.total_length_altium_mm
            if mode is ViaTimingMode.ALTIUM
            else entry.total_length_true_z_mm
        )
        return (-val, low)
    if sort_key == "stub":
        return (-entry.max_stub_mm, low)
    return (-abs(entry.delta_delay_ps), low)


def _sort_signals(
    items: Sequence[SignalTimingEntry], mode: ViaTimingMode, sort_key: str | None
) -> list[SignalTimingEntry]:
    ordered = list(items)
    if sort_key is None:
        return ordered
    ordered.sort(key=lambda e: _signal_sort_tuple(e, mode, sort_key))
    return ordered


def _paint_stub(console: _TimingConsole, cell: str, stub_mm: float) -> str:
    if stub_mm >= 0.5:
        return console.paint(cell, Fore.RED, Style.BRIGHT)
    if stub_mm >= 0.25:
        return console.paint(cell, Fore.YELLOW)
    if stub_mm <= 1e-4:
        return console.paint(cell, Style.DIM)
    return cell


def _render_truncation_hint(console: _TimingConsole, shown: int, total: int) -> None:
    if console.is_quiet or total <= shown:
        return
    msg = f"  ... and {total - shown} more (pass --all, --limit N, or --json / -o FILE)"
    console.write_line(console.paint(msg, Style.DIM))


def _render_separator_rule(console: _TimingConsole, widths: Sequence[int]) -> None:
    rule = "  " + "  ".join("-" * w for w in widths)
    console.write_line(console.paint(rule, Style.DIM))


def _render_class_skew_table(
    console: _TimingConsole,
    title: str,
    classes: Sequence[ClassSkewSummary],
    mode: ViaTimingMode,
) -> None:
    if console.is_quiet or not classes:
        return
    console.section(title, f"{len(classes)} class(es)")
    rows: list[list[str]] = []
    for cls in classes:
        if mode is ViaTimingMode.ALTIUM:
            min_ps, max_ps, skew_ps = (
                cls.min_delay_altium_ps,
                cls.max_delay_altium_ps,
                cls.skew_altium_ps,
            )
        else:
            min_ps, max_ps, skew_ps = (
                cls.min_delay_true_z_ps,
                cls.max_delay_true_z_ps,
                cls.skew_true_z_ps,
            )
        rows.append(
            [
                cls.class_name,
                str(cls.member_count),
                f"{min_ps:.2f}",
                f"{max_ps:.2f}",
                f"{skew_ps:.2f}",
                f"{cls.length_delta_true_z_mm:.3f}",
            ]
        )
    console.table(
        ("Class", "Members", "Min (ps)", "Max (ps)", "Skew (ps)", "Delta L (mm)"),
        rows,
        right_align=(1, 2, 3, 4, 5),
    )


def _column_widths(headers: Sequence[str], rows: Sequence[Sequence[str]]) -> list[int]:
    widths = [len(h) for h in headers]
    for cells in rows:
        for idx, text in enumerate(cells):
            widths[idx] = max(widths[idx], len(text))
    return widths


def _format_header_row(
    headers: Sequence[str], widths: Sequence[int], right_cols: frozenset[int]
) -> str:
    return "  " + "  ".join(
        _pad_right(h, widths[i]) if i in right_cols else _pad_left(h, widths[i])
        for i, h in enumerate(headers)
    )


def _diff_pair_row(
    dp: DiffPairSkewSummary, mode: ViaTimingMode
) -> tuple[tuple[str, ...], bool]:
    if mode is ViaTimingMode.ALTIUM:
        p_ps, n_ps, skew_ps = (
            dp.positive_delay_altium_ps,
            dp.negative_delay_altium_ps,
            dp.skew_altium_ps,
        )
    else:
        p_ps, n_ps, skew_ps = (
            dp.positive_delay_true_z_ps,
            dp.negative_delay_true_z_ps,
            dp.skew_true_z_ps,
        )
    status = "OK" if dp.complete else "PARTIAL"
    return (
        (
            dp.pair_name,
            dp.positive_net,
            dp.negative_net,
            f"{p_ps:.2f}",
            f"{n_ps:.2f}",
            f"{skew_ps:.2f}",
            f"{dp.length_delta_true_z_mm:.3f}",
            status,
        ),
        dp.complete,
    )


def _render_diff_pair_table(
    console: _TimingConsole,
    pairs: Sequence[DiffPairSkewSummary],
    mode: ViaTimingMode,
) -> None:
    if console.is_quiet or not pairs:
        return
    console.section("Differential Pairs", f"{len(pairs)} pair(s)")
    headers = (
        "Pair",
        "P Net",
        "N Net",
        "P (ps)",
        "N (ps)",
        "Skew (ps)",
        "Delta L (mm)",
        "Status",
    )
    prepared = [_diff_pair_row(dp, mode) for dp in pairs]
    widths = _column_widths(headers, [cells for cells, _ in prepared])
    hdr = _format_header_row(headers, widths, frozenset({3, 4, 5, 6}))
    console.write_line(console.paint(hdr, Style.DIM))
    _render_separator_rule(console, widths)
    for cells, complete in prepared:
        st_color = Fore.GREEN if complete else Fore.YELLOW
        cols = [
            _pad_left(cells[0], widths[0]),
            _pad_left(cells[1], widths[1]),
            _pad_left(cells[2], widths[2]),
            _pad_right(cells[3], widths[3]),
            _pad_right(cells[4], widths[4]),
            _pad_right(cells[5], widths[5]),
            _pad_right(cells[6], widths[6]),
            console.paint(_pad_left(cells[7], widths[7]), st_color),
        ]
        console.write_line("  " + "  ".join(cols))


def _signal_row(
    entry: SignalTimingEntry, mode: ViaTimingMode
) -> tuple[tuple[str, ...], float, bool]:
    len_mm = (
        entry.total_length_altium_mm
        if mode is ViaTimingMode.ALTIUM
        else entry.total_length_true_z_mm
    )
    fqtr = (
        f"{entry.worst_stub_resonance_ghz:.1f}"
        if entry.worst_stub_resonance_ghz is not None
        else "-"
    )
    status = "OK" if entry.complete_route else "PARTIAL"
    return (
        (
            entry.name,
            f"{len_mm:.3f}",
            f"{entry.total_delay_true_z_ps:.2f}",
            f"{entry.total_delay_altium_ps:.2f}",
            f"{entry.delta_delay_ps:+.2f}",
            str(entry.via_count),
            f"{entry.max_stub_mm:.3f}",
            fqtr,
            status,
        ),
        entry.max_stub_mm,
        entry.complete_route,
    )


def _render_signal_table(
    console: _TimingConsole,
    title: str,
    items: Sequence[SignalTimingEntry],
    mode: ViaTimingMode,
    cfg: _TimingRenderConfig,
) -> None:
    if console.is_quiet or not items:
        return
    ordered = _sort_signals(items, mode, cfg.sort_key)
    cap = (
        len(ordered)
        if cfg.effective_limit is None
        else min(len(ordered), cfg.effective_limit)
    )
    visible = ordered[:cap]
    console.section(title, f"{len(items)} signal(s)")
    headers = (
        "Signal",
        "Len (mm)",
        "True-Z (ps)",
        "Altium (ps)",
        "Delta (ps)",
        "Vias",
        "Stub (mm)",
        "f_qtr (GHz)",
        "Status",
    )
    prepared = [_signal_row(entry, mode) for entry in visible]
    widths = _column_widths(headers, [cells for cells, _, _ in prepared])
    hdr = _format_header_row(headers, widths, frozenset({1, 2, 3, 4, 5, 6, 7}))
    console.write_line(console.paint(hdr, Style.DIM))
    _render_separator_rule(console, widths)
    for cells, max_stub, complete in prepared:
        st_color = Fore.GREEN if complete else Fore.YELLOW
        cols = [
            _pad_left(cells[0], widths[0]),
            _pad_right(cells[1], widths[1]),
            _pad_right(cells[2], widths[2]),
            _pad_right(cells[3], widths[3]),
            _pad_right(cells[4], widths[4]),
            _pad_right(cells[5], widths[5]),
            _paint_stub(console, _pad_right(cells[6], widths[6]), max_stub),
            _pad_right(cells[7], widths[7]),
            console.paint(_pad_left(cells[8], widths[8]), st_color),
        ]
        console.write_line("  " + "  ".join(cols))
    _render_truncation_hint(console, len(visible), len(ordered))


def _format_backdrill(barrel: ViaTransitionTiming) -> str:
    if barrel.backdrilled_top and barrel.backdrilled_bottom:
        return "top+bot"
    if barrel.backdrilled_top:
        return "top"
    if barrel.backdrilled_bottom:
        return "bot"
    return "-"


def _stub_row_status(barrel: ViaTransitionTiming) -> tuple[str, tuple[str, ...]]:
    if barrel.cut_conflict:
        return ("CONFLICT", (Fore.RED, Style.BRIGHT))
    if barrel.worst_stub_mm >= 0.5:
        return ("LONG", (Fore.YELLOW, Style.BRIGHT))
    return ("OK", (Fore.GREEN,))


def _stub_row(
    barrel: ViaTransitionTiming,
) -> tuple[tuple[str, ...], float, tuple[str, ...]]:
    status, codes = _stub_row_status(barrel)
    fqtr = (
        f"{barrel.stub_quarter_wave_ghz:.1f}"
        if barrel.stub_quarter_wave_ghz is not None
        else "-"
    )
    return (
        (
            f"{barrel.kind}[{barrel.record_index}]",
            barrel.net or "<no net>",
            f"{barrel.span_top_layer}..{barrel.span_bottom_layer}",
            f"{barrel.worst_stub_mm:.3f}",
            fqtr,
            _format_backdrill(barrel),
            status,
        ),
        barrel.worst_stub_mm,
        codes,
    )


def _render_stub_table(
    console: _TimingConsole, report: TimingReport, cfg: _TimingRenderConfig
) -> None:
    if console.is_quiet:
        return
    matching = sorted(
        (b for b in report.barrels if b.worst_stub_mm >= cfg.min_stub_mm),
        key=lambda b: (-b.worst_stub_mm, b.record_index),
    )
    if not matching:
        if cfg.stubs_only:
            console.step_info(
                "No via/PTH stubs above threshold:",
                f">= {cfg.min_stub_mm:.4f} mm ({len(report.barrels)} barrels inspected)",
            )
        return
    cap = (
        len(matching)
        if cfg.effective_limit is None
        else min(len(matching), cfg.effective_limit)
    )
    visible = matching[:cap]
    console.section(
        "Via / PTH Stubs",
        f"{len(matching)} of {len(report.barrels)} barrel(s) >= {cfg.min_stub_mm:.4f} mm",
    )
    headers = (
        "Barrel",
        "Net",
        "Span",
        "Stub (mm)",
        "f_qtr (GHz)",
        "Backdrill",
        "Status",
    )
    prepared = [_stub_row(b) for b in visible]
    widths = _column_widths(headers, [cells for cells, _, _ in prepared])
    hdr = _format_header_row(headers, widths, frozenset({3, 4}))
    console.write_line(console.paint(hdr, Style.DIM))
    _render_separator_rule(console, widths)
    for cells, stub_mm, codes in prepared:
        cols = [
            _pad_left(cells[0], widths[0]),
            _pad_left(cells[1], widths[1]),
            _pad_left(cells[2], widths[2]),
            _paint_stub(console, _pad_right(cells[3], widths[3]), stub_mm),
            _pad_right(cells[4], widths[4]),
            _pad_left(cells[5], widths[5]),
            console.paint(_pad_left(cells[6], widths[6]), *codes),
        ]
        console.write_line("  " + "  ".join(cols))
    _render_truncation_hint(console, len(visible), len(matching))


def _render_empty_signals_hint(
    console: _TimingConsole, cfg: _TimingRenderConfig
) -> None:
    if cfg.stubs_only:
        return
    has_sel = bool(
        cfg.xsignals or cfg.classes or cfg.net_classes or cfg.nets or cfg.diff_pairs
    )
    if has_sel:
        console.step_info(
            "No signals matched the active filter:",
            "pass --list to inspect available xSignals, classes, and differential pairs",
        )
    else:
        console.step_info(
            "No xSignals defined on this board:",
            "pass --include-nets, --net, --class, --diff-pair, or --list to inspect nets and classes",
        )


def _render_board_report(
    console: _TimingConsole,
    report: TimingReport,
    cfg: _TimingRenderConfig,
    *,
    multi_board: bool,
) -> None:
    if multi_board:
        name = Path(report.board).name if report.board else "board"
        detail = (
            f"thickness={report.board_thickness_mm:.3f} mm, "
            f"xSignals={report.xsignal_count}, nets={report.net_count}, "
            f"barrels={report.barrel_count}"
        )
        console.section(name, detail)
    for diag in report.diagnostics:
        console.step_warn("Diagnostic:", diag)
    _render_class_skew_table(
        console, "xSignal Classes", report.classes, report.via_mode
    )
    _render_class_skew_table(
        console, "Net Classes", report.net_classes, report.via_mode
    )
    _render_diff_pair_table(console, report.diff_pairs, report.via_mode)
    _render_signal_table(console, "xSignals", report.xsignals, report.via_mode, cfg)
    _render_signal_table(console, "Nets", report.nets, report.via_mode, cfg)
    if not report.xsignals and not report.nets:
        _render_empty_signals_hint(console, cfg)
    _render_stub_table(console, report, cfg)


def _render_summary_banner(
    console: _TimingConsole,
    reports: Sequence[TimingReport],
    *,
    back_annotated: tuple[int, str] | None,
    json_output: Path | None,
) -> None:
    if back_annotated is not None:
        console.step_ok(
            "Back-annotated vias",
            detail=f"{back_annotated[0]} via(s) updated",
            target=back_annotated[1],
        )
    elif json_output is not None:
        console.step_ok("Wrote JSON report", target=str(json_output))

    ok = all(r.stackup_complete for r in reports)
    total_xs = sum(r.xsignal_count for r in reports)
    total_nets = sum(r.net_count for r in reports)
    total_dp = sum(len(r.diff_pairs) for r in reports)
    total_barrels = sum(r.barrel_count for r in reports)
    max_stub = max(
        (b.worst_stub_mm for r in reports for b in r.barrels),
        default=0.0,
    )
    kv_rows: list[tuple[str, str]] = []
    if len(reports) > 1:
        kv_rows.append(("Boards", str(len(reports))))
    kv_rows.append(("xSignals", str(total_xs)))
    kv_rows.append(("Nets", str(total_nets)))
    if total_dp > 0:
        kv_rows.append(("Diff Pairs", str(total_dp)))
    kv_rows.append(("Stub Barrels", str(total_barrels)))
    kv_rows.append(("Max Stub", f"{max_stub:.3f} mm"))
    if back_annotated is not None:
        kv_rows.append(("Back-annotated", f"{back_annotated[0]} via(s)"))
    console.summary_banner("Timing", "COMPLETE", ok=ok, kv_rows=kv_rows)


def _render_inventory_one(
    console: _TimingConsole,
    inv: TimingBoardInventory,
    cfg: _TimingRenderConfig,
    *,
    multi: bool,
) -> None:
    if console.is_quiet:
        return
    if multi:
        name = Path(inv.board).name if inv.board else "board"
        detail = (
            f"nets={inv.net_count}, vias={inv.via_count}, "
            f"xSignals={len(inv.xsignals)}, net_classes={len(inv.net_classes)}, "
            f"diff_pairs={len(inv.diff_pairs)}"
        )
        console.section(name, detail)
    cap = cfg.effective_limit
    if inv.xsignal_classes:
        console.section("xSignal Classes", f"{len(inv.xsignal_classes)} class(es)")
        console.table(
            ("Class", "Members"),
            [[c.name, str(c.member_count)] for c in inv.xsignal_classes],
            right_align=(1,),
        )
    if inv.net_classes:
        console.section("Net Classes", f"{len(inv.net_classes)} class(es)")
        console.table(
            ("Net Class", "Members"),
            [[c.name, str(c.member_count)] for c in inv.net_classes],
            right_align=(1,),
        )
    if inv.diff_pairs:
        console.section("Differential Pairs", f"{len(inv.diff_pairs)} pair(s)")
        limit = len(inv.diff_pairs) if cap is None else min(len(inv.diff_pairs), cap)
        rows = [
            [d.name, d.positive_net, d.negative_net] for d in inv.diff_pairs[:limit]
        ]
        console.table(("Pair", "P Net", "N Net"), rows)
        _render_truncation_hint(console, len(rows), len(inv.diff_pairs))
    if inv.xsignals:
        console.section("xSignals", f"{len(inv.xsignals)} xSignal(s)")
        limit = len(inv.xsignals) if cap is None else min(len(inv.xsignals), cap)
        rows = [
            [x.name, str(x.pin_count), ", ".join(x.classes)]
            for x in inv.xsignals[:limit]
        ]
        console.table(("xSignal", "Pins", "Classes"), rows, right_align=(1,))
        _render_truncation_hint(console, len(rows), len(inv.xsignals))


def _render_inventory(
    console: _TimingConsole,
    inventories: Sequence[TimingBoardInventory],
    cfg: _TimingRenderConfig,
    json_output: Path | None,
) -> None:
    multi = len(inventories) > 1
    for inv in inventories:
        _render_inventory_one(console, inv, cfg, multi=multi)
    if json_output is not None:
        console.step_ok("Wrote JSON report", target=str(json_output))
    kv_rows = [
        ("Nets", str(sum(i.net_count for i in inventories))),
        ("Vias", str(sum(i.via_count for i in inventories))),
        ("xSignals", str(sum(len(i.xsignals) for i in inventories))),
        ("Net Classes", str(sum(len(i.net_classes) for i in inventories))),
        ("Diff Pairs", str(sum(len(i.diff_pairs) for i in inventories))),
    ]
    console.summary_banner("Timing", "LIST", ok=True, kv_rows=kv_rows)
