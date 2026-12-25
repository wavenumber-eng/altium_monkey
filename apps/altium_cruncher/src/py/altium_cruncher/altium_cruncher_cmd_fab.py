"""Write a board's fabrication outputs from the Fab view.

``altium-cruncher fab board.PcbDoc`` writes the Gerbers and NC drill files
into ``output/gerbers/`` with a JSON report beside them, through the board's
``Fab`` (``AltiumPcbDoc.fab``, its ``to_gerbers`` and ``to_nc_drill``), named
as Altium names them: copper, solder mask, paste and silkscreen, the
mechanical layers (``.GM<n>``), the keep-out (``.GKO``), the board profile
(``.GM``), the pad masters (``.GPT``, ``.GPB``), and each drill pair's drill
guide (``.GG<n>``) and drill drawing (``.GD<n>``). It never stops on a
board: each file is written with what the Fab view resolves, and what is
left out is reported with its code, message and source object.

The boards are found as Altium's output job finds them: the PcbDoc or PrjPcb
named, else the current directory's PrjPcbs, else its PcbDocs. A PcbDoc is
one board, with the PrjPcb that lists it (``altium_monkey.fab.find_board_project``);
a PrjPcb is each board it lists that exists, with that project.
"""

from __future__ import annotations

import argparse
import configparser
import json
import logging
import os
import re
import shutil
import sys
import time
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, cast

from colorama import Fore, Style, just_fix_windows_console
import msgspec

from altium_cruncher._cruncher_console import CruncherUI, _SpinnerHandle
from altium_cruncher.altium_cruncher_fab_config import (
    FAB_CONFIG_FILENAME,
    BakeToPcbdocSettings,
    FabConfigResolution,
    FabSettings,
    FontOverrides,
    FontSettings,
    GerberSettings,
    Ipc2581Settings,
    NcDrillSettings,
    OdbppSettings,
    OutputSettings,
    VirtualLayerSettings,
    build_virtual_layer_options,
    fab_config_path,
    resolve_fab_configs,
    write_fab_config_template,
)
from altium_cruncher.contracts.generated.fab_config import FabFontPolicy
from altium_cruncher.contracts.generated.fab_report import (
    FabDiagnostic,
    FabDrill,
    FabDrillFile,
    FabFontUse,
    FabInstalledFonts,
    FabLayer,
    FabOdbpp,
    FabOdbppFile,
    FabOmitted,
    FabReportA0,
)
from altium_cruncher.contracts.generated.public import decode_contract
from altium_cruncher.pcb_svg_model_cache import (
    PcbSvgModelCache,
    add_model_cache_arguments,
)
from altium_cruncher._version import __version__

if TYPE_CHECKING:
    from altium_monkey.altium_pcbdoc import AltiumPcbDoc
    from altium_monkey.fab import ContextOptions, Fab, FabFile, FabOutput, FabView
    from altium_monkey.fab.virtual import AssemblyHlrCache, HlrProjectedGeometry
    from altium_monkey.fab_view_contracts.generated import (
        FabDiagnostic as ViewDiagnostic,
    )
    from altium_monkey.fab_view_contracts.generated import FabFontUse as ViewFontUse
    from altium_monkey.fab_view_contracts.generated import FabLayer as ViewLayer

log = logging.getLogger(__name__)

GERBER_FOLDER = "gerbers"
IPC2581_FOLDER = "ipc2581"
ODBPP_FOLDER = "odbpp"
REPORT_SUFFIX = ".fab-report.json"
# The report's contract (src/tsp/altium_cruncher/outputs/fab-report.tsp).
REPORT_SCHEMA = "fab.report.a0"
DEFAULT_EXAMPLES = 3
# What .Application_BuildNumber draws in fab's files: the build of the
# application writing them, this Cruncher's version, where Altium draws its
# own build (AOD-068).
APPLICATION_BUILD = __version__

# Record collections a diagnostic's source object can come from.
_SOURCE_COLLECTIONS = (
    ("pads", "pad"),
    ("vias", "via"),
    ("tracks", "track"),
    ("arcs", "arc"),
    ("fills", "fill"),
    ("regions", "region"),
    ("shapebased_regions", "shapebased_region"),
    ("texts", "text"),
    ("polygons", "polygon"),
)
_MM_PER_MIL = 0.0254
# Records whose X/Y is their place; regions and fills store none.
_PLACED_COLLECTIONS = frozenset({"pad", "via", "track", "arc", "text"})
_LAYER_REF_REPR = re.compile(
    r"PcbLayerRef\([^()]*?token='([^']+)'(?:[^()]|\([^()]*\))*\)"
)
_MESSAGE_CHARS = 240
# The name the report gives the board profile's file (.GM), which no layer
# of the view's matrix names.
_PROFILE_LAYER = "Board profile"
# Why a mechanical file of the plot set the board does not enable is
# written.
NOT_ENABLED = "not enabled on the board"
NOT_ENABLED_WHY = (
    "Altium's Gerber export writes every other disabled mechanical layer of "
    "its plot set"
)
# This command's own Gerbers of a board, replaced on each run.
OUR_GERBER = re.compile(
    r"G(?:[TB][LOPS]\d*|KO|M\d*|P(?:\d+[TB]?|L?[TB])|[GD]\d+|CU|[DCLRA][TB]|AD[TB]|\d+)",
    re.IGNORECASE,
)
_PCBDOC_SUFFIX = ".pcbdoc"
_PRJPCB_SUFFIX = ".prjpcb"
# A PcbDoc a PrjPcb lists does not exist: it is not drawn.
PROJECT_BOARD_MISSING = "project_board_missing"
# A PrjPcb lists no PcbDoc: it draws no board.
PROJECT_LISTS_NO_BOARD = "project_lists_no_board"


@dataclass(frozen=True)
class _BoardInput:
    """One board to write: its file, the project it is drawn with and what
    finding that project reported (diagnostics of no file), the run's output
    moment, which ``.Print_Date`` and ``.Print_Time`` draw, and its resolved
    font & fab settings."""

    pcbdoc: Path
    project: Path | None
    diagnostics: tuple[FabDiagnostic, ...]
    moment: datetime
    fonts: FontSettings
    fab_settings: FabSettings | None = None
    repour_polygons: bool = False

    def resolved_settings(self) -> FabSettings:
        return (
            self.fab_settings
            if self.fab_settings is not None
            else FabSettings(self.fonts)
        )


_VIRTUAL_ROLES = frozenset(
    {
        "cutouts",
        "pin1",
        "diodes",
        "capacitors",
        "inductors",
        "resistors",
        "assembly_drawing",
        "pad_labels",
    }
)
_COL_EXT_MIN = 7
_COL_LAYER_MIN = 28
_COL_STATUS = 11


def _should_use_color(no_color: bool = False) -> bool:
    if no_color or os.environ.get("NO_COLOR") is not None:
        return False
    if os.environ.get("TERM") == "dumb":
        return False
    if os.environ.get("FORCE_COLOR"):
        return True
    isatty = getattr(sys.stdout, "isatty", None)
    return bool(callable(isatty) and isatty())


@dataclass(frozen=True, slots=True)
class _FabStyle:
    """TTY-aware ANSI styling and shared column widths for `fab` console output."""

    color: bool = False
    ext_w: int = _COL_EXT_MIN
    layer_w: int = _COL_LAYER_MIN

    def __post_init__(self) -> None:
        if self.color:
            just_fix_windows_console()

    def paint(self, text: str, *codes: str) -> str:
        if not self.color or not codes:
            return text
        return f"{''.join(codes)}{text}{Style.RESET_ALL}"

    def dim(self, text: str) -> str:
        return self.paint(text, Style.DIM)

    def header(self, text: str) -> str:
        return self.paint(text, Fore.CYAN, Style.BRIGHT)

    def path(self, text: str) -> str:
        return self.paint(text, Fore.CYAN)

    def geometer(self, text: str) -> str:
        return self.paint(text, Fore.MAGENTA)

    def warning(self, text: str) -> str:
        return self.paint(text, Fore.YELLOW)

    def error(self, text: str) -> str:
        return self.paint(text, Fore.RED, Style.BRIGHT)

    def ok_mark(self) -> str:
        encoding = (getattr(sys.stdout, "encoding", None) or "").lower()
        mark = "✓" if "utf" in encoding else "[ok]"
        return self.paint(mark, Fore.GREEN)

    def status(self, text: str) -> str:
        padded = f"{text:<{_COL_STATUS}}"
        if text == "written":
            return self.paint(padded, Fore.GREEN)
        if text == "empty":
            return self.paint(padded, Style.DIM)
        if text == "partial":
            return self.paint(padded, Fore.YELLOW)
        if text == "unavailable":
            return self.paint(padded, Fore.RED)
        return padded

    def ext(self, text: str, *, kind: str = "physical") -> str:
        padded = f"{text:<{self.ext_w}}"
        if kind == "virtual":
            return self.paint(padded, Fore.MAGENTA, Style.BRIGHT)
        if kind == "drill":
            return self.paint(padded, Fore.YELLOW, Style.BRIGHT)
        if kind in {"ipc2581", "odbpp"}:
            return self.paint(padded, Fore.BLUE, Style.BRIGHT)
        return self.paint(padded, Fore.CYAN)

    def layer_name(self, text: str, *, empty: bool = False) -> str:
        padded = f"{text:<{self.layer_w}}"
        return self.dim(padded) if empty else padded

    def table_header(self) -> tuple[str, str]:
        hdr = (
            f"  {'EXT':<{self.ext_w}}  {'LAYER':<{self.layer_w}}  "
            f"{'STATUS':<{_COL_STATUS}}  {'COUNT':>14}"
        )
        rule = (
            f"  {'-' * self.ext_w}  {'-' * self.layer_w}  "
            f"{'-' * _COL_STATUS}  {'-' * 14}"
        )
        return self.dim(hdr), self.dim(rule)


