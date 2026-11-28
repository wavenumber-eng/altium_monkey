"""TTY-aware colored console progress and summary formatting for ``acr dr``.

Delegates core console primitives to :mod:`._cruncher_console` while keeping
``DesignReviewUI`` (and its ``header`` / ``summary`` contracts) 100% compatible
for ``design_review_bundle.py`` and ``altium_cruncher_cmd_vdoc.py``.
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

from colorama import Fore, Style

from ._cruncher_console import CruncherUI, should_use_color


class DesignReviewUI(CruncherUI):
    """Structured, colored stderr progress reporter for ``acr dr``."""

    def header(  # type: ignore[override]
        self,
        input_file: Path,
        output_dir: Path,
        *,
        auto_detected: str | None = None,
    ) -> None:
        self._write_line()
        title = self._paint("Design Review", Fore.CYAN, Style.BRIGHT)
        name = self._paint(input_file.name, Style.BRIGHT)
        self._write_line(f"{title}  {name}")
        if auto_detected:
            lbl = self._paint("Project", Style.DIM)
            val = self._paint(auto_detected, Fore.CYAN)
            tag = self._paint("(auto-detected)", Style.DIM)
            self._write_line(f"  {lbl}  {val} {tag}")
        else:
            lbl = self._paint("Input", Style.DIM)
            val = self._paint(str(input_file), Fore.CYAN)
            self._write_line(f"  {lbl}    {val}")
        out_lbl = self._paint("Output", Style.DIM)
        out_val = self._paint(str(output_dir), Fore.CYAN)
        self._write_line(f"  {out_lbl}   {out_val}")

    def summary(
        self,
        *,
        root_kind: str,
        status: str,
        elapsed_s: float,
        output_root: Path,
        manifest_path: str,
        written_pages: int,
        total_pages: int,
        total_errors: int,
        total_warnings: int,
        written_boards: int,
        total_boards: int,
        total_pcb_plots: int,
        issues: Sequence[str],
    ) -> None:
        self._write_line()
        if status == "complete":
            banner_icon = self._paint(self._ok, Fore.GREEN, Style.BRIGHT)
            status_tag = self._paint("complete", Fore.GREEN, Style.BRIGHT)
        else:
            banner_icon = self._paint(self._warn, Fore.YELLOW, Style.BRIGHT)
            status_tag = self._paint(status, Fore.YELLOW, Style.BRIGHT)

        self._write_line(
            f"{banner_icon} {self._paint('Design review', Style.BRIGHT)} ({root_kind}) "
            f"{status_tag} {self._paint(f'in {elapsed_s:.1f}s', Style.DIM)}"
        )
        for key, path_val in (
            ("Bundle    ", str(output_root)),
            ("Summary   ", str(output_root / "review_summary.json")),
            ("Manifest  ", str(output_root / manifest_path)),
            ("README    ", str(output_root / "README.md")),
        ):
            self._write_line(
                f"  {self._paint(key, Style.DIM)} {self._paint(path_val, Fore.CYAN)}"
            )

        diag_bits: list[str] = []
        if total_errors:
            diag_bits.append(self._paint(f"{total_errors} error(s)", Fore.RED))
        if total_warnings:
            diag_bits.append(self._paint(f"{total_warnings} warning(s)", Fore.YELLOW))
        diag_suffix = f" ({', '.join(diag_bits)})" if diag_bits else ""
        pages_val = self._paint(f"{written_pages}/{total_pages}", Style.BRIGHT)
        self._write_line(
            f"  {self._paint('Schematics', Style.DIM)} {pages_val} page(s) written{diag_suffix}"
        )
        if total_boards:
            boards_val = self._paint(f"{written_boards}/{total_boards}", Style.BRIGHT)
            plots_val = self._paint(str(total_pcb_plots), Style.BRIGHT)
            self._write_line(
                f"  {self._paint('Boards    ', Style.DIM)} {boards_val} board(s), {plots_val} PCB plot(s)"
            )
        if issues:
            self._write_line()
            for item in issues:
                self.step_warn("Notice:", item)


__all__ = ["CruncherUI", "DesignReviewUI", "should_use_color"]
