"""Export checked compilation data from one owned Design preparation."""

from __future__ import annotations

import argparse
import logging
from pathlib import Path
import sys

from altium_monkey import AltiumCompilation

from .file_publication import check_new_file, publish_new_file
from .project_discovery import discover_project

log = logging.getLogger(__name__)


def cmd_compile(args: argparse.Namespace) -> int:
    output = args.output
    if output is not None:
        try:
            check_new_file(output)
        except OSError as error:
            log.error("Compilation output: %s", error)
            return 1
    try:
        source = args.input_path
        if source is None:
            source = discover_project(Path.cwd())
            log.info("Auto-detected project: %s", source.relative_to(Path.cwd()))
        if source.suffix.casefold() not in {".schdoc", ".prjpcb", ".prjmbd"}:
            raise ValueError("compile accepts .SchDoc, .PrjPcb or .PrjMbd input")
    except (OSError, ValueError) as error:
        log.error("Compilation input: %s", error)
        return 2
    try:
        log.info("Compiling: %s", source)
        if source.suffix.casefold() == ".prjmbd":
            from altium_monkey.altium_system import AltiumSystem

            system = AltiumSystem.from_file(source)
            compilation = system.compilation
        else:
            compilation = AltiumCompilation.from_file(source)
        data = compilation.to_json() + b"\n"
        if output is None:
            sys.stdout.buffer.write(data)
            sys.stdout.buffer.flush()
        else:
            publish_new_file(output, data)
            log.info("Compilation: %s", output)
    except Exception as error:
        log.error(
            "Compilation failed: %s", error, exc_info=log.isEnabledFor(logging.DEBUG)
        )
        return 1
    return 0


def register_parser(subparsers: argparse._SubParsersAction) -> argparse.ArgumentParser:
    parser = subparsers.add_parser(
        "compile", help="Export checked Design or System compilation JSON"
    )
    parser.add_argument(
        "input_path",
        type=Path,
        nargs="?",
        metavar="INPUT",
        help="SchDoc, PrjPcb or PrjMbd; detect a project in cwd or immediate child folders when omitted",
    )
    parser.add_argument(
        "-o", "--output", type=Path, help="New JSON file; stdout when omitted"
    )
    parser.set_defaults(handler=cmd_compile)
    return parser
