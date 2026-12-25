"""Root CLI parsing, logging and dispatch.

Command modules own their arguments and output policies. Registration order is
explicit in cli_commands.py; handlers translate Namespace values into workflows.
"""

from __future__ import annotations

import argparse
import logging
import os
import re
import sys
from pathlib import Path
from typing import TYPE_CHECKING, NoReturn, cast

if TYPE_CHECKING:
    from _typeshed import SupportsWrite

# Support direct script execution: `python -m altium_cruncher`.
if __package__ in {None, ""}:
    this_dir = Path(__file__).resolve().parent
    if sys.path and Path(sys.path[0]).resolve() == this_dir:
        sys.path.pop(0)
    sys.path.insert(0, str(this_dir.parent))

from colorama import Fore, Style, just_fix_windows_console

from altium_cruncher.logging_utils import setup_cli_logging
from altium_cruncher._version import cli_version_report, cli_version_text

from altium_cruncher.cli_commands import register_commands

LOG_LEVEL_BY_NAME = {
    "debug": logging.DEBUG,
    "info": logging.INFO,
    "warning": logging.WARNING,
    "error": logging.ERROR,
    "critical": logging.CRITICAL,
}


def _help_color_enabled(stream: object | None = None) -> bool:
    """Return whether help text should include ANSI color escapes."""
    if os.environ.get("NO_COLOR") is not None or os.environ.get("TERM") == "dumb":
        return False
    output_stream = sys.stdout if stream is None else stream
    isatty = getattr(output_stream, "isatty", None)
    tty = bool(callable(isatty) and isatty())
    if os.environ.get("FORCE_COLOR"):
        if tty:
            just_fix_windows_console()
        return True
    if tty:
        just_fix_windows_console()
    return tty


def _color_help_sections(help_text: str) -> str:
    """Color top-level argparse section headings cyan bold."""
    heading_pattern = re.compile(
        r"^(usage:|positional arguments:|options:)", re.MULTILINE
    )
    return heading_pattern.sub(
        lambda m: f"{Style.BRIGHT}{Fore.CYAN}{m.group(1)}{Style.RESET_ALL}",
        help_text,
    )


def _color_command_names_in_help(help_text: str, command_names: tuple[str, ...]) -> str:
    """Color command names (including aliased entries) and section headers in help."""
    styled = _color_help_sections(help_text)
    if not command_names:
        return styled
    ordered = sorted(command_names, key=len, reverse=True)
    command_pattern = "|".join(re.escape(command) for command in ordered)
    line_pattern = re.compile(
        rf"^(?P<indent>\s{{4}})(?P<command>{command_pattern})"
        r"(?P<aliases> \([^)]+\))?(?P<rest>(?:\s{2,}.*)?)$",
        re.MULTILINE,
    )

    def replace(match: re.Match[str]) -> str:
        command = match.group("command")
        aliases = match.group("aliases") or ""
        cmd_color = f"{Style.BRIGHT}{Fore.YELLOW}"
        alias_part = f"{Style.DIM}{aliases}{Style.RESET_ALL}" if aliases else ""
        return (
            f"{match.group('indent')}{cmd_color}{command}{Style.RESET_ALL}"
            f"{alias_part}{match.group('rest')}"
        )

    return line_pattern.sub(replace, styled)


def _format_parser_error_line(prog: str, message: str, *, color: bool) -> str:
    """Format the argparse error line, optionally with terminal color."""
    error_text = f"{prog}: error: {message}"
    if color:
        error_text = f"{Style.BRIGHT}{Fore.RED}{error_text}{Style.RESET_ALL}"
    return f"{error_text}\n"


class CruncherArgumentParser(argparse.ArgumentParser):
    """Argument parser that prints the package version in help output."""

    command_names_for_help_color: tuple[str, ...] = ()

    def format_help(self, *, color_stream: object | None = None) -> str:
        """Return help text with a visible version line at the top."""
        if hasattr(self, "color"):
            setattr(self, "color", False)
        help_text = super().format_help().rstrip()
        if _help_color_enabled(color_stream):
            help_text = _color_command_names_in_help(
                help_text,
                self.command_names_for_help_color,
            )
        return f"{cli_version_text()}\n\n{help_text}\n"

    def print_help(self, file: SupportsWrite[str] | None = None) -> None:
        if file is None:
            file = sys.stdout
        self._print_message(self.format_help(color_stream=file), file)

    def error(self, message: str) -> NoReturn:
        """Print parser errors with red highlighting on interactive terminals."""
        use_color = _help_color_enabled(sys.stderr)
        is_subcommand_choice = (
            "invalid choice:" in message
            and bool(self.command_names_for_help_color)
            and not message.startswith("argument -")
        )
        if is_subcommand_choice:
            concise_message = re.sub(r"\s*\(choose from .*\)$", "", message)
            sys.stderr.write(self.format_help(color_stream=sys.stderr))
            sys.stderr.write("\n")
            self.exit(
                2,
                _format_parser_error_line(
                    self.prog,
                    concise_message,
                    color=use_color,
                ),
            )
        self.print_usage(sys.stderr)
        self.exit(
            2,
            _format_parser_error_line(
                self.prog,
                message,
                color=use_color,
            ),
        )