@dataclass
class _BoardReport:
    """What was written for one board and what is left out."""

    board: str
    gerber_folder: str
    project: str | None = None
    diagnostics: list[FabDiagnostic] = field(default_factory=list)
    seconds: float = 0.0
    error: str | None = None
    stages: dict[str, float] = field(default_factory=dict)
    layers: list[FabLayer] = field(default_factory=list)
    error_codes: dict[str, int] = field(default_factory=dict)
    warning_codes: dict[str, int] = field(default_factory=dict)
    drill: FabDrill | None = None
    odbpp: FabOdbpp | None = None
    omitted: list[FabOmitted] = field(default_factory=list)
    font_policy: FabFontPolicy = "altium"
    installed_fonts: FabInstalledFonts | None = None
    fonts: list[FabFontUse] = field(default_factory=list)
    font_diagnostics: list[FabDiagnostic] = field(default_factory=list)
    ipc2581_status: str | None = None

    def as_report(self) -> FabReportA0:
        """The report as its contract states it, checked against the schema."""

        report: FabReportA0 = {
            "schema": REPORT_SCHEMA,
            "board": self.board,
            "project": self.project,
            "diagnostics": self.diagnostics,
            "gerber_folder": self.gerber_folder,
            "seconds": self.seconds,
            "error": self.error,
            "stages": self.stages,
            "layers": self.layers,
            "error_codes": self.error_codes,
            "warning_codes": self.warning_codes,
            "drill": self.drill,
            "omitted": self.omitted,
            "font_policy": self.font_policy,
            "installed_fonts": self.installed_fonts,
            "fonts": self.fonts,
            "font_diagnostics": self.font_diagnostics,
        }
        if self.odbpp is not None:
            report["odbpp"] = self.odbpp
        return decode_contract("fab_report", report)


class _SourceLabels:
    """Names a diagnostic's source object as Altium shows it: the record, the
    component and pad designators, and its place from the board origin."""

    def __init__(self, document: object) -> None:
        self._document = document
        self._where: dict[int, tuple[str, int]] = {}
        for attribute, name in _SOURCE_COLLECTIONS:
            for index, item in enumerate(getattr(document, attribute, ()) or ()):
                self._where[id(item)] = (name, index)
        board = getattr(document, "board", None)
        self._origin = (
            float(getattr(board, "origin_x", 0.0) or 0.0),
            float(getattr(board, "origin_y", 0.0) or 0.0),
        )

    def label_ref(self, source: str | msgspec.UnsetType) -> str | None:
        """A record by the Fab view's id (``pad.12``), as ``label`` names it;
        the collection and index alone for a record this board does not
        list, a copy's id (``e0[1,0]/pad.12``) as it is, and None for no
        source."""

        if isinstance(source, msgspec.UnsetType):
            return None
        parsed = _record_ref(source)
        if parsed is None:
            return source
        collection, index = parsed
        attribute = next(
            (attr for attr, name in _SOURCE_COLLECTIONS if name == collection), None
        )
        records = getattr(self._document, attribute, None) if attribute else None
        if records is not None and 0 <= index < len(records):
            return self.label(records[index])
        return f"{collection} {index}"

    def label(self, source: object | None) -> str | None:
        if source is None:
            return None
        where = self._where.get(id(source))
        name = f"{where[0]} {where[1]}" if where else type(source).__name__
        placed = where is not None and where[0] in _PLACED_COLLECTIONS
        parts = [
            name,
            *self._designator(source),
            *(self._place(source) if placed else []),
        ]
        return " ".join(parts)

    def _designator(self, source: object) -> list[str]:
        pad = getattr(source, "designator", None)
        component = self._component(source)
        if component and pad:
            return [f"{component}-{pad}"]
        return [str(value) for value in (component or pad,) if value]

    def _component(self, source: object) -> str | None:
        index = getattr(source, "component_index", None)
        components = getattr(self._document, "components", ()) or ()
        if isinstance(index, int) and 0 <= index < len(components):
            return getattr(components[index], "designator", None) or None
        return None

    def _place(self, source: object) -> list[str]:
        x, y = getattr(source, "x_mils", None), getattr(source, "y_mils", None)
        if not isinstance(x, int | float) or not isinstance(y, int | float):
            return []
        mm_x = (x - self._origin[0]) * _MM_PER_MIL
        mm_y = (y - self._origin[1]) * _MM_PER_MIL
        return [f"at ({mm_x:.3f}, {mm_y:.3f}) mm"]


def _record_ref(record: str) -> tuple[str, int] | None:
    """A Fab view record id of the board's own (``pad.12``) as its
    collection and index; None for a copy's (``e0[1,0]/pad.12``)."""

    collection, _, number = record.rpartition(".")
    if "/" in record or not number.isdigit():
        return None
    return collection, int(number)


def _inputs(file: str | None, cwd: Path) -> list[Path]:
    """The PcbDoc or PrjPcb ``file`` names (from ``cwd``), or with none the
    current directory's PrjPcbs, else its PcbDocs, each by name. Raises
    ValueError for a missing or unsupported file, or a folder with neither."""

    if file is not None:
        named = (cwd / file).resolve()
        if not named.exists():
            raise ValueError(f"File not found: {named}")
        if named.suffix.lower() not in (_PCBDOC_SUFFIX, _PRJPCB_SUFFIX):
            raise ValueError(
                f"Unsupported file type {named.suffix}; use .PcbDoc or .PrjPcb"
            )
        return [named]
    found = _folder_files(cwd, _PRJPCB_SUFFIX) or _folder_files(cwd, _PCBDOC_SUFFIX)
    if not found:
        raise ValueError(f"No file given and no .PrjPcb or .PcbDoc in {cwd}")
    return [path.resolve() for path in found]


def _folder_files(folder: Path, suffix: str) -> list[Path]:
    """The folder's own files with ``suffix``, by lower-case name, then name."""

    return sorted(
        (
            path
            for path in folder.iterdir()
            if path.suffix.lower() == suffix and path.is_file()
        ),
        key=lambda path: (path.name.lower(), path.name),
    )


def _boards_of(
    path: Path,
    fonts: FontSettings,
    moment: datetime,
    resolved: FabSettings | None = None,
) -> list[_BoardInput]:
    """The boards of a PcbDoc or PrjPcb input, each with the input's font
    settings and the run's output moment. A PcbDoc is one board, with the
    project that lists it and what finding it reported
    (``find_board_project``); a PrjPcb is each board it lists that exists,
    with that project. A listed board that does not exist warns
    ``project_board_missing``, and a PrjPcb that lists none
    ``project_lists_no_board``: neither belongs to a board. Raises ValueError
    for a PrjPcb that cannot be read."""

    if path.suffix.lower() != _PRJPCB_SUFFIX:
        from altium_monkey.fab import find_board_project

        lookup = find_board_project(path)
        found = tuple(
            _board_row(item.severity, item.code, item.message)
            for item in lookup.diagnostics
        )
        return [
            _BoardInput(lookup.pcbdoc, lookup.project, found, moment, fonts, resolved)
        ]
    listed = _listed_boards(path)
    if not listed:
        _note(
            PROJECT_LISTS_NO_BOARD, f"{path} lists no PcbDoc: no board is drawn for it"
        )
    boards: list[_BoardInput] = []
    for board in listed:
        if not board.exists():
            _note(
                PROJECT_BOARD_MISSING,
                f"{path} lists {board.name}, which does not exist: it is not drawn",
            )
            continue
        boards.append(_BoardInput(board, path, (), moment, fonts, resolved))
    return boards


def _listed_boards(project: Path) -> list[Path]:
    """Every PcbDoc a PrjPcb lists, from its folder; ValueError for a
    PrjPcb that cannot be read."""

    from altium_monkey.altium_prjpcb import AltiumPrjPcb

    try:
        documents = AltiumPrjPcb(project).documents
    except (OSError, ValueError, configparser.Error) as error:
        raise ValueError(f"{project}: {type(error).__name__}: {error}") from error
    return [
        (project.parent / document["path"].replace("\\", "/")).resolve()
        for document in documents
        if document["path"].lower().endswith(_PCBDOC_SUFFIX)
    ]


def _note(code: str, message: str) -> None:
    """A warning of the run that belongs to no board."""

    log.warning("warning %s: %s", code, message)


def _output_moment(text: str) -> datetime:
    """A local time as ``YYYY-MM-DDTHH:MM:SS`` (Rust ``output_moment``)."""

    try:
        return datetime.strptime(text, "%Y-%m-%dT%H:%M:%S")
    except ValueError:
        raise argparse.ArgumentTypeError(
            f"--output-moment takes YYYY-MM-DDTHH:MM:SS, not {text!r}"
        ) from None


def _font_overrides(args: argparse.Namespace) -> FontOverrides:
    return FontOverrides(
        files=tuple(Path(path) for path in getattr(args, "font_file", None) or ()),
        folders=tuple(Path(path) for path in getattr(args, "font_folder", None) or ()),
        standard_only=bool(getattr(args, "standard_fonts_only", False)),
        embedded_first=bool(getattr(args, "embedded_fonts_first", False)),
        installed_list=Path(listed)
        if (listed := getattr(args, "installed_fonts_list", None))
        else None,
    )


def resolve_fab_board_inputs(
    args: argparse.Namespace, cwd: Path
) -> tuple[list[_BoardInput], FabConfigResolution]:
    """The boards to write, each with its input's font settings: the
    configuration ``--config`` names, else ``fab.jsonc`` beside the input,
    with the flags' overrides. A missing configuration is written as the
    template and the input runs with the defaults. The inputs are the
    PcbDoc or PrjPcb named, else the current directory's PrjPcbs, else its
    PcbDocs; a PcbDoc finds the PrjPcb that lists it. Every board's output
    strings take the moment of this call, local time, as Altium's
    ``.Print_Date`` and ``.Print_Time`` do, or the private
    ``--output-moment``. Raises ValueError for a missing or unsupported input,
    a PrjPcb that cannot be read or a configuration that is not
    ``fab_config.a0``."""

    inputs = _inputs(getattr(args, "file", None), cwd)
    config = getattr(args, "config", None)
    resolution = resolve_fab_configs(
        inputs,
        config=Path(config) if config else None,
        overrides=_font_overrides(args),
        cwd=cwd,
    )
    moment = getattr(args, "output_moment", None) or datetime.now()
    parameter_source = getattr(args, "parameter_source", None)
    repour = bool(getattr(args, "repour", False))
    boards = []
    for path in inputs:
        resolved_fab = resolution.fab_settings.get(path)
        if parameter_source is not None:
            base_fab = (
                resolved_fab
                if resolved_fab is not None
                else FabSettings(resolution.settings[path])
            )
            resolved_fab = replace(
                base_fab,
                virtual_layers=replace(
                    base_fab.virtual_layers,
                    parameter_source=parameter_source,
                ),
            )
        input_boards = _boards_of(
            path,
            resolution.settings[path],
            moment,
            resolved_fab,
        )
        if repour:
            input_boards = [
                replace(item, repour_polygons=True) for item in input_boards
            ]
        boards.extend(input_boards)
    return boards, resolution


