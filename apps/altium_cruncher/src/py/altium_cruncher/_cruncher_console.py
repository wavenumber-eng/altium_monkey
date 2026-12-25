"""Shared TTY-aware colored console progress, tables, and summaries for ``acr``.

All UI chrome goes strictly to ``stderr`` so ``stdout`` stays clean for
pipelines and tests. Interactive terminals get animated spinners and ANSI
styling via ``colorama``; non-TTY streams, ``NO_COLOR``, ``TERM=dumb``, and
``--no-color`` automatically degrade to plain text with no escape codes, no
carriage-return spinner frames, and no line-wrapping of file paths.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
import os
import sys
import threading

from colorama import Fore, Style, just_fix_windows_console


def should_use_color(
    *, no_color: bool = False, stream: object | None = None
) -> bool:
    """Return True when the target stream (default: stderr) should emit ANSI colors."""
    if no_color or os.environ.get("NO_COLOR") is not None:
        return False
    if os.environ.get("TERM") == "dumb":
        return False
    if os.environ.get("FORCE_COLOR"):
        return True
    target = sys.stderr if stream is None else stream
    isatty = getattr(target, "isatty", None)
    return bool(callable(isatty) and isatty())


def _is_stderr_tty() -> bool:
    isatty = getattr(sys.stderr, "isatty", None)
    return bool(callable(isatty) and isatty())


def _supports_unicode() -> bool:
    encoding = (getattr(sys.stderr, "encoding", None) or "").lower()
    return "utf" in encoding


class _SpinnerHandle:
    """Handle yielded by :meth:`CruncherUI.spinner` allowing live message updates."""

    def __init__(self, initial: str) -> None:
        self._lock = threading.Lock()
        self._message = initial

    @property
    def message(self) -> str:
        with self._lock:
            return self._message

    def update(self, message: str) -> None:
        with self._lock:
            self._message = message


def _enable_windows_ansi_if_tty() -> None:
    if _is_stderr_tty():
        just_fix_windows_console()


def _is_interactive_tty(*, no_color: bool) -> bool:
    if no_color or os.environ.get("NO_COLOR") is not None:
        return False
    if os.environ.get("TERM") == "dumb":
        return False
    return _is_stderr_tty()


class CruncherUI:
    """Structured, colored stderr progress, table, and summary reporter for ``acr``."""

    def __init__(self, *, no_color: bool = False) -> None:
        self._color = should_use_color(no_color=no_color)
        if self._color:
            _enable_windows_ansi_if_tty()
        self._interactive = _is_interactive_tty(no_color=no_color)
        uni = _supports_unicode()
        self._init_glyphs(uni, uni and self._interactive)
        self._lock = threading.Lock()
        self._spinner_active = False

    def _init_glyphs(self, uni: bool, rich: bool) -> None:
        if uni:
            self._ok, self._warn, self._err, self._bullet = "✓", "⚠", "✗", "•"
            self._frames: tuple[str, ...] = (
                "⠋", "⠙", "⠹", "⠸", "⠼", "⠴", "⠦", "⠧", "⠇", "⠏",
            )
        else:
            self._ok, self._warn, self._err, self._bullet = "[ok]", "[warn]", "[err]", "-"
            self._frames = ("|", "/", "-", "\\")
        self._arrow = "→" if rich else "->"
        self._ellipsis = "…" if rich else "..."

    @property
    def interactive(self) -> bool:
        return self._interactive

    @property
    def color(self) -> bool:
        return self._color

    def paint(self, text: str, *codes: str) -> str:
        if not self._color or not codes:
            return text
        return f"{''.join(codes)}{text}{Style.RESET_ALL}"

    # Compatibility alias used by DesignReviewUI subclasses/callers.
    _paint = paint

    def write_line(self, line: str = "") -> None:
        with self._lock:
            if self._spinner_active:
                sys.stderr.write(f"\r\x1b[2K{line}\n")
            else:
                sys.stderr.write(f"{line}\n")
            sys.stderr.flush()

    _write_line = write_line

    def blank(self) -> None:
        self._write_line()

    def header(
        self,
        title: str,
        subject: str = "",
        *,
        rows: Sequence[tuple[str, str]] = (),
        auto_detected: str | None = None,
    ) -> None:
        self._write_line()
        painted_title = self._paint(title, Fore.CYAN, Style.BRIGHT)
        if subject:
            self._write_line(f"{painted_title}  {self._paint(subject, Style.BRIGHT)}")
        else:
            self._write_line(painted_title)
        labels = [label for label, _ in rows]
        if auto_detected:
            labels.append("Project")
        width = max((len(lbl) for lbl in labels), default=8)
        if auto_detected:
            lbl = self._paint("Project".ljust(width), Style.DIM)
            val = self._paint(auto_detected, Fore.CYAN)
            tag = self._paint("(auto-detected)", Style.DIM)
            self._write_line(f"  {lbl}  {val} {tag}")
        for label, value in rows:
            lbl = self._paint(label.ljust(width), Style.DIM)
            val = self._paint(value, Fore.CYAN)
            self._write_line(f"  {lbl}  {val}")

    def kv(
        self,
        label: str,
        value: str,
        *,
        label_width: int = 10,
        value_color: str = Fore.CYAN,
        suffix: str = "",
    ) -> None:
        padded = label.ljust(label_width)
        painted_val = self._paint(value, value_color) if value_color else value
        tail = f" {suffix}" if suffix else ""
        self._write_line(f"  {self._paint(padded, Style.DIM)} {painted_val}{tail}")

    def section(self, title: str, detail: str = "") -> None:
        self._write_line()
        head = self._paint(title, Fore.CYAN, Style.BRIGHT)
        if detail:
            self._write_line(f"{head}  {self._paint(detail, Style.DIM)}")
        else:
            self._write_line(head)

    @contextmanager
    def spinner(
        self, message: str, *, log_when_plain: bool = True
    ) -> Iterator[_SpinnerHandle]:
        """Show an animated TTY spinner, or an optional plain status line on non-TTY."""
        handle = _SpinnerHandle(message)
        if not self._interactive:
            if log_when_plain:
                self._write_line(f"  {message}")
            yield handle
            return

        stop_event = threading.Event()

        def _spin() -> None:
            idx = 0
            while not stop_event.is_set():
                frame = self._paint(self._frames[idx % len(self._frames)], Fore.CYAN)
                text = self._paint(handle.message, Fore.CYAN)
                with self._lock:
                    sys.stderr.write(f"\r\x1b[2K  {frame} {text}")
                    sys.stderr.flush()
                idx += 1
                stop_event.wait(0.08)

        worker = threading.Thread(target=_spin, daemon=True)
        with self._lock:
            self._spinner_active = True
        worker.start()
        try:
            yield handle
        finally:
            stop_event.set()
            worker.join(timeout=0.5)
            with self._lock:
                self._spinner_active = False
                sys.stderr.write("\r\x1b[2K")
                sys.stderr.flush()

    def step_ok(
        self,
        label: str,
        detail: str = "",
        *,
        elapsed_s: float | None = None,
        badge: str = "",
        badge_style: str = "yellow",
        target: str = "",
    ) -> None:
        parts = [
            f"  {self._paint(self._ok, Fore.GREEN)} {self._paint(label, Style.BRIGHT)}"
        ]
        if detail:
            parts.append(f" {self._paint(detail, Style.DIM)}")
        if target:
            arrow = self._paint(self._arrow, Style.DIM)
            parts.append(f"  {arrow} {self._paint(target, Fore.CYAN)}")
        if badge:
            color = Fore.RED if badge_style == "red" else Fore.YELLOW
            parts.append(f" {self._paint(f'({badge})', color)}")
        if elapsed_s is not None:
            parts.append(f" {self._paint(f'({elapsed_s:.1f}s)', Style.DIM)}")
        self._write_line("".join(parts))

    def step_info(self, label: str, detail: str = "") -> None:
        bullet = self._paint(self._bullet, Style.DIM)
        if detail:
            self._write_line(f"  {bullet} {label} {self._paint(detail, Style.DIM)}")
        else:
            self._write_line(f"  {bullet} {label}")

    def step_warn(self, label: str, detail: str = "") -> None:
        icon = self._paint(self._warn, Fore.YELLOW)
        lbl = self._paint(label, Fore.YELLOW)
        if label and detail:
            self._write_line(f"  {icon} {lbl} {detail}")
        elif label:
            self._write_line(f"  {icon} {lbl}")
        else:
            self._write_line(f"  {icon} {self._paint(detail, Fore.YELLOW)}")

    def step_err(self, label: str, detail: str = "") -> None:
        icon = self._paint(self._err, Fore.RED, Style.BRIGHT)
        lbl = self._paint(label, Fore.RED)
        if label and detail:
            self._write_line(f"  {icon} {lbl} {detail}")
        elif label:
            self._write_line(f"  {icon} {lbl}")
        else:
            self._write_line(f"  {icon} {self._paint(detail, Fore.RED)}")

    def _truncate(self, text: str, max_width: int) -> str:
        if max_width <= 0 or len(text) <= max_width:
            return text
        if max_width <= len(self._ellipsis):
            return text[:max_width]
        return text[: max_width - len(self._ellipsis)] + self._ellipsis

    def _format_table_rows(
        self,
        headers: Sequence[str],
        rows: Sequence[Sequence[str]],
        max_widths: Mapping[int, int] | None,
    ) -> tuple[list[int], list[list[str]]]:
        col_count = len(headers)
        widths = [len(h) for h in headers]
        formatted_rows: list[list[str]] = []
        for row in rows:
            cells: list[str] = []
            for idx in range(col_count):
                raw = str(row[idx]) if idx < len(row) else ""
                if max_widths and idx in max_widths:
                    raw = self._truncate(raw, max_widths[idx])
                cells.append(raw)
                widths[idx] = max(widths[idx], len(raw))
            formatted_rows.append(cells)
        return widths, formatted_rows

    def _pad_cell(self, text: str, width: int, right: bool) -> str:
        return text.rjust(width) if right else text.ljust(width)

    def table(
        self,
        headers: Sequence[str],
        rows: Sequence[Sequence[str]],
        *,
        right_align: Sequence[int] = (),
        col_colors: Mapping[int, str] | None = None,
        max_widths: Mapping[int, int] | None = None,
        indent: str = "  ",
    ) -> None:
        """Render a crisp, aligned table to stderr without ANSI alignment drift."""
        col_count = len(headers)
        if col_count == 0:
            return
        right_set = set(right_align)
        widths, formatted_rows = self._format_table_rows(headers, rows, max_widths)
        hdr_cells = [
            self._pad_cell(headers[i], widths[i], i in right_set) for i in range(col_count)
        ]
        rule_cells = ["-" * widths[i] for i in range(col_count)]
        self._write_line(f"{indent}{self._paint('  '.join(hdr_cells), Style.DIM)}")
        self._write_line(f"{indent}{self._paint('  '.join(rule_cells), Style.DIM)}")

        colors = col_colors or {}
        for cells in formatted_rows:
            styled = [
                self._paint(
                    self._pad_cell(cell, widths[i], i in right_set),
                    colors[i],
                )
                if colors.get(i)
                else self._pad_cell(cell, widths[i], i in right_set)
                for i, cell in enumerate(cells)
            ]
            self._write_line(f"{indent}{'  '.join(styled)}")

    def summary_banner(
        self,
        title: str,
        status: str = "complete",
        *,
        elapsed_s: float | None = None,
        ok: bool = True,
        kv_rows: Sequence[tuple[str, str]] = (),
        detail: str = "",
    ) -> None:
        self._write_line()
        if ok:
            banner_icon = self._paint(self._ok, Fore.GREEN, Style.BRIGHT)
            status_tag = self._paint(status, Fore.GREEN, Style.BRIGHT)
        else:
            banner_icon = self._paint(self._warn, Fore.YELLOW, Style.BRIGHT)
            status_tag = self._paint(status, Fore.YELLOW, Style.BRIGHT)
        parts = [f"{banner_icon} {self._paint(title, Style.BRIGHT)} {status_tag}"]
        if elapsed_s is not None:
            parts.append(f" {self._paint(f'in {elapsed_s:.1f}s', Style.DIM)}")
        if detail:
            parts.append(f" {self._paint(detail, Style.DIM)}")
        self._write_line("".join(parts))
        if kv_rows:
            width = max(len(k) for k, _ in kv_rows)
            for key, val in kv_rows:
                self.kv(key, val, label_width=width)


__all__ = ["CruncherUI", "should_use_color"]