class VersionReportAction(argparse.Action):
    """Print the full version report without argparse whitespace normalization."""

    def __call__(
        self,
        parser: argparse.ArgumentParser,
        namespace: argparse.Namespace,
        values: str | list[str] | None,
        option_string: str | None = None,
    ) -> None:
        del namespace, values, option_string
        print(cli_version_report())
        parser.exit(0)


def _configure_root_help_color(
    parser: CruncherArgumentParser,
    subparsers: argparse._SubParsersAction,
) -> None:
    """Attach root command names used for colorized terminal help."""
    parser.command_names_for_help_color = tuple(
        str(command) for command in subparsers.choices
    )
    _configure_nested_help_color(parser)


def _configure_nested_help_color(parser: argparse.ArgumentParser) -> None:
    """Attach nested subcommand names used for colorized terminal help."""
    for action in parser._actions:
        if not isinstance(action, argparse._SubParsersAction):
            continue
        command_names = tuple(str(command) for command in action.choices)
        if isinstance(parser, CruncherArgumentParser):
            parser.command_names_for_help_color = command_names
        for child_parser in action.choices.values():
            _configure_nested_help_color(child_parser)


def _cmd_version(_args: argparse.Namespace) -> int:
    print(cli_version_report())
    return 0


def _cli_log_level(args: argparse.Namespace) -> int:
    """Return the requested root CLI logging threshold."""
    if bool(getattr(args, "quiet", False)):
        return logging.WARNING
    if bool(getattr(args, "verbose", False)):
        return logging.DEBUG
    log_level = getattr(args, "log_level", None)
    if log_level:
        return LOG_LEVEL_BY_NAME[str(log_level)]
    return logging.INFO


def build_parser() -> CruncherArgumentParser:
    """Build the complete public command tree without executing a workflow."""
    parser = CruncherArgumentParser(
        prog="altium-cruncher",
        description="High-level CLI for Altium file operations",
        epilog="Run `altium-cruncher <command> --help` for command-specific options.",
    )
    parser.add_argument(
        "--version",
        nargs=0,
        action=VersionReportAction,
        help="Print version information and exit",
    )
    logging_group = parser.add_mutually_exclusive_group()
    logging_group.add_argument(
        "--quiet",
        action="store_true",
        help="Only print warnings and errors from command logging",
    )
    logging_group.add_argument(
        "--verbose",
        action="store_true",
        help="Print debug-level command and parser logging",
    )
    logging_group.add_argument(
        "--log-level",
        choices=tuple(LOG_LEVEL_BY_NAME),
        help="Set command logging level explicitly",
    )
    subparsers = parser.add_subparsers(
        dest="command",
        help="Available commands",
        metavar="<command>",
        parser_class=CruncherArgumentParser,
    )
    command_subparsers = cast(
        "argparse._SubParsersAction[argparse.ArgumentParser]",
        subparsers,
    )

    register_commands(command_subparsers)

    version_parser = subparsers.add_parser("version", help="Print version information")
    version_parser.set_defaults(handler=_cmd_version)
    _configure_root_help_color(parser, subparsers)

    return parser


def main() -> None:
    """Main entry point for the altium-cruncher CLI tool."""
    parser = build_parser()
    args, unknown_args = parser.parse_known_args()
    if unknown_args:
        parser.error(f"unrecognized arguments: {' '.join(unknown_args)}")

    log_level = _cli_log_level(args)
    setup_cli_logging(
        log_level,
        stream=sys.stderr
        if args.command
        in {
            "compile",
            "design",
            "design-review",
            "dr",
            "drc",
            "sch-svg",
            "pcb-svg",
            "pcb-layer-step",
            "step",
            "glb",
            "timing",
            "toon",
            "jlc",
            "odbpp",
            "vdoc",
            "virtual-doc",
            "virtual_doc",
        }
        else None,
    )
    if args.command in {"toon", "pcb-layer-step"} and log_level == logging.INFO:
        # CruncherUI commands render user-facing progress on stderr while
        # retaining structured INFO log records for unit/caplog tests.
        _suppressed = (
            {
                "altium_cruncher.altium_cruncher_cmd_toon",
                "altium_cruncher.pcb_illustration_workflow",
            }
            if args.command == "toon"
            else {
                "altium_cruncher.altium_cruncher_cmd_pcb_layer_step",
                "altium_cruncher.altium_cruncher_pcb_layer_step",
            }
        )

        class _CruncherUiLogFilter(logging.Filter):
            def filter(self, record: logging.LogRecord) -> bool:
                if record.levelno == logging.INFO and record.name in _suppressed:
                    return False
                return True

        for handler in logging.getLogger().handlers:
            handler.addFilter(_CruncherUiLogFilter())

    handler = getattr(args, "handler", None)
    if handler is None:
        parser.print_help()
        return
    sys.exit(handler(args))


if __name__ == "__main__":
    main()