def _effective_outputs(
    base: OutputSettings,
    *,
    force_gerbers: bool | None = None,
    force_drill: bool | None = None,
    force_ipc2581: bool | None = None,
    force_odbpp: bool | None = None,
) -> OutputSettings:
    return OutputSettings(
        gerbers=base.gerbers if force_gerbers is None else force_gerbers,
        nc_drill=base.nc_drill if force_drill is None else force_drill,
        ipc2581=base.ipc2581 if force_ipc2581 is None else force_ipc2581,
        odbpp=base.odbpp if force_odbpp is None else force_odbpp,
    )


def _effective_gerber_settings(
    base: GerberSettings,
    *,
    altium_reference: bool,
    x2_attributes: bool | None,
) -> GerberSettings:
    if altium_reference:
        return GerberSettings(
            x2_attributes=base.x2_attributes if x2_attributes is None else x2_attributes,
            keepout=True,
            profile=True,
            pad_masters=True,
            drill_guide=True,
            drill_drawing=True,
            mechanical_layers=None,
            extensions=base.extensions,
            virtual_layers=(),
        )
    if x2_attributes is not None:
        return replace(base, x2_attributes=x2_attributes)
    return base


def _prepare_output_dirs(
    output_dir: Path, outputs: OutputSettings
) -> tuple[Path, Path, Path]:
    gerber_dir = output_dir / GERBER_FOLDER
    ipc_dir = output_dir / IPC2581_FOLDER
    odbpp_dir = output_dir / ODBPP_FOLDER
    if outputs.gerbers or outputs.nc_drill:
        gerber_dir.mkdir(parents=True, exist_ok=True)
    if outputs.ipc2581:
        ipc_dir.mkdir(parents=True, exist_ok=True)
    if outputs.odbpp:
        odbpp_dir.mkdir(parents=True, exist_ok=True)
    return gerber_dir, ipc_dir, odbpp_dir


def _write_board_fab_outputs(
    board: _BoardInput,
    output_dir: Path,
    *,
    x2_attributes: bool | None = None,
    examples: int = DEFAULT_EXAMPLES,
    force_gerbers: bool | None = None,
    force_drill: bool | None = None,
    force_ipc2581: bool | None = None,
    force_odbpp: bool | None = None,
    altium_reference: bool = False,
    ipc2581_override: Ipc2581Settings | None = None,
    odbpp_override: OdbppSettings | None = None,
    hlr_cache: AssemblyHlrCache | None = None,
    style: _FabStyle | None = None,
    ui: CruncherUI | None = None,
) -> _BoardReport:
    """Write one board's configured fab outputs and report; a failure costs only this board."""
    st = style if style is not None else _FabStyle()
    console = ui if ui is not None else CruncherUI(no_color=not st.color)
    resolved = board.resolved_settings()
    outputs = _effective_outputs(
        resolved.outputs,
        force_gerbers=force_gerbers,
        force_drill=force_drill,
        force_ipc2581=force_ipc2581,
        force_odbpp=force_odbpp,
    )
    gerber_dir, ipc_dir, odbpp_dir = _prepare_output_dirs(output_dir, outputs)
    gerber_cfg = _effective_gerber_settings(
        resolved.gerbers,
        altium_reference=altium_reference,
        x2_attributes=x2_attributes,
    )
    ipc_cfg = ipc2581_override if ipc2581_override is not None else resolved.ipc2581
    odbpp_cfg = odbpp_override if odbpp_override is not None else resolved.odbpp

    report = _BoardReport(
        board=str(board.pcbdoc),
        gerber_folder=str(gerber_dir),
        project=str(board.project) if board.project is not None else None,
        diagnostics=list(board.diagnostics),
        font_policy=board.fonts.policy,
    )
    started = time.perf_counter()
    log.info("%s", st.header(board.pcbdoc.name))
    _log_project(report, st)
    try:
        _write_board_outputs(
            board,
            gerber_dir=gerber_dir,
            ipc_dir=ipc_dir,
            odbpp_dir=odbpp_dir,
            outputs=outputs,
            gerber_cfg=gerber_cfg,
            nc_drill_cfg=resolved.nc_drill,
            ipc_cfg=ipc_cfg,
            odbpp_cfg=odbpp_cfg,
            examples=examples,
            report=report,
            altium_reference=altium_reference,
            hlr_cache=hlr_cache,
            style=st,
            ui=console,
        )
    except Exception as error:  # noqa: BLE001 - never stop: report the board
        report.error = f"{type(error).__name__}: {error}"
        log.error("  not written: %s", report.error)
    report.seconds = round(time.perf_counter() - started, 2)
    _log_board_summary(report, st)
    _write_fab_report_file(board, outputs, gerber_dir, odbpp_dir, report)
    return report


def _write_fab_report_file(
    board: _BoardInput,
    outputs: OutputSettings,
    gerber_dir: Path,
    odbpp_dir: Path,
    report: _BoardReport,
) -> None:
    if outputs.gerbers or outputs.nc_drill:
        report_dir = gerber_dir
    elif outputs.odbpp:
        report_dir = odbpp_dir
    else:
        return
    report_path = report_dir / f"{board.pcbdoc.stem}{REPORT_SUFFIX}"
    report_path.write_text(json.dumps(report.as_report(), indent=2) + "\n", "utf-8")


def _board_row(severity: str, code: str, message: str) -> FabDiagnostic:
    """A diagnostic of the whole board, of no file and no source: how its
    project was found."""
    return cast(
        "FabDiagnostic",
        {"severity": severity, "code": code, "message": message, "source": None},
    )


def _log_project(report: _BoardReport, style: _FabStyle) -> None:
    """The project the board is drawn with, and how it was found."""
    if report.project is not None:
        log.info("  %s %s", style.dim("project:"), report.project)
    for item in report.diagnostics:
        sev = item["severity"]
        tag = style.error(sev) if sev == "error" else style.warning(sev)
        log.info("  %s %s: %s", tag, item["code"], item["message"])


def _stage(
    report: _BoardReport, name: str, started: float, what: str, style: _FabStyle
) -> float:
    seconds = round(time.perf_counter() - started, 2)
    report.stages[name] = seconds
    log.info("  %s %s %s", style.ok_mark(), what, style.dim(f"in {seconds:.2f} s"))
    return time.perf_counter()


def board_fab(document: AltiumPcbDoc, board: _BoardInput) -> Fab:
    """The board's ``Fab`` (``AltiumPcbDoc.fab``) with its context: the
    project discovery found for it, the run's output moment, this
    Cruncher's build and its font settings (``fab.jsonc`` with the flags'
    overrides); every view option is the view's documented default. A
    recorded installed-font list (the private ``--installed-fonts-list``),
    which the context cannot name, replaces the one the context gives."""

    fonts = board.fonts
    context: ContextOptions = {
        "fonts": {
            "policy": fonts.policy,
            "files": [str(path) for path in fonts.files],
            "folders": [str(path) for path in fonts.folders],
            "standard_only": fonts.standard_only,
        },
        "build_number": APPLICATION_BUILD,
        "moment": board.moment.isoformat(),
    }
    if board.project is not None:
        context["project"] = str(board.project)
    fab = document.fab(**context)
    if board.repour_polygons:
        fab = fab.with_repour_polygons(True)
    if fonts.recorded is not None:
        fab = fab._with_installed_fonts(fonts.recorded)
    return fab


class _FabAssemblyHlrCache:
    """Adapter sharing ``PcbSvgModelCache`` assembly-hlr disk entries between
    ``acr pcb-svg`` and ``acr fab`` / ``acr gerbz`` / ``acr ipc2581``."""

    def __init__(self, model_cache: PcbSvgModelCache) -> None:
        self._model_cache = model_cache

    @staticmethod
    def _disk_key(model_hash: str, side: str, pose_signature: tuple[float, ...]) -> str:
        from altium_cruncher.altium_cruncher_pcb_svg_assembly_projection import (
            AssemblyProjectionCache,
            AssemblyProjectionOptions,
            _disk_key,
        )

        opts = AssemblyProjectionOptions(
            side="bottom" if side == "bottom" else "top",
            round_digits=3,
            line_mode="arcs",
            arc_tolerance_mm=0.005,
        )
        key = AssemblyProjectionCache.build_cache_key(
            model_hash=model_hash,
            pose_signature=pose_signature,
            options=opts,
        )
        return _disk_key(key)

    def load(
        self,
        model_hash: str,
        side: str,
        pose_signature: tuple[float, ...],
    ) -> HlrProjectedGeometry | None:
        from altium_cruncher.altium_cruncher_pcb_svg_assembly_projection import (
            _CACHE_KIND,
            _decode_geometry,
        )
        from altium_monkey.fab.virtual import HlrProjectedArc, HlrProjectedGeometry

        disk_key = self._disk_key(model_hash, side, pose_signature)
        cached = self._model_cache.load(_CACHE_KIND, disk_key, _decode_geometry)
        if cached is None:
            return None
        return HlrProjectedGeometry(
            outline_segments=cached.simple_line_segments,
            outline_arcs=tuple(
                HlrProjectedArc(
                    start=a.start,
                    end=a.end,
                    center=a.center,
                    radius=a.radius,
                    extent_rad=a.extent_rad,
                    ccw=a.ccw,
                    full_circle=a.full_circle,
                )
                for a in cached.simple_arcs
            ),
            detail_segments=cached.detail_line_segments,
            detail_arcs=tuple(
                HlrProjectedArc(
                    start=a.start,
                    end=a.end,
                    center=a.center,
                    radius=a.radius,
                    extent_rad=a.extent_rad,
                    ccw=a.ccw,
                    full_circle=a.full_circle,
                )
                for a in cached.detail_arcs
            ),
        )

    def store(
        self,
        model_hash: str,
        side: str,
        pose_signature: tuple[float, ...],
        geometry: HlrProjectedGeometry,
    ) -> None:
        from altium_cruncher.altium_cruncher_pcb_svg_assembly_projection import (
            AssemblyProjectedArc,
            AssemblyProjectedGeometry,
            _CACHE_KIND,
            _encode_geometry,
        )

        disk_key = self._disk_key(model_hash, side, pose_signature)
        svg_geom = AssemblyProjectedGeometry(
            simple_line_segments=geometry.outline_segments,
            simple_arcs=tuple(
                AssemblyProjectedArc(
                    start=a.start,
                    end=a.end,
                    center=a.center,
                    radius=a.radius,
                    extent_rad=a.extent_rad,
                    ccw=a.ccw,
                    full_circle=a.full_circle,
                )
                for a in geometry.outline_arcs
            ),
            detail_line_segments=geometry.detail_segments,
            detail_arcs=tuple(
                AssemblyProjectedArc(
                    start=a.start,
                    end=a.end,
                    center=a.center,
                    radius=a.radius,
                    extent_rad=a.extent_rad,
                    ccw=a.ccw,
                    full_circle=a.full_circle,
                )
                for a in geometry.detail_arcs
            ),
        )
        self._model_cache.store(_CACHE_KIND, disk_key, _encode_geometry(svg_geom))


