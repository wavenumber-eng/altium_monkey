"""CLI logging helpers for altium_cruncher."""

from __future__ import annotations

import logging
import os
import sys
from typing import TextIO

from colorama import Fore, Style
from colorama import init as colorama_init

_FORCE_ANSI = bool(
    os.environ.get("FORCE_COLOR")
    and os.environ.get("NO_COLOR") is None
    and os.environ.get("TERM") != "dumb"
)
colorama_init(strip=False if _FORCE_ANSI else None)


class ColoredFormatter(logging.Formatter):
    COLORS = {
        logging.DEBUG: Fore.CYAN,
        logging.INFO: "",
        logging.WARNING: Fore.YELLOW,
        logging.ERROR: Fore.RED,
        logging.CRITICAL: Fore.RED + Style.BRIGHT,
    }
    RESET = Style.RESET_ALL

    def format(self, record: logging.LogRecord) -> str:
        color = self.COLORS.get(record.levelno, "")
        message = super().format(record)
        return f"{color}{message}{self.RESET}" if color else message


def _configure_stream_encoding_errors(stream: object) -> None:
    reconfigure = getattr(stream, "reconfigure", None)
    if not callable(reconfigure):
        return
    try:
        reconfigure(errors="backslashreplace")
    except Exception:
        return


def setup_cli_logging(
    level: int = logging.INFO,
    force_flush: bool = False,
    *,
    stream: TextIO | None = None,
) -> None:
    output = sys.stdout if stream is None else stream
    _configure_stream_encoding_errors(output)
    _configure_stream_encoding_errors(sys.stdout)
    _configure_stream_encoding_errors(sys.__stdout__)

    handler = logging.StreamHandler(output)
    handler.setFormatter(ColoredFormatter("%(message)s"))
    handler.setLevel(level)

    if force_flush:
        original_emit = handler.emit

        def flushing_emit(record: logging.LogRecord) -> None:
            original_emit(record)
            output.flush()

        handler.emit = flushing_emit

    root = logging.getLogger()
    root.setLevel(level)
    root.handlers.clear()
    root.addHandler(handler)

    try:
        from altium_monkey.altium_installed_fonts import silence_fonttools_head_warnings
    except ImportError:
        return
    silence_fonttools_head_warnings()