def _build_virtual_options(
    settings: VirtualLayerSettings,
    *,
    hlr_cache: AssemblyHlrCache | None = None,
    style: _FabStyle | None = None,
    spinner: _SpinnerHandle | None = None,
    interactive: bool = False,
) -> object:
    """Map resolved `fab.jsonc` virtual_layers settings into altium_monkey's
    ``VirtualLayerOptions``."""

    def _progress(message: str) -> None:
        if interactive and spinner is not None:
            spinner.update(message)
        else:
            log.info("  %s", style.geometer(message) if style is not None else message)

    return build_virtual_layer_options(
        settings,
        hlr_cache=hlr_cache,
        progress=_progress,
    )


def _enabled_virtual_layer_keys(virtual_cfg: VirtualLayerSettings) -> list[str]:
    """Ordered virtual layer keys turned on by ``virtual_layers.*.enabled``."""
    selected: list[str] = []
    if virtual_cfg.cutouts.enabled:
        selected.append("CUTOUTS")
    if virtual_cfg.pin1.enabled:
        selected.extend(("PIN1_TOP", "PIN1_BOTTOM"))
    if virtual_cfg.diodes.enabled:
        selected.extend(("DIODES_TOP", "DIODES_BOTTOM"))
    if virtual_cfg.capacitors.enabled:
        selected.extend(("CAPACITORS_TOP", "CAPACITORS_BOTTOM"))
    if virtual_cfg.inductors.enabled:
        selected.extend(("INDUCTORS_TOP", "INDUCTORS_BOTTOM"))
    if virtual_cfg.resistors.enabled:
        selected.extend(("RESISTORS_TOP", "RESISTORS_BOTTOM"))
    if virtual_cfg.assembly_outlines.enabled:
        selected.extend(("ASSEMBLY_OUTLINES_TOP", "ASSEMBLY_OUTLINES_BOTTOM"))
    if virtual_cfg.assembly_designators.enabled:
        selected.extend(("ASSEMBLY_DESIGNATORS_TOP", "ASSEMBLY_DESIGNATORS_BOTTOM"))
    if virtual_cfg.pad_labels.enabled:
        selected.extend(("PAD_LABELS_TOP", "PAD_LABELS_BOTTOM"))
    return selected


def _merge_virtual_layer_keys(
    explicit: Sequence[str], enabled: Sequence[str]
) -> list[str]:
    from altium_monkey.fab.virtual import canonical_virtual_layer_key

    selected: list[str] = []
    seen: set[str] = set()
    for key in (*explicit, *enabled):
        stripped = key.strip()
        if not stripped:
            continue
        canonical = canonical_virtual_layer_key(stripped) or stripped.upper()
        if canonical not in seen:
            seen.add(canonical)
            selected.append(canonical)
    return selected


def _selected_gerber_virtual_layers(
    gerber_cfg: GerberSettings,
    virtual_cfg: VirtualLayerSettings,
) -> list[str]:
    """Union of explicit `gerbers.virtual_layers` and enabled virtual layer toggles."""
    return _merge_virtual_layer_keys(
        gerber_cfg.virtual_layers, _enabled_virtual_layer_keys(virtual_cfg)
    )


def _selected_ipc2581_virtual_layers(
    ipc_cfg: Ipc2581Settings,
    virtual_cfg: VirtualLayerSettings,
) -> list[str]:
    """Explicit `ipc2581.virtual_layers` plus enabled virtual layers when
    `ipc2581.include_virtual_layers` is true."""
    enabled = (
        _enabled_virtual_layer_keys(virtual_cfg)
        if ipc_cfg.include_virtual_layers
        else ()
    )
    return _merge_virtual_layer_keys(ipc_cfg.virtual_layers, enabled)


def selected_odbpp_virtual_layers(
    odbpp_cfg: OdbppSettings,
    virtual_cfg: VirtualLayerSettings,
) -> list[str]:
    """Explicit `odbpp.virtual_layers` plus enabled virtual layers when
    `odbpp.include_virtual_layers` is true."""
    enabled = (
        _enabled_virtual_layer_keys(virtual_cfg)
        if odbpp_cfg.include_virtual_layers
        else ()
    )
    return _merge_virtual_layer_keys(odbpp_cfg.virtual_layers, enabled)


def _write_board_gerbers(
    fab: Fab,
    board: _BoardInput,
    gerber_dir: Path,
    gerber_cfg: GerberSettings,
    virtual_cfg: VirtualLayerSettings,
    labels: _SourceLabels,
    examples: int,
    report: _BoardReport,
    mark: float,
    *,
    altium_reference: bool,
    hlr_cache: AssemblyHlrCache | None,
    style: _FabStyle,
    console: CruncherUI,
) -> tuple[FabView, _FabStyle, bool]:
    virtual_keys = (
        [] if altium_reference else _selected_gerber_virtual_layers(gerber_cfg, virtual_cfg)
    )
    profile_cutouts = False if altium_reference else virtual_cfg.cutouts.on_profile
    gerber_kwargs: dict[str, object] = {
        "x2_attributes": gerber_cfg.x2_attributes,
        "degenerate_strokes": "draw",
        "unconnected_inner_lands": "draw",
        "keepout": gerber_cfg.keepout,
        "profile": gerber_cfg.profile,
        "pad_masters": gerber_cfg.pad_masters,
        "drill_guide": gerber_cfg.drill_guide,
        "drill_drawing": gerber_cfg.drill_drawing,
        "extensions": dict(gerber_cfg.extensions),
        "virtual_layers": virtual_keys,
        "profile_cutouts": profile_cutouts,
    }
    if gerber_cfg.mechanical_layers is not None:
        gerber_kwargs["mechanical_layers"] = list(gerber_cfg.mechanical_layers)
    with console.spinner(
        f"Writing Gerbers for {board.pcbdoc.name}...", log_when_plain=False
    ) as spin:
        virtual_opts = (
            _build_virtual_options(
                virtual_cfg,
                hlr_cache=hlr_cache,
                style=style,
                spinner=spin,
                interactive=console.interactive,
            )
            if (virtual_keys or profile_cutouts)
            else None
        )
        gerbers = fab.to_gerbers(
            virtual_options=virtual_opts,  # type: ignore[arg-type]
            **cast("dict[str, object]", gerber_kwargs),  # type: ignore[arg-type]
        )
        _remove_earlier_gerbers(gerber_dir, board.pcbdoc.stem)
        gerbers.write(gerber_dir)
    _stage(report, "layers", mark, _found(gerbers), style)
    view = fab.view(
        geometry="plotted",
        copies="flatten",
        variant="fabrication",
        degenerate_strokes="draw",
    )
    rows = {row.key: row for row in view.layers()}
    layer_entries = [
        (_layer_row(file, rows, labels), file.name.rsplit(".", 1)[-1])
        for file in gerbers.values()
    ]
    st, printed_header = _log_gerber_layer_entries(layer_entries, examples, report, style)
    report.omitted = [
        {"output": item.output, "files": item.files, "reason": item.reason}
        for item in gerbers.omitted
    ]
    return view, st, printed_header


def _log_gerber_layer_entries(
    layer_entries: list[tuple[FabLayer, str]],
    examples: int,
    report: _BoardReport,
    style: _FabStyle,
) -> tuple[_FabStyle, bool]:
    st = style
    printed_header = False
    if layer_entries:
        ext_w = max(_COL_EXT_MIN, *(len(ext) for _, ext in layer_entries))
        layer_w = max(
            _COL_LAYER_MIN, *(len(str(row["layer"])) for row, _ in layer_entries)
        )
        st = _FabStyle(color=st.color, ext_w=ext_w, layer_w=layer_w)
        hdr, rule = st.table_header()
        log.info("%s", hdr)
        log.info("%s", rule)
        printed_header = True
    for row, ext in layer_entries:
        report.layers.append(row)
        _log_layer(row, ext, examples, st)
    return st, printed_header


def _finalize_board_report_diagnostics(
    fab: Fab,
    view: FabView | None,
    labels: _SourceLabels,
    report: _BoardReport,
    style: _FabStyle,
) -> None:
    resolved_view = view or fab.view(
        geometry="plotted",
        copies="flatten",
        variant="fabrication",
        degenerate_strokes="draw",
    )
    _add_fonts(resolved_view, labels, report, style)
    report.diagnostics += _board_notes(resolved_view, labels)
    diagnostics = [report.diagnostics, *(row["diagnostics"] for row in report.layers)]
    if report.drill is not None:
        diagnostics.append(report.drill["diagnostics"])
    if report.odbpp is not None:
        diagnostics.append(report.odbpp["diagnostics"])
    diagnostics.append(report.font_diagnostics)
    report.error_codes = _code_totals(diagnostics, "error")
    report.warning_codes = _code_totals(diagnostics, "warning")


def _load_board_and_fab(
    board: _BoardInput,
    report: _BoardReport,
    style: _FabStyle,
    console: CruncherUI,
) -> tuple[Fab, _SourceLabels, float]:
    from altium_monkey.altium_pcbdoc import AltiumPcbDoc

    mark = time.perf_counter()
    with console.spinner(f"Loading PCB {board.pcbdoc.name}...", log_when_plain=False):
        document = AltiumPcbDoc.from_file(board.pcbdoc)
    mark = _stage(report, "read", mark, "read the board", style)
    with console.spinner(
        f"Building FabView for {board.pcbdoc.name}...", log_when_plain=False
    ):
        fab = board_fab(document, board)
    if board.project is not None:
        report.diagnostics += [
            _board_row(item.severity, item.code, item.message)
            for item in fab.diagnostics
        ]
    return fab, _SourceLabels(document), mark


def _write_board_outputs(
    board: _BoardInput,
    *,
    gerber_dir: Path,
    ipc_dir: Path,
    odbpp_dir: Path,
    outputs: OutputSettings,
    gerber_cfg: GerberSettings,
    nc_drill_cfg: NcDrillSettings,
    ipc_cfg: Ipc2581Settings,
    odbpp_cfg: OdbppSettings,
    examples: int,
    report: _BoardReport,
    altium_reference: bool = False,
    hlr_cache: AssemblyHlrCache | None = None,
    style: _FabStyle | None = None,
    ui: CruncherUI | None = None,
) -> None:
    st = style if style is not None else _FabStyle()
    console = ui if ui is not None else CruncherUI(no_color=not st.color)
    fab, labels, mark = _load_board_and_fab(board, report, st, console)
    view: FabView | None = None
    virtual_cfg = board.resolved_settings().virtual_layers
    printed_header = False

    if outputs.gerbers:
        view, st, printed_header = _write_board_gerbers(
            fab,
            board,
            gerber_dir,
            gerber_cfg,
            virtual_cfg,
            labels,
            examples,
            report,
            mark,
            altium_reference=altium_reference,
            hlr_cache=hlr_cache,
            style=st,
            console=console,
        )

    if outputs.nc_drill:
        if not printed_header:
            hdr, rule = st.table_header()
            log.info("%s", hdr)
            log.info("%s", rule)
            printed_header = True
        _write_drill(
            fab,
            board,
            gerber_dir,
            (labels, examples, report),
            board_edge_rout=nc_drill_cfg.board_edge_rout,
            style=st,
            ui=console,
        )

    if outputs.ipc2581:
        _write_ipc2581(
            fab,
            board,
            ipc_dir,
            ipc_cfg,
            virtual_cfg,
            labels,
            examples,
            report,
            hlr_cache=hlr_cache,
            style=st,
            print_header=not printed_header,
            ui=console,
        )
        printed_header = True

    if outputs.odbpp:
        _write_odbpp(
            fab,
            board,
            odbpp_dir,
            odbpp_cfg,
            virtual_cfg,
            labels,
            examples,
            report,
            hlr_cache=hlr_cache,
            style=st,
            print_header=not printed_header,
            ui=console,
        )

    bake_cfg = board.resolved_settings().bake_to_pcbdoc
    if bake_cfg.enabled and not altium_reference:
        _run_bake_to_pcbdoc(board, bake_cfg, virtual_cfg, style=st, ui=console)

    _finalize_board_report_diagnostics(fab, view, labels, report, st)


def _resolve_fab_bake_layer_map(
    bake_cfg: BakeToPcbdocSettings,
    virtual_cfg: VirtualLayerSettings,
) -> dict[str, str]:
    from altium_cruncher.altium_cruncher_vdoc_config import DEFAULT_VDOC_LAYER_MAP

    if bake_cfg.layers:
        return dict(bake_cfg.layers)
    return {
        key: DEFAULT_VDOC_LAYER_MAP[key]
        for key in _enabled_virtual_layer_keys(virtual_cfg)
        if key in DEFAULT_VDOC_LAYER_MAP
    }


def _run_bake_to_pcbdoc(
    board: _BoardInput,
    bake_cfg: BakeToPcbdocSettings,
    virtual_cfg: VirtualLayerSettings,
    *,
    style: _FabStyle,
    ui: CruncherUI | None = None,
) -> None:
    """Opt-in mechanical-layer bake executed through MCO ``pcbdoc.bake_virtual_layers``."""
    from altium_cruncher.virtual_layers_config import virtual_settings_to_raw_dict
    from altium_cruncher.altium_cruncher_mco import (
        MCO_SCHEMA,
        McoExecutionContext,
        execute_mco,
    )

    layer_map = _resolve_fab_bake_layer_map(bake_cfg, virtual_cfg)
    if not layer_map:
        log.info(
            "  %s", style.dim("bake_to_pcbdoc enabled, but no virtual layers mapped")
        )
        return

    target_output = bake_cfg.output if bake_cfg.output is not None else board.pcbdoc
    in_place = target_output.resolve() == board.pcbdoc.resolve()
    if in_place and bake_cfg.backup:
        backup_path = board.pcbdoc.with_name(board.pcbdoc.name + ".bak")
        shutil.copy2(board.pcbdoc, backup_path)
        log.info("  %s %s", style.dim("backup:"), backup_path)

    op_args: dict[str, object] = {
        "input": str(board.pcbdoc),
        "layer_map": layer_map,
        "virtual_layers": virtual_settings_to_raw_dict(virtual_cfg),
        "clear_existing": bake_cfg.clear_existing,
        "set_layer_names": bake_cfg.set_layer_names,
        "set_layer_pairs": bake_cfg.set_layer_pairs,
        "cutouts_union_name": bake_cfg.cutouts_union_name,
        "union_designators_with_component": bake_cfg.union_designators_with_component,
        "designator_mode": bake_cfg.designator_mode,
    }
    if not in_place:
        op_args["output"] = str(target_output)
    if board.project is not None:
        op_args["project"] = str(board.project)

    console = ui if ui is not None else CruncherUI(no_color=not style.color)
    with console.spinner(
        f"Baking virtual layers into {target_output.name}...", log_when_plain=False
    ):
        result = execute_mco(
            {
                "schema": MCO_SCHEMA,
                "operations": [
                    {
                        "id": "fab_bake_virtual_layers",
                        "op": "pcbdoc.bake_virtual_layers",
                        "args": op_args,
                    }
                ],
            },
            McoExecutionContext(work_dir=board.pcbdoc.parent),
        )
    if not result.ok:
        err = result.results[-1].error or result.results[-1].message
        raise RuntimeError(f"bake_to_pcbdoc failed: {err}")
    outputs = result.results[0].outputs
    log.info(
        "  %s %s %s (%d written, %d cleared, %d unions)",
        style.ok_mark(),
        style.header("bake_to_pcbdoc:"),
        target_output.name,
        int(cast(int, outputs.get("total_written", 0))),
        int(cast(int, outputs.get("total_cleared", 0))),
        int(cast(int, outputs.get("unions_created", 0))),
    )


def _write_ipc2581(
    fab: Fab,
    board: _BoardInput,
    ipc_dir: Path,
    ipc_cfg: Ipc2581Settings,
    virtual_cfg: VirtualLayerSettings,
    labels: _SourceLabels,
    examples: int,
    report: _BoardReport,
    *,
    hlr_cache: AssemblyHlrCache | None = None,
    style: _FabStyle | None = None,
    print_header: bool = False,
    ui: CruncherUI | None = None,
) -> None:
    """Write the board's IPC-2581B package (.cvg) into ``ipc_dir``."""
    st = style if style is not None else _FabStyle()
    console = ui if ui is not None else CruncherUI(no_color=not st.color)
    mark = time.perf_counter()
    stem = board.pcbdoc.stem
    virtual_keys = _selected_ipc2581_virtual_layers(ipc_cfg, virtual_cfg)
    kwargs: dict[str, object] = {
        "stem": stem,
        "bom_rules": {"bom": ipc_cfg.bom, "populate": ipc_cfg.populate},
        "merge_net_ties": ipc_cfg.merge_net_ties,
        "edge_cutouts": ipc_cfg.edge_cutouts,
        "virtual_layers": virtual_keys,
    }
    if ipc_cfg.document_layers is not None:
        kwargs["document_layers"] = list(ipc_cfg.document_layers)
    with console.spinner(
        f"Writing IPC-2581B for {board.pcbdoc.name}...", log_when_plain=False
    ) as spin:
        virtual_opts = (
            _build_virtual_options(
                virtual_cfg,
                hlr_cache=hlr_cache,
                style=st,
                spinner=spin,
                interactive=console.interactive,
            )
            if virtual_keys
            else None
        )
        output = fab.to_ipc2581(
            virtual_options=virtual_opts,  # type: ignore[arg-type]
            **cast("dict[str, object]", kwargs),  # type: ignore[arg-type]
        )
        for file in output.values():
            target = ipc_dir / file.name
            if target.exists():
                target.unlink()
        output.write(ipc_dir)
    seconds = round(time.perf_counter() - mark, 3)
    report.stages["ipc2581"] = round(seconds, 2)
    if print_header:
        hdr, rule = st.table_header()
        log.info("%s", hdr)
        log.info("%s", rule)
    for file in output.values():
        report.ipc2581_status = file.status
        kb = len(file.data) / 1024.0
        size_col = f"{kb:11.1f} KB"
        log.info(
            "  %s  %s  %s  %s  %s",
            st.ext("IPC2581", kind="ipc2581"),
            st.layer_name("IPC-2581B (.cvg)"),
            st.status(file.status),
            size_col,
            st.dim(f"{seconds:.2f} s"),
        )
        log.info("  %s  %s", " " * st.ext_w, st.dim(file.name))
        _log_diagnostics(_view_rows(file.diagnostics, labels), examples, st)


def clean_odbpp_targets(target_dir: Path, output: FabOutput) -> None:
    """Remove prior ODB++ archive file or unpacked job folder before writing."""
    roots: set[str] = set()
    for file in output.values():
        if "/" in file.name:
            roots.add(file.name.split("/", 1)[0])
        else:
            existing = target_dir / file.name
            if existing.is_file():
                existing.unlink()
    for root in sorted(roots):
        existing_dir = target_dir / root
        if existing_dir.is_dir():
            shutil.rmtree(existing_dir)


def odbpp_kwargs_from_settings(
    odbpp_cfg: OdbppSettings,
    *,
    virtual_layers: Sequence[str] = (),
) -> dict[str, object]:
    """Translate ``OdbppSettings`` into ``Fab.to_odbpp`` keyword arguments."""
    kwargs: dict[str, object] = {
        "units": odbpp_cfg.units,
        "archive": odbpp_cfg.archive,
        "plane_mode": odbpp_cfg.plane_mode,
        "virtual_layers": list(virtual_layers),
    }
    if odbpp_cfg.job_name:
        kwargs["job_name"] = odbpp_cfg.job_name
    if odbpp_cfg.creation_date:
        kwargs["creation_date"] = odbpp_cfg.creation_date
    if odbpp_cfg.document_layers is not None:
        kwargs["document_layers"] = list(odbpp_cfg.document_layers)
    return kwargs


def odbpp_output_feature_total(output: FabOutput) -> int | None:
    """Sum non-None feature counts across an ODB++ ``FabOutput``."""
    counts = [item.count for item in output.values() if item.count is not None]
    return sum(counts) if counts else None


def _write_odbpp(
    fab: Fab,
    board: _BoardInput,
    odbpp_dir: Path,
    odbpp_cfg: OdbppSettings,
    virtual_cfg: VirtualLayerSettings,
    labels: _SourceLabels,
    examples: int,
    report: _BoardReport,
    *,
    hlr_cache: AssemblyHlrCache | None = None,
    style: _FabStyle | None = None,
    print_header: bool = False,
    ui: CruncherUI | None = None,
) -> None:
    """Write the board's ODB++Design v8.1u4 package into ``odbpp_dir``."""
    st = style if style is not None else _FabStyle()
    console = ui if ui is not None else CruncherUI(no_color=not st.color)
    mark = time.perf_counter()
    virtual_keys = selected_odbpp_virtual_layers(odbpp_cfg, virtual_cfg)
    kwargs = odbpp_kwargs_from_settings(odbpp_cfg, virtual_layers=virtual_keys)
    with console.spinner(
        f"Writing ODB++ for {board.pcbdoc.name}...", log_when_plain=False
    ) as spin:
        virtual_opts = (
            _build_virtual_options(
                virtual_cfg,
                hlr_cache=hlr_cache,
                style=st,
                spinner=spin,
                interactive=console.interactive,
            )
            if virtual_keys
            else None
        )
        output = fab.to_odbpp(
            virtual_options=virtual_opts,  # type: ignore[arg-type]
            **cast("dict[str, object]", kwargs),  # type: ignore[arg-type]
        )
        clean_odbpp_targets(odbpp_dir, output)
        output.write(odbpp_dir, overwrite=True)
    seconds = round(time.perf_counter() - mark, 3)
    report.stages["odbpp"] = round(seconds, 2)
    files: list[FabOdbppFile] = [
        {"file": item.name, "bytes": len(item.data), "features": item.count}
        for item in output.values()
    ]
    diag_rows = _view_rows(output.diagnostics, labels)
    report.odbpp = {
        "folder": str(odbpp_dir),
        "units": odbpp_cfg.units,
        "archive": odbpp_cfg.archive,
        "plane_mode": odbpp_cfg.plane_mode,
        "status": output.status,
        "seconds": seconds,
        "file_count": len(files),
        "features": odbpp_output_feature_total(output),
        "files": files,
        "diagnostics": diag_rows,
    }
    if print_header:
        hdr, rule = st.table_header()
        log.info("%s", hdr)
        log.info("%s", rule)
    total_kb = sum(len(item.data) for item in output.values()) / 1024.0
    label = f"ODB++ ({odbpp_cfg.archive}, {odbpp_cfg.units})"
    log.info(
        "  %s  %s  %s  %s  %s",
        st.ext("ODB++", kind="odbpp"),
        st.layer_name(label),
        st.status(output.status),
        f"{total_kb:11.1f} KB",
        st.dim(f"{seconds:.2f} s"),
    )
    if len(files) == 1:
        log.info("  %s  %s", " " * st.ext_w, st.dim(files[0]["file"]))
    else:
        log.info("  %s  %s", " " * st.ext_w, st.dim(f"{len(files)} files"))
    _log_diagnostics(diag_rows, examples, st)


def _board_notes(view: FabView, labels: _SourceLabels) -> list[FabDiagnostic]:
    """The view's diagnostics of the whole board (``diagnostics("board")``)
    that no file lists, which the report's board ``diagnostics`` holds after
    how the project was found (fab.report.a0; Rust ``board_notes``): all but
    its errors, which every film lists (a panel whose child board is
    missing: every film and the drill set lack the child's copies)."""

    return [
        row
        for row in _view_rows(view.diagnostics("board"), labels)
        if row["severity"] != "error"
    ]


def _add_fonts(
    view: FabView, labels: _SourceLabels, report: _BoardReport, style: _FabStyle
) -> None:
    """The board's fonts (the view's ``fonts()``) and its font diagnostics
    (``diagnostics("fonts")``), each once, printed: the installed fonts and
    the policy, each warning and error entry's line, then the other font
    diagnostics."""

    fonts = view.fonts()
    listed = fonts.installed_fonts
    installed: FabInstalledFonts = {
        "kind": listed.kind,
        "font_files": list(listed.font_files),
        "font_folders": list(listed.font_folders),
    }
    report.installed_fonts = installed
    report.fonts = [_font_row(entry) for entry in fonts.entries]
    report.font_diagnostics = _view_rows(view.diagnostics("fonts"), labels)
    log.info(
        "  %s", style.dim(_fonts_line(installed, report.font_policy, report.fonts))
    )
    for entry in fonts.entries:
        if entry.severity != "info":
            tag = (
                style.error(entry.severity)
                if entry.severity == "error"
                else style.warning(entry.severity)
            )
            log.info("        %s %s: %s", tag, entry.code, _font_line(entry))
    entry_codes = {row["code"] for row in report.fonts}
    for item in report.font_diagnostics:
        if item["code"] not in entry_codes:
            tag = (
                style.error(item["severity"])
                if item["severity"] == "error"
                else style.warning(item["severity"])
            )
            log.info("        %s %s: %s", tag, item["code"], item["message"])


def _fonts_line(
    installed: FabInstalledFonts, policy: str, fonts: Sequence[FabFontUse]
) -> str:
    """The console line of a board's fonts: how many fonts and styles, the
    installed fonts they are judged by and the policy (Rust ``fonts_line``)."""
    given = [
        f"{len(paths)} font {kind}" + ("" if len(paths) == 1 else "s")
        for kind, paths in (
            ("file", installed["font_files"]),
            ("folder", installed["font_folders"]),
        )
        if paths
    ]
    extra = f" with {' and '.join(given)}" if given else ""
    plural = "" if len(fonts) == 1 else "s"
    return (
        f"fonts: {len(fonts)} font{plural} and styles; installed fonts "
        f"{installed['kind']}{extra}; policy {policy}"
    )


# The fields of a report's font entry: the view's font entry fields.
_FONT_FIELDS = tuple(FabFontUse.__annotations__)


def _font_row(entry: ViewFontUse) -> FabFontUse:
    """A font report entry as the report states it, as JSON values (Rust
    ``font_row``): the view's fields, each absent one null, the first Text's
    record as its collection and index and its location in nanometres."""

    stated = cast(dict[str, object], msgspec.json.decode(msgspec.json.encode(entry)))
    first = entry.first_source
    if isinstance(first, msgspec.UnsetType):
        stated["first_source"] = None
    else:
        location = first.location
        stated["first_source"] = {
            "source": _font_record(first.source),
            "designator": first.designator,
            "location": None
            if isinstance(location, msgspec.UnsetType)
            else [float(location.x), float(location.y)],
        }
    return cast(FabFontUse, {name: stated.get(name) for name in _FONT_FIELDS})


def _font_record(source: str | msgspec.UnsetType) -> list[str | int] | None:
    """A font's first Text's record, ``text.12``, as the report states it:
    ``["text", 12]``."""

    if isinstance(source, msgspec.UnsetType):
        return None
    collection, _, index = source.rpartition(".")
    return [collection, int(index)] if index.isdigit() else None


def _font_line(entry: ViewFontUse) -> str:
    """A font entry's console line: its message, then its advice."""

    advice = entry.advice
    if isinstance(advice, msgspec.UnsetType):
        return entry.message
    return f"{entry.message} {advice}"


def _remove_reported_gerber_files(gerber_dir: Path, prior_report: Path) -> None:
    if not prior_report.is_file():
        return
    try:
        payload = json.loads(prior_report.read_text(encoding="utf-8"))
        for row in payload.get("layers", ()):
            name = row.get("file") if isinstance(row, dict) else None
            if isinstance(name, str) and name and "/" not in name and "\\" not in name:
                candidate = gerber_dir / name
                if candidate.is_file():
                    candidate.unlink()
    except (OSError, ValueError):
        pass


def _remove_earlier_gerbers(gerber_dir: Path, stem: str) -> None:
    """The writer never replaces a file; clean this board's earlier Gerbers,
    including any custom-extension files recorded in its prior fab report."""

    _remove_reported_gerber_files(gerber_dir, gerber_dir / f"{stem}{REPORT_SUFFIX}")
    for path in gerber_dir.iterdir():
        same_board = path.stem.casefold() == stem.casefold()
        if same_board and path.is_file() and OUR_GERBER.fullmatch(path.suffix[1:]):
            path.unlink()


def _found(gerbers: FabOutput) -> str:
    """The progress line for the files found: output layers, mechanical
    layers, pad masters and drill pairs (plus virtual layers when enabled)."""

    roles = Counter(file.role for file in gerbers.values())
    virtual_roles = tuple(sorted(_VIRTUAL_ROLES))
    derived = ("mechanical", "keepout", "profile", "pad_master")
    derived += ("drill_guide", "drill_drawing", *virtual_roles)
    layers = sum(count for role, count in roles.items() if role not in derived)
    virtual_count = sum(roles[role] for role in virtual_roles)
    virtual_suffix = f", {virtual_count} virtual" if virtual_count else ""
    return (
        f"found {layers} output layers, {roles['mechanical']} mechanical, "
        f"{roles['pad_master']} pad masters, {roles['drill_guide']} drill "
        f"pair{'' if roles['drill_guide'] == 1 else 's'}{virtual_suffix}"
    )


def _write_drill(
    fab: Fab,
    board: _BoardInput,
    gerber_dir: Path,
    reporting: tuple[_SourceLabels, int, _BoardReport],
    *,
    board_edge_rout: bool = True,
    style: _FabStyle | None = None,
    ui: CruncherUI | None = None,
) -> None:
    """Write the board's NC drill set beside its Gerbers, as Altium names
    it (``Fab.to_nc_drill``), from the view its Gerbers read; the writer
    leaves out each hole within another."""

    st = style if style is not None else _FabStyle()
    console = ui if ui is not None else CruncherUI(no_color=not st.color)
    labels, examples, report = reporting
    stem = board.pcbdoc.stem
    # The writer never replaces a file; this board's earlier drill set is ours.
    for old in gerber_dir.iterdir():
        if old.name.startswith(f"{stem}-") and old.suffix.upper().startswith(".TX"):
            old.unlink()
    mark = time.perf_counter()
    with console.spinner(
        f"Writing NC drills for {board.pcbdoc.name}...", log_when_plain=False
    ):
        drill = fab.to_nc_drill(stem=stem, board_edge_rout=board_edge_rout)
        drill.write(gerber_dir)
    files = [
        cast(
            "FabDrillFile",
            {
                "file": item.name,
                "kind": item.role,
                "plated": item.plated,
                "span": list(item.span) if item.span else None,
                "holes": item.count or 0,
            },
        )
        for item in drill.values()
    ]
    report.drill = {
        "status": drill.status,
        "seconds": round(time.perf_counter() - mark, 3),
        "files": files,
        "diagnostics": _view_rows(drill.diagnostics, labels),
    }
    total_holes = sum(int(item["holes"]) for item in files)
    count_col = f"{total_holes:8d} holes"
    log.info(
        "  %s  %s  %s  %s  %s",
        st.ext("NC", kind="drill"),
        st.layer_name("Excellon NC drill"),
        st.status(drill.status),
        count_col,
        st.dim(f"{report.drill['seconds']:.2f} s"),
    )
    if files:
        max_name = max(len(str(item["file"])) for item in files)
        indent = " " * st.ext_w
        for item in files:
            holes = int(item["holes"])
            line = f"{str(item['file']):<{max_name}}  {holes:5d} holes"
            log.info("  %s  %s", indent, st.dim(line))
    _log_diagnostics(report.drill["diagnostics"], examples, st)


def _view_rows(
    diagnostics: Sequence[ViewDiagnostic], labels: _SourceLabels
) -> list[FabDiagnostic]:
    """The Fab view's diagnostics (a file's, the board's or its fonts') as
    the report states them, each source named by its record
    (``_SourceLabels.label_ref``)."""

    return [
        {
            "severity": item.severity,
            "code": item.code,
            "message": item.message,
            "source": labels.label_ref(item.source),
        }
        for item in diagnostics
    ]


def _layer_row(
    file: FabFile, rows: dict[str, ViewLayer], labels: _SourceLabels
) -> FabLayer:
    """A Gerber file's report row: its layer named as the view's matrix
    names it (a mechanical layer the board neither enables nor uses, which
    has no row, by Altium's default name and noted as written although not
    enabled), and its status, count, cause and diagnostics as the output
    states them. Its seconds are 0: the files are lowered together, in the
    ``layers`` stage."""

    row = rows.get(file.key) if file.key is not None else None
    note = None
    if file.role == "profile":
        layer = _PROFILE_LAYER
    elif row is not None:
        layer = row.name
    else:
        from altium_monkey.fab.virtual import is_virtual_layer_key, virtual_layer_spec

        if file.key is not None and is_virtual_layer_key(file.key):
            layer = virtual_layer_spec(file.key).name
        else:
            number = (file.key or "").removeprefix("MECHANICAL")
            layer = f"Mechanical {number}"
            note = f"{NOT_ENABLED}; {NOT_ENABLED_WHY}"
    return cast(
        "FabLayer",
        {
            "file": file.name,
            "layer": layer,
            "role": file.role,
            "status": file.status,
            "items": file.count,
            "cause": file.cause,
            "note": note,
            "seconds": 0.0,
            "diagnostics": _view_rows(file.diagnostics, labels),
        },
    )


def _code_totals(
    diagnostics: list[list[FabDiagnostic]], severity: str
) -> dict[str, int]:
    codes: Counter[str] = Counter(
        item["code"]
        for rows in diagnostics
        for item in rows
        if item["severity"] == severity
    )
    return dict(codes.most_common())


def _log_layer(row: FabLayer, extension: str, examples: int, style: _FabStyle) -> None:
    items = "-" if row["items"] is None else row["items"]
    is_empty = row["status"] == "empty"
    kind = "virtual" if str(row["role"]) in _VIRTUAL_ROLES else "physical"
    count_text = f"{items:>8} items"
    note_text = f"  ({str(row['note']).split(';')[0]})" if row["note"] else ""
    log.info(
        "  %s  %s  %s  %s%s",
        style.ext(extension, kind=kind),
        style.layer_name(str(row["layer"]), empty=is_empty),
        style.status(str(row["status"])),
        style.dim(count_text) if is_empty else count_text,
        style.dim(note_text) if note_text else "",
    )
    if row["cause"]:
        log.info("  %s  cause: %s", " " * style.ext_w, style.warning(str(row["cause"])))
    _log_diagnostics(row["diagnostics"], examples, style)


def _log_diagnostics(
    diagnostics: list[FabDiagnostic], examples: int, style: _FabStyle
) -> None:
    """Each error and warning code with its count and a few examples."""
    grouped: dict[tuple[str, str], list[FabDiagnostic]] = {}
    for item in diagnostics:
        if item["severity"] in ("error", "warning"):
            grouped.setdefault((item["severity"], item["code"]), []).append(item)
    indent = " " * style.ext_w
    for (severity, code), items in grouped.items():
        tag = style.error(severity) if severity == "error" else style.warning(severity)
        log.info("  %s  %s %s x%d", indent, tag, code, len(items))
        for item in items[:examples]:
            log.info(
                "  %s    %s",
                indent,
                style.dim(f"{item['source'] or '-'}: {_short(item['message'])}"),
            )


def _short(message: object) -> str:
    """A message for the console: layer refs by token, at most one line."""

    text = _LAYER_REF_REPR.sub(lambda match: match.group(1), str(message))
    return text if len(text) <= _MESSAGE_CHARS else text[: _MESSAGE_CHARS - 3] + "..."


def _board_summary_parts(report: _BoardReport) -> list[str]:
    parts: list[str] = []
    if report.layers:
        statuses = Counter(str(layer["status"]) for layer in report.layers)
        parts.extend(f"{count} {status}" for status, count in sorted(statuses.items()))
    elif report.drill is not None:
        parts.append(f"NC drill {report.drill['status']}")
    if report.ipc2581_status is not None:
        parts.append(f"IPC-2581 {report.ipc2581_status}")
    if report.odbpp is not None:
        parts.append(f"ODB++ {report.odbpp['status']}")
    return parts


def _log_board_summary(report: _BoardReport, style: _FabStyle) -> None:
    if report.error is not None:
        return
    summary = ", ".join(_board_summary_parts(report)) or "no outputs"
    done_text = f"done in {report.seconds:.2f} s: {summary}"
    if report.error_codes:
        log.info("  %s", style.warning(done_text))
    else:
        log.info(
            "  %s %s",
            style.ok_mark(),
            style.paint(done_text, Fore.GREEN, Style.BRIGHT),
        )
    for title, codes in (
        ("left out", report.error_codes),
        ("warnings", report.warning_codes),
    ):
        if codes:
            text = ", ".join(f"{code} x{count}" for code, count in codes.items())
            styled_title = (
                style.error(title) if title == "left out" else style.warning(title)
            )
            log.info("  %s: %s", styled_title, text)
    _log_board_notes(report, style)


def _log_board_notes(report: _BoardReport, style: _FabStyle) -> None:
    """The mechanical files of layers the board does not enable, and the
    outputs not written yet."""

    disabled = [
        str(row["file"])
        for row in report.layers
        if str(row["note"] or "").startswith(NOT_ENABLED)
    ]
    if disabled:
        names = ", ".join(Path(name).suffix[1:] for name in disabled)
        log.info("  %s", style.dim(f"{names} {NOT_ENABLED}: {NOT_ENABLED_WHY}"))
    for item in report.omitted:
        log.info(
            "  %s",
            style.dim(
                f"not written: {item['output']} ({item['files']}): {item['reason']}"
            ),
        )


def _init_config_paths(args: argparse.Namespace, cwd: Path) -> list[Path]:
    """Where ``--init-config`` writes: ``--config``, else beside the input,
    else ``fab.jsonc`` in the current directory."""
    config = getattr(args, "config", None)
    if config:
        return [fab_config_path(Path(config), cwd, cwd)]
    raw_file = getattr(args, "file", None)
    inputs = _inputs(raw_file, cwd) if raw_file else []
    folders = {path.parent for path in inputs} or {cwd}
    return sorted(folder / FAB_CONFIG_FILENAME for folder in folders)


def _cmd_init_fab_config(args: argparse.Namespace) -> int:
    """Write the configuration template without running; keep an existing file."""
    try:
        paths = _init_config_paths(args, Path.cwd())
    except ValueError as error:
        log.error(str(error))
        return 1
    for path in paths:
        if path.exists():
            log.info("fab config already exists: %s", path)
            continue
        try:
            write_fab_config_template(path)
        except OSError as error:
            log.error("fab config template not written: %s: %s", path, error)
            return 1
        log.info("Wrote fab config template: %s", path)
    return 0


def _log_configs(resolution: FabConfigResolution) -> None:
    for path in resolution.created:
        log.info("Created fab config template with the defaults: %s", path)
    for path, reason in resolution.unwritten:
        log.warning(
            "fab config template not written: %s: %s; running with the defaults",
            path,
            reason,
        )


def _render_fab_header(
    ui: CruncherUI, command_title: str, boards: list[_BoardInput], output_dir: Path
) -> None:
    single = len(boards) == 1
    subject = boards[0].pcbdoc.name if single else f"{len(boards)} board(s)"
    ui.header(
        command_title,
        subject,
        rows=(
            ("Board" if single else "Boards", str(boards[0].pcbdoc) if single else f"{len(boards)} board(s)"),
            ("Output", str(output_dir)),
        ),
    )


def _execute_fab_boards(
    boards: list[_BoardInput],
    output_dir: Path,
    *,
    x2_override: bool | None,
    examples: int,
    force_gerbers: bool | None,
    force_drill: bool | None,
    force_ipc2581: bool | None,
    force_odbpp: bool | None,
    altium_reference: bool,
    ipc2581_override: Ipc2581Settings | None,
    odbpp_override: OdbppSettings | None,
    hlr_cache: AssemblyHlrCache | None,
    style: _FabStyle,
    ui: CruncherUI,
) -> tuple[int, bool, bool, bool]:
    failed = 0
    wrote_gerbers = False
    wrote_ipc2581 = False
    wrote_odbpp = False
    for board in boards:
        eff = _effective_outputs(
            board.resolved_settings().outputs,
            force_gerbers=force_gerbers,
            force_drill=force_drill,
            force_ipc2581=force_ipc2581,
            force_odbpp=force_odbpp,
        )
        wrote_gerbers |= eff.gerbers or eff.nc_drill
        wrote_ipc2581 |= eff.ipc2581
        wrote_odbpp |= eff.odbpp
        report = _write_board_fab_outputs(
            board,
            output_dir,
            x2_attributes=x2_override,
            examples=examples,
            force_gerbers=force_gerbers,
            force_drill=force_drill,
            force_ipc2581=force_ipc2581,
            force_odbpp=force_odbpp,
            altium_reference=altium_reference,
            ipc2581_override=ipc2581_override,
            odbpp_override=odbpp_override,
            hlr_cache=hlr_cache,
            style=style,
            ui=ui,
        )
        failed += report.error is not None
    return failed, wrote_gerbers, wrote_ipc2581, wrote_odbpp


def run_fab_command(
    args: argparse.Namespace,
    *,
    force_gerbers: bool | None = None,
    force_drill: bool | None = None,
    force_ipc2581: bool | None = None,
    force_odbpp: bool | None = None,
    ipc2581_override: Ipc2581Settings | None = None,
    odbpp_override: OdbppSettings | None = None,
    command_title: str = "Fabrication",
) -> int:
    """Shared execution entry point for `fab`, `gerbz`, and `ipc2581`."""
    if getattr(args, "init_config", False):
        return _cmd_init_fab_config(args)
    try:
        boards, resolution = resolve_fab_board_inputs(args, Path.cwd())
    except ValueError as error:
        log.error(str(error))
        return 1
    _log_configs(resolution)
    if not boards:
        log.error("No board written: the input names no PcbDoc that exists")
        return 1
    output_dir = (getattr(args, "output", None) or Path.cwd() / "output").resolve()
    force_gerbers, force_drill, force_ipc2581, force_odbpp = _apply_output_flags(
        args,
        force_gerbers=force_gerbers,
        force_drill=force_drill,
        force_ipc2581=force_ipc2581,
        force_odbpp=force_odbpp,
    )
    no_color = bool(getattr(args, "no_color", False))
    style = _FabStyle(color=_should_use_color(no_color))
    ui = CruncherUI(no_color=no_color)
    _render_fab_header(ui, command_title, boards, output_dir)
    model_cache = (
        None
        if getattr(args, "no_cache", False)
        else PcbSvgModelCache(directory=getattr(args, "cache_dir", None))
    )
    hlr_cache: AssemblyHlrCache | None = (
        _FabAssemblyHlrCache(model_cache) if model_cache is not None else None
    )
    try:
        failed, wrote_gerbers, wrote_ipc2581, wrote_odbpp = _execute_fab_boards(
            boards,
            output_dir,
            x2_override=False if getattr(args, "x1", False) else None,
            examples=int(getattr(args, "examples", DEFAULT_EXAMPLES)),
            force_gerbers=force_gerbers,
            force_drill=force_drill,
            force_ipc2581=force_ipc2581,
            force_odbpp=force_odbpp,
            altium_reference=bool(getattr(args, "altium_reference", False)),
            ipc2581_override=ipc2581_override,
            odbpp_override=odbpp_override,
            hlr_cache=hlr_cache,
            style=style,
            ui=ui,
        )
    finally:
        if model_cache is not None:
            model_cache.prune()
    _log_output_folders(
        output_dir,
        wrote_gerbers=wrote_gerbers,
        wrote_ipc2581=wrote_ipc2581,
        wrote_odbpp=wrote_odbpp,
        style=style,
    )
    return 1 if failed else 0


def _apply_output_flags(
    args: argparse.Namespace,
    *,
    force_gerbers: bool | None,
    force_drill: bool | None,
    force_ipc2581: bool | None,
    force_odbpp: bool | None,
) -> tuple[bool | None, bool | None, bool | None, bool | None]:
    if getattr(args, "no_gerbers", False):
        force_gerbers = False
    if getattr(args, "no_drill", False):
        force_drill = False
    if getattr(args, "ipc2581", False):
        force_ipc2581 = True
    if getattr(args, "odbpp", False):
        force_odbpp = True
    if getattr(args, "no_odbpp", False):
        force_odbpp = False
    return force_gerbers, force_drill, force_ipc2581, force_odbpp


def _log_output_folders(
    output_dir: Path,
    *,
    wrote_gerbers: bool,
    wrote_ipc2581: bool,
    wrote_odbpp: bool,
    style: _FabStyle,
) -> None:
    if wrote_gerbers:
        log.info(
            "Gerbers and reports in %s",
            style.path(str(output_dir / GERBER_FOLDER)),
        )
    if wrote_ipc2581:
        log.info(
            "IPC-2581 packages in %s",
            style.path(str(output_dir / IPC2581_FOLDER)),
        )
    if wrote_odbpp:
        log.info(
            "ODB++ packages in %s",
            style.path(str(output_dir / ODBPP_FOLDER)),
        )


def cmd_fab(args: argparse.Namespace) -> int:
    """Handle the fab subcommand: 0 when every board was written, 1 when one
    failed or there was no board to write."""
    return run_fab_command(args)


def add_common_fab_arguments(parser: argparse.ArgumentParser) -> None:
    """Attach shared file, output, config, font, and private test hook flags."""
    parser.add_argument(
        "file",
        nargs="?",
        help="PcbDoc or PrjPcb file (optional if auto-detected in CWD)",
    )
    parser.add_argument(
        "-o",
        "--output",
        type=Path,
        help="output directory (default: ./output)",
    )
    parser.add_argument(
        "--examples",
        type=int,
        default=DEFAULT_EXAMPLES,
        help=(
            "examples printed per layer and code of what is left out "
            f"(default {DEFAULT_EXAMPLES}; the report keeps every one)"
        ),
    )
    parser.add_argument(
        "--config",
        type=Path,
        help=(
            f"fab_config.a0 file (default: {FAB_CONFIG_FILENAME} beside the input); "
            "written as a template with the defaults when it does not exist"
        ),
    )
    parser.add_argument(
        "--init-config",
        action="store_true",
        help="write the configuration template (--config, else beside the input) and exit",
    )
    parser.add_argument(
        "--font-file",
        action="append",
        metavar="FILE",
        help="font file that counts as installed, added to fonts.files (repeatable)",
    )
    parser.add_argument(
        "--font-folder",
        action="append",
        metavar="FOLDER",
        help=(
            "folder whose font files, subfolders included, count as installed, "
            "added to fonts.folders (repeatable)"
        ),
    )
    parser.add_argument(
        "--standard-fonts-only",
        action="store_true",
        help="use the standard Windows fonts alone, not this machine's (fonts.standard_only)",
    )
    parser.add_argument(
        "--embedded-fonts-first",
        action="store_true",
        help="draw the board's embedded fonts first, not Altium's rule (fonts.policy)",
    )
    parser.add_argument(
        "--repour",
        action="store_true",
        help="recompute signal-layer polygon pours from semantic rules",
    )
    parser.add_argument(
        "--parameter-source",
        choices=("pcb_then_schematic", "pcb_only"),
        default=None,
        help=(
            "component parameter source policy for virtual layers: "
            "pcb_then_schematic (default; read .PcbDoc first and fall back to "
            "compiled .SchDoc parameters from the owning .PrjPcb) or pcb_only "
            "(read .PcbDoc parameters only)"
        ),
    )
    add_model_cache_arguments(parser)
    parser.add_argument(
        "--no-color",
        action="store_true",
        help="disable ANSI colors in console output",
    )
    parser.add_argument(
        "--installed-fonts-list", metavar="FILE", help=argparse.SUPPRESS
    )
    parser.add_argument("--output-moment", type=_output_moment, help=argparse.SUPPRESS)


def register_parser(subparsers: argparse._SubParsersAction) -> argparse.ArgumentParser:
    fab_parser = subparsers.add_parser(
        "fab",
        help="write configured fabrication outputs (Gerbers, NC drill, IPC-2581, ODB++) from an Altium PcbDoc/PrjPcb",
        description=(
            "Write each board's fabrication outputs configured in fab.jsonc: "
            "Gerbers and NC drill into <output>/gerbers/ (default: copper, mask, "
            "paste, silkscreen, keep-out .GKO, and board profile .GM; pad masters, "
            "drill guides/drawings, and mechanical layers off by default), "
            "optional IPC-2581B (.cvg) into <output>/ipc2581/, and optional "
            "ODB++Design v8.1u4 into <output>/odbpp/. Use `gerbz`, `ipc2581`, "
            "or `odbpp` for a single output."
        ),
        epilog=(
            "Examples:\n"
            "  altium-cruncher fab board.PcbDoc\n"
            "  altium-cruncher fab project.PrjPcb -o build/fab --ipc2581 --odbpp\n"
            "  altium-cruncher fab board.PcbDoc --x1 --examples 10\n"
            "  altium-cruncher fab board.PcbDoc --init-config\n"
            "  altium-cruncher fab board.PcbDoc --font-folder fonts --standard-fonts-only"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    add_common_fab_arguments(fab_parser)
    fab_parser.add_argument(
        "--x1",
        action="store_true",
        help="write plain Gerber (X1), without Gerber X2 attributes",
    )
    fab_parser.add_argument(
        "--ipc2581",
        action="store_true",
        help="also write an IPC-2581B (.cvg) package for this run",
    )
    odbpp_group = fab_parser.add_mutually_exclusive_group()
    odbpp_group.add_argument(
        "--odbpp",
        action="store_true",
        help="also write an ODB++Design v8.1u4 package into <output>/odbpp/ for this run",
    )
    odbpp_group.add_argument(
        "--no-odbpp",
        action="store_true",
        help="skip ODB++ output for this run even when enabled in fab.jsonc",
    )
    fab_parser.add_argument(
        "--no-gerbers",
        action="store_true",
        help="skip Gerber output for this run",
    )
    fab_parser.add_argument(
        "--no-drill",
        action="store_true",
        help="skip NC drill output for this run",
    )
    fab_parser.add_argument(
        "--altium-reference",
        action="store_true",
        help="enable Altium's full reference OutJob Gerber plot set (pad masters, drill films, mechanical 1..32)",
    )
    fab_parser.set_defaults(handler=cmd_fab)
    return fab_parser


__all__ = [
    "APPLICATION_BUILD",
    "GERBER_FOLDER",
    "IPC2581_FOLDER",
    "ODBPP_FOLDER",
    "REPORT_SUFFIX",
    "add_common_fab_arguments",
    "board_fab",
    "clean_odbpp_targets",
    "cmd_fab",
    "odbpp_kwargs_from_settings",
    "odbpp_output_feature_total",
    "register_parser",
    "resolve_fab_board_inputs",
    "run_fab_command",
    "selected_odbpp_virtual_layers",
]
