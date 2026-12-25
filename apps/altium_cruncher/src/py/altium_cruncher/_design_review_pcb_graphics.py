"""Prepare configured PCB outputs from the board's Fab view.

Each configured layer output and view is drawn by the Fab SVG writer
(``Fab.to_svg``) from the board's Fab view, in the writer's presentation:
its layers' keys in the order given, ``BOARD_OUTLINE`` and ``BOARD_CUTOUTS``
as the ``PROFILE`` key, ``DRILLS`` the holes; the configured mirror, clips,
metadata and scale. A token the view has no key for is reported unsupported.
Automatic layer outputs are the view's drawn layers that hold something.
The report is built from the view: each copper key's status, the clips, and
no emitted-element source links.
"""

from __future__ import annotations

from collections.abc import Collection, Sequence
from dataclasses import dataclass, field
import html
import json
import logging
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Literal

from altium_monkey.altium_pcb_layer_ref import PcbLayerRef
from altium_monkey.altium_schematic_contract import SchematicContractLimits

from ._design_review_inventory import PcbGraphicsRequest, ReviewPlan
from ._design_review_owner import PreparedReview, _PcbDesignContext
from ._design_review_pcb import _MissingBoard, _PreparedBoard
from ._design_review_publication import portable_output_path, replace_bundle_file
from .altium_cruncher_pcb_workflow import board_context
from .altium_cruncher_pcb_svg_config import (
    _apply_cli_overrides,
    PCB_SVG_CONFIG_FILENAME,
    PcbSvgConfig,
    PcbSvgViewConfig,
    resolve_pcb_svg_config,
)
from .config_json import load_json_config
from .contracts.generated.design_review_manifest import ReviewArtifactC2
from .contracts.generated import pcb_svg_report as wire
from .contracts.generated.pcb_svg_manifest import PcbSvgManifest
from .contracts.generated.public import decode_contract
from .pcb_svg_helpers import normalize_draw_order, safe_svg_id

if TYPE_CHECKING:
    from altium_monkey.fab import Fab, FabView
    from altium_monkey.fab_view_contracts.generated import FabDiagnostic


log = logging.getLogger(__name__)

# The view's layer roles an automatic layer output draws.
_DRAWN_ROLES = frozenset(
    {"conductor", "solder_mask", "paste", "silkscreen", "mechanical", "keepout"}
)
# The tokens the board's profile draws, and the holes' own.
_PROFILE_TOKENS = frozenset({"BOARD_OUTLINE", "BOARD_CUTOUTS"})
_PROFILE_KEY = "PROFILE"
_HOLES_KEY = "DRILLS"


@dataclass(frozen=True, slots=True)
class PcbReviewOptions:
    """Existing PCB presentation switches, applied once per child Design."""

    config: Path | None = None
    pcbdoc: str | None = None
    pcb_views: str | None = None
    pcb_layers: str | None = None
    pcb_svg_scale: float | None = None
    pcb_clean_output: bool = False
    pcb_export: str = "board"


@dataclass(frozen=True, slots=True)
class OutputRequest:
    """One configured layer output or view, with its config option paths."""

    kind: Literal["layer", "view"]
    name: str
    layers: tuple[str, ...]
    file: str
    option_path: str
    layer_option_paths: tuple[str, ...]
    group_id: str
    mirrored: bool
    view: PcbSvgViewConfig
    destination_error: str | None = None


@dataclass(frozen=True, slots=True)
class _RenderedOutput:
    request: OutputRequest
    outcome: wire.OutputOutcome
    svg: bytes | None = None
    _outcome_bytes: bytes = field(init=False, repr=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "_outcome_bytes", encode_pcb(self.outcome))


@dataclass(slots=True)
class _ReceiptOrigin:
    receipt: PcbGraphicsReceipt | None = None


@dataclass(frozen=True, slots=True)
class _ChildSettings:
    design: _PcbDesignContext
    config: PcbSvgConfig | None
    diagnostics: tuple[wire.BoardDiagnostic, ...]
    selected_paths: frozenset[str] | None
    config_path: Path


@dataclass(frozen=True, slots=True)
class PcbGraphicsReceipt:
    request: PcbGraphicsRequest
    design: _PcbDesignContext
    config_path: Path
    source: _PreparedBoard | _MissingBoard
    fab: Fab | None
    outputs: tuple[_RenderedOutput, ...]
    report: bytes
    index: bytes
    _origin: _ReceiptOrigin = field(repr=False, compare=False)

    def paths(self) -> tuple[str, ...]:
        return (
            self.request.file,
            self.request.diagnostics,
            *(
                row.outcome["file"]
                for row in self.outputs
                if row.outcome["status"] == "written"
            ),
        )

    def outcome(self) -> ReviewArtifactC2:
        if any(row.outcome["status"] == "written" for row in self.outputs):
            return {
                "kind": "pcb_graphics",
                "definition_ref": self.request.definition_ref,
                "document_path": self.request.document_path,
                "diagnostics": self.request.diagnostics,
                "status": "written",
                "file": self.request.file,
            }
        return {
            "kind": "pcb_graphics",
            "definition_ref": self.request.definition_ref,
            "document_path": self.request.document_path,
            "diagnostics": self.request.diagnostics,
            "status": "unavailable",
            "reason": "No configured PCB SVG output was written; see the PCB report.",
        }


def encode_pcb(value: object) -> bytes:
    return (
        json.dumps(value, indent=2, ensure_ascii=False, allow_nan=False).encode("utf-8")
        + b"\n"
    )


def prepare_pcb_graphics(
    owner: PreparedReview,
    plan: ReviewPlan,
    options: PcbReviewOptions,
) -> tuple[PcbGraphicsReceipt, ...]:
    """Resolve each actual child once before partitioning its prepared boards."""
    children: dict[str, _ChildSettings] = {}
    receipts: list[PcbGraphicsReceipt] = []
    for request in plan.pcb_graphics_requests:
        if request.definition_ref not in children:
            design = owner.pcb_design_context(request.definition_ref)
            config, diagnostics = _configuration(design, options)
            candidates = tuple(
                dict.fromkeys(
                    board.document_path
                    for definition in owner.compilation.to_dto().definitions
                    if definition.id == request.definition_ref
                    for board in definition.boards
                )
            )
            selected, selection_diagnostics = _select_child(design, candidates, config)
            children[request.definition_ref] = _ChildSettings(
                design,
                config,
                (*diagnostics, *selection_diagnostics),
                selected,
                (
                    options.config or design.entry_path.parent / PCB_SVG_CONFIG_FILENAME
                ).absolute(),
            )
        settings = children[request.definition_ref]
        source = owner._pcb_sources.sources[request.document_path]
        receipts.append(
            _prepare_board(
                request,
                settings.design,
                source,
                settings.config,
                settings.diagnostics,
                settings.config_path,
                settings.selected_paths,
            )
        )
    return tuple(receipts)


def _configuration(
    design: _PcbDesignContext, options: PcbReviewOptions
) -> tuple[PcbSvgConfig | None, tuple[wire.BoardDiagnostic, ...]]:
    path = options.config or design.entry_path.parent / PCB_SVG_CONFIG_FILENAME
    try:
        authored = load_json_config(path)
    except FileNotFoundError:
        if options.config is not None:
            return None, (
                {
                    "kind": "configuration_missing",
                    "severity": "error",
                    "message": f"Explicit PCB configuration is missing: {path}",
                },
            )
        config = PcbSvgConfig.default()
    except (OSError, ValueError) as error:
        return None, (
            {
                "kind": "configuration_invalid",
                "severity": "error",
                "message": f"PCB configuration cannot be read: {path}: {error}",
            },
        )
    else:
        try:
            config = resolve_pcb_svg_config(authored)
        except ValueError as error:
            return None, (
                {
                    "kind": "configuration_invalid",
                    "severity": "error",
                    "message": f"PCB configuration is invalid: {path}: {error}",
                },
            )
    try:
        _apply_cli_overrides(config, options)
    except ValueError as error:
        return None, (
            {
                "kind": "configuration_invalid",
                "severity": "error",
                "message": str(error),
            },
        )
    return config, ()


def _board_key(document: str) -> str:
    return PurePosixPath(document.replace("\\", "/")).stem


def _select_child(
    design: _PcbDesignContext, candidates: tuple[str, ...], config: PcbSvgConfig | None
) -> tuple[frozenset[str] | None, tuple[wire.BoardDiagnostic, ...]]:
    if config is None:
        return None, ()
    selector = str(config.global_options.pcbdoc or "").strip()
    if not selector:
        return frozenset(candidates), ()
    matches = tuple(
        path
        for path in candidates
        if _candidate_matches(Path(path), selector, design.entry_path.parent)
    )
    if len(matches) == 1:
        return frozenset(matches), ()
    detail = (
        f"PcbDoc '{selector}' not found. Available boards: {', '.join(Path(path).name for path in candidates)}"
        if not matches
        else f"PcbDoc selector '{selector}' matched multiple boards: {', '.join(Path(path).name for path in matches)}"
    )
    return None, (
        {
            "kind": "operation_failure",
            "severity": "error",
            "message": detail,
            "stage": "configuration",
            "failure_kind": "invalid_selection",
        },
    )


def _candidate_matches(candidate: Path, selector: str, project_dir: Path) -> bool:
    if (
        candidate.name.lower() == selector.lower()
        or candidate.stem.lower() == selector.lower()
    ):
        return True
    try:
        relative = (
            candidate.resolve().relative_to(project_dir.resolve()).as_posix().lower()
        )
    except ValueError:
        relative = ""
    if relative and relative == selector.replace("\\", "/").lower():
        return True
    selected = Path(selector)
    resolved = (
        selected.resolve()
        if selected.is_absolute()
        else (project_dir / selected).resolve()
    )
    return candidate.resolve() == resolved


def _source_wire(
    design: _PcbDesignContext, source: _PreparedBoard
) -> tuple[wire.BoardSource, list[wire.BoardDiagnostic]]:
    result: wire.BoardSource = {"document_revision_sha256": source.original_sha256}
    root = design.entry_path.absolute().parent
    path = source.read_path
    try:
        relative = path.relative_to(root)
    except ValueError:
        return result, [
            {
                "kind": "evidence_unavailable",
                "severity": "warning",
                "message": "PCB source is outside its actual child project root.",
                "evidence": "logical_source",
                "reason": "outside_project_root",
            }
        ]
    result["logical_source"] = {"root_path": str(root), "path": relative.as_posix()}
    return result, []


def _prepare_board(
    request: PcbGraphicsRequest,
    design: _PcbDesignContext,
    source: _PreparedBoard | _MissingBoard,
    config: PcbSvgConfig | None,
    initial_diagnostics: tuple[wire.BoardDiagnostic, ...],
    config_path: Path,
    selected_paths: frozenset[str] | None,
) -> PcbGraphicsReceipt:
    diagnostics = list(initial_diagnostics)
    source_wire = None
    fab = None
    outputs: list[_RenderedOutput] = []
    selection: Literal["selected", "not_selected", "unresolved"] = "unresolved"
    board = _board_key(request.document_path)
    if isinstance(source, _PreparedBoard):
        source_wire, evidence_diagnostics = _source_wire(design, source)
        diagnostics.extend(evidence_diagnostics)
    else:
        diagnostics.append(
            {
                "kind": "operation_failure",
                "severity": "error",
                "message": source.reason,
                "stage": "source",
                "failure_kind": "source_io",
            }
        )
    if config is not None and selected_paths is not None:
        selection = (
            "selected" if request.document_path in selected_paths else "not_selected"
        )
        if selection == "not_selected":
            diagnostics.append(
                {
                    "kind": "board_not_selected",
                    "severity": "info",
                    "message": "The configuration selects another prepared PCB document.",
                }
            )
        elif isinstance(source, _PreparedBoard):
            # The board's Fab through the Design's PrjPcb (else the PrjPcb
            # that lists the board), with the documented view options, as
            # every command draws a board (Rust
            # `design_review::pcb::board_context`). The Fab view draws
            # no variant's fitted states yet, so the board is drawn with
            # [No Variations] (`.VariantName` included), as an output job
            # with no variant draws it.
            if design.variant is not None:
                log.info(
                    "%s: the Design selects variant %r; the PCB is drawn with "
                    "[No Variations], the variant's fitted states not applied",
                    source.read_path.name,
                    design.variant,
                )
            context = board_context(design.entry_path, source.read_path)
            fab = source.document.fab(**context)
            view = fab.view(geometry="plotted", copies="flatten", variant="fabrication")
            requests = _output_requests(config, view, board)
            for output in requests:
                error = _destination_error(output)
                if error is not None:
                    diagnostics.append(
                        {
                            "kind": "invalid_output_destination",
                            "severity": "error",
                            "message": error,
                            "option_path": output.option_path,
                            "destination": output.file,
                        }
                    )
                outputs.append(_render_output(request, (fab, view), config, output))
    report: wire.PcbSvgReportA1 = {
        "schema": "pcb.svg.report.a1",
        "board": board,
        "document_path": request.document_path,
        "source": source_wire,
        "selection": selection,
        "outputs": [row.outcome for row in outputs],
        "diagnostics": diagnostics,
    }
    index = _index(board, design.entry_path.name, outputs)
    decode_contract("pcb_svg_report", report)
    decode_contract("pcb_svg_manifest", index)
    origin = _ReceiptOrigin()
    receipt = PcbGraphicsReceipt(
        request,
        design,
        config_path,
        source,
        fab,
        tuple(outputs),
        encode_pcb(report),
        encode_pcb(index),
        origin,
    )
    origin.receipt = receipt
    return receipt


# Planning ----------------------------------------------------------------------


def _output_requests(
    config: PcbSvgConfig, view: FabView, board: str
) -> list[OutputRequest]:
    """The configured layer outputs, then the configured views."""

    requests: list[OutputRequest] = []
    if config.layer_outputs.get("enabled", True):
        requests.extend(_layer_requests(config, view, board))
    requests.extend(_view_requests(config, board))
    return requests


def _layer_requests(
    config: PcbSvgConfig, view: FabView, board: str
) -> list[OutputRequest]:
    layer_outputs = config.layer_outputs
    layers = layer_outputs["layers"]
    if layers == "auto":
        layers = _automatic_tokens(view, config.global_options.show_empty_layers)
    special = layer_outputs["include_special_layers"]
    if not isinstance(layers, list) or not isinstance(special, list):
        raise TypeError("Resolved layer outputs must contain layer tokens")
    output_dir = layer_outputs["output_dir"]
    return [
        OutputRequest(
            "layer",
            str(token),
            (str(token), *map(str, special)),
            f"{output_dir}/{board}__{token}.svg",
            "/layer_outputs/output_dir",
            (
                "/layer_outputs/layers",
                *(
                    f"/layer_outputs/include_special_layers/{index}"
                    for index in range(len(special))
                ),
            ),
            f"pcb-svg-layer-{safe_svg_id(str(token).lower())}",
            False,
            PcbSvgViewConfig(
                name=f"layer_{token}",
                layers=[str(token), *map(str, special)],
                mirror=False,
            ),
        )
        for token in layers
    ]


def _automatic_tokens(view: FabView, show_empty: bool) -> list[str]:
    """The view's drawn layers, in the view's order, each that holds an
    item or a diagnostic (every one with ``show_empty``)."""

    tokens: list[str] = []
    for row in view.layers():
        if row.role not in _DRAWN_ROLES or row.key in tokens:
            continue
        try:
            PcbLayerRef.parse(row.key)
        except ValueError:
            continue
        if show_empty or _holds_something(view, row.key):
            tokens.append(row.key)
    return tokens


def _holds_something(view: FabView, key: str) -> bool:
    answer = view.layer(key)
    members = (answer.lands, answer.areas, answer.strokes, answer.clears)
    return any(isinstance(items, (list, tuple)) and items for items in members) or bool(
        view.diagnostics(key)
    )


def _view_requests(config: PcbSvgConfig, board: str) -> list[OutputRequest]:
    requests: list[OutputRequest] = []
    for ordinal, configured in enumerate(config.views):
        if not configured.enabled:
            continue
        mirror = (
            configured.mirror
            if configured.mirror is not None
            else config.global_options.mirror_bottom_view
            and any("BOTTOM" in token for token in configured.layers)
        )
        destination_error = None
        try:
            destination = configured.resolved_output_svg().format(
                board=_path_safe(board), view=_path_safe(configured.name)
            )
        except (KeyError, IndexError, ValueError) as error:
            destination = configured.resolved_output_svg()
            destination_error = f"Invalid configured output template: {error}"
        requests.append(
            OutputRequest(
                "view",
                configured.name,
                tuple(configured.layers),
                destination,
                f"/views/{ordinal}/output_svg",
                tuple(
                    f"/views/{ordinal}/layers/{index}"
                    for index in range(len(configured.layers))
                ),
                configured.resolved_group_id(),
                bool(mirror),
                configured,
                destination_error,
            )
        )
    return requests


def _path_safe(value: str) -> str:
    return value.replace("/", "_").replace("\\", "_")


def _destination_error(request: OutputRequest) -> str | None:
    if request.destination_error is not None:
        return request.destination_error
    try:
        portable_output_path(request.file)
    except ValueError as error:
        return str(error)
    return None


# Drawing -----------------------------------------------------------------------


def _render_output(
    board_request: PcbGraphicsRequest,
    board: tuple[Fab, FabView],
    config: PcbSvgConfig,
    request: OutputRequest,
) -> _RenderedOutput:
    """One output drawn by ``Fab.to_svg``, with its report from the view."""

    fab, view = board
    base: wire.UnavailableOutput = {
        "status": "unavailable",
        "kind": request.kind,
        "name": request.name,
        "layers": list(request.layers),
        "copper_products": [],
        "diagnostics": [],
        "source_links": [],
        "reason": "No supported configured component is available.",
    }
    error = _destination_error(request)
    if error is not None:
        base["diagnostics"].append(
            {
                "kind": "unsupported_option",
                "severity": "error",
                "message": f"Invalid portable configured destination {request.file!r}: {error}",
                "option_path": request.option_path,
                "effect": "output_unavailable",
            }
        )
        return _RenderedOutput(request, base)
    keys, diagnostics = _drawn_keys(view, request)
    group = _group_error(request.group_id)
    if group is not None:
        diagnostics.append(
            {
                "kind": "unsupported_option",
                "severity": "error",
                "message": group,
                "option_path": _group_path(request),
                "effect": "output_unavailable",
            }
        )
    if not keys or group is not None:
        base["diagnostics"] = diagnostics
        return _RenderedOutput(request, base)
    options = config.global_options
    from altium_monkey.fab.virtual import is_virtual_layer_key

    virtual_opts = None
    if any(is_virtual_layer_key(key) for key in keys):
        from .pcb_svg_virtual_options import build_pcb_svg_virtual_options

        styles = config.resolved_styles_for_view(request.view)
        virtual_opts, _ = build_pcb_svg_virtual_options(
            config,
            styles,
            view=request.view,
        )
    image = fab.to_svg(
        layers=keys,
        layer_colours=_layer_colours(keys),
        scale=options.svg_scale if options.svg_scale > 0 else 1.0,
        mirror=request.mirrored,
        clip_to_outline=options.clip_to_outline,
        clip_holes=options.clip_holes_from_copper,
        metadata=options.include_metadata,
        virtual_options=virtual_opts,
    )["board.svg"]
    diagnostics.extend(_writer_diagnostic(item) for item in image.diagnostics)
    diagnostics.append(
        {
            "kind": "evidence_unavailable",
            "severity": "warning",
            "message": "The Fab view states no emitted-element source locators.",
            "evidence": "svg_occurrence_links",
            "reason": "not_provided_by_operation",
        }
    )
    outcome: wire.WrittenOutput = {
        "status": "written",
        "kind": request.kind,
        "name": request.name,
        "layers": list(request.layers),
        "copper_products": _copper_products(view, keys),
        "clipping": _clipping(view, keys, options),
        "diagnostics": diagnostics,
        "source_links": [],
        "file": f"{board_request.output_dir}/{request.file}",
    }
    return _RenderedOutput(request, outcome, _grouped(image.text, request.group_id))


def _drawn_keys(
    view: FabView, request: OutputRequest
) -> tuple[list[str], list[wire.OutputDiagnostic]]:
    """The view's keys the output's tokens draw, in order, each once, and
    each token the view draws nothing of as unsupported."""

    present = {row.key for row in view.layers()}
    paths = dict(zip(request.layers, request.layer_option_paths, strict=True))
    keys: list[str] = []
    diagnostics: list[wire.OutputDiagnostic] = []
    for token in normalize_draw_order([token for token in request.layers if token]):
        key = _key_of(token, present)
        if key is None:
            diagnostics.append(
                _unsupported(token, paths.get(token, request.option_path))
            )
        elif key not in keys:
            keys.append(key)
    # The profile is the board itself, filled: it lies under the other layers.
    if _PROFILE_KEY in keys:
        keys.remove(_PROFILE_KEY)
        keys.insert(0, _PROFILE_KEY)
    return keys, diagnostics


def _layer_colours(keys: Sequence[str]) -> dict[str, str]:
    """Each layer key's Altium default colour, where its layer has one; the
    writer's default paint for any other key."""

    colours: dict[str, str] = {}
    for key in keys:
        try:
            legacy = PcbLayerRef.parse(key).legacy_layer
        except ValueError:
            continue
        if legacy is not None:
            colours[key] = legacy.default_color
    return colours


def _key_of(token: str, present: Collection[str]) -> str | None:
    if token in _PROFILE_TOKENS:
        return _PROFILE_KEY if _PROFILE_KEY in present else None
    if token == _HOLES_KEY:
        return _HOLES_KEY
    if token in present:
        return token
    from altium_monkey.fab.virtual import canonical_virtual_layer_key

    canonical = canonical_virtual_layer_key(token)
    if canonical is not None:
        return canonical
    return None


def _unsupported(token: str, option_path: str) -> wire.OutputDiagnostic:
    return {
        "kind": "unsupported_option",
        "severity": "warning",
        "message": f"The board's Fab view draws no layer {token}.",
        "option_path": option_path,
        "effect": "component_unavailable",
    }


def _group_error(identity: str) -> str | None:
    if not identity or any(
        ord(char) < 0x20 and char not in "\t\n\r" for char in identity
    ):
        return "Configured group_id must be nonempty XML-valid text."
    return None


def _group_path(request: OutputRequest) -> str:
    if request.kind == "view":
        return request.option_path.rsplit("/", 1)[0] + "/group_id"
    return "/layer_outputs/layers"


def _grouped(svg: str, group_id: str) -> bytes:
    """The writer's image with its drawing in the configured group."""

    root, _, rest = svg.partition("\n")
    body = rest.rstrip("\n")
    closing = "</svg>"
    if body.endswith(closing):
        body = body[: -len(closing)].rstrip("\n")
    # Numeric references keep the configured id's tabs and line breaks, which
    # attribute normalization would otherwise read as spaces.
    identity = (
        html.escape(group_id)
        .replace("\t", "&#9;")
        .replace("\n", "&#10;")
        .replace("\r", "&#13;")
    )
    text = f'{root}\n<g id="{identity}">\n{body}\n</g>\n{closing}\n'
    return text.encode("utf-8")


def _writer_diagnostic(item: object) -> wire.OutputDiagnostic:
    severity = str(getattr(item, "severity", "warning"))
    return {
        "kind": "fab_diagnostic",
        "severity": severity if severity in ("info", "warning", "error") else "warning",
        "message": str(getattr(item, "message", ""))
        or "The SVG writer left an item out.",
        "code": str(getattr(item, "code", "")) or "svg_item_not_written",
        "layer_token": None,
        "source": None,
        "selector": None,
        "receipt_context": None,
    }


# The report --------------------------------------------------------------------


def _copper_products(
    view: FabView, keys: Sequence[str]
) -> list[wire.CopperProductOutcome]:
    """Each copper key's status: incomplete where the view notes an error on
    it or on the board."""

    rows = {row.key: row for row in view.layers()}
    board = [item for item in view.diagnostics("board") if item.severity == "error"]
    products: list[wire.CopperProductOutcome] = []
    for key in keys:
        row = rows.get(key)
        if row is None or row.role != "conductor":
            continue
        errors = [
            item for item in view.diagnostics(key) if item.severity == "error"
        ] + board
        selector: wire.LayerSelector = {"layer_token": key, "context": None}
        products.append(
            {
                "selector": selector,
                "source_copper_status": "incomplete" if errors else "complete",
                "omitted_copper_facts": 0,
                "diagnostics": [_fab_diagnostic(item, selector) for item in errors],
            }
        )
    return products


def _fab_diagnostic(
    item: FabDiagnostic, selector: wire.LayerSelector | None
) -> wire.FabDiagnostic:
    layer = item.layer_key if isinstance(item.layer_key, str) else None
    return {
        "kind": "fab_diagnostic",
        "severity": item.severity,
        "message": item.message,
        "code": item.code,
        "layer_token": layer,
        "source": None,
        "selector": selector,
        "receipt_context": None,
    }


def _outline_clipping(
    view: FabView, outline: bool
) -> wire.ClippingOutcome:
    profile = view.profile()
    has_profile = profile is not None
    profile_status = _status(view, "profile") if has_profile else None
    contours = (1 + len(profile.cutouts)) if has_profile else 0
    if not outline:
        status: Literal["applied", "unavailable", "not_requested"] = "not_requested"
        reason: str | None = None
        cuts = 0
    elif has_profile:
        status = "applied"
        reason = None
        cuts = contours
    else:
        status = "unavailable"
        reason = "The board has no profile."
        cuts = 0
    return {
        "operation": "outline",
        "selector": None,
        "status": status,
        "source_holes_status": None,
        "source_profile_status": profile_status,
        "selected_known_cuts": cuts,
        "applied_cuts": cuts,
        "omitted_cuts": 0,
        "reason": reason,
        "diagnostics": [],
    }


def _holes_clipping(
    view: FabView, keys: Sequence[str], holes: bool
) -> wire.ClippingOutcome:
    cuts = _spanned_cuts(view, keys) if holes else 0
    return {
        "operation": "physical_holes",
        "selector": None,
        "status": "applied" if holes else "not_requested",
        "source_holes_status": _status(view, "holes"),
        "source_profile_status": None,
        "selected_known_cuts": cuts,
        "applied_cuts": cuts,
        "omitted_cuts": 0,
        "reason": None,
        "diagnostics": [],
    }


def _clipping(
    view: FabView, keys: Sequence[str], options: object
) -> list[wire.ClippingOutcome]:
    """The clip to the board's outline and the holes knocked out of copper,
    from the view's profile, holes and drill pairs."""

    outline = bool(getattr(options, "clip_to_outline", False))
    holes = bool(getattr(options, "clip_holes_from_copper", False))
    return [_outline_clipping(view, outline), _holes_clipping(view, keys, holes)]


def _status(view: FabView, scope: str) -> Literal["complete", "incomplete"]:
    errors = any(item.severity == "error" for item in view.diagnostics(scope))
    return "incomplete" if errors else "complete"


def _spanned_cuts(view: FabView, keys: Sequence[str]) -> int:
    """How many holes the drawn copper keys' drill pairs span, by key."""

    index = {
        row.key: int(row.copper_index)
        for row in view.layers()
        if isinstance(row.copper_index, int)
    }
    spans: dict[int, tuple[int, int]] = {}
    for pair in view.drill_pairs():
        ends = [index.get(key) for key in pair.span_keys]
        if None not in ends:
            low, high = sorted(int(end) for end in ends if end is not None)
            spans[int(pair.id)] = (low, high)
    cuts = 0
    for key in keys:
        at = index.get(key)
        if at is None:
            continue
        for hole in view.holes():
            span = spans.get(int(hole.drill_pair))
            if span is not None and span[0] <= at <= span[1]:
                cuts += 1
    return cuts


def _index(
    board: str, source_input: str, outputs: Sequence[_RenderedOutput]
) -> PcbSvgManifest:
    result: PcbSvgManifest = {
        "schema": "pcb.svg.manifest.a0",
        "board": board,
        "source_input": source_input,
        "layer_outputs": {},
        "views": {},
    }
    for row in outputs:
        if row.outcome["status"] != "written":
            continue
        request = row.request
        if request.kind == "layer":
            if request.name in result["layer_outputs"]:
                raise ValueError("Configured physical layer names must be unique")
            result["layer_outputs"][request.name] = {
                "file": request.file,
                "layers": list(request.layers),
                "group_id": request.group_id,
            }
        else:
            if request.name in result["views"]:
                raise ValueError("Configured view names must be unique")
            result["views"][request.name] = {
                "file": request.file,
                "layers": list(request.layers),
                "group_id": request.group_id,
                "mirrored": request.mirrored,
                "assembly_hlr_mode": request.view.assembly_hlr_mode,
            }
    return result


def publish_pcb_graphics(
    root: Path,
    receipt: PcbGraphicsReceipt,
    allowed: Collection[str],
    published: set[str],
    limits: SchematicContractLimits,
) -> None:
    """Publish only this operation's exact planned products; preserve predecessors."""
    from ._design_review_pcb_graphics_validation import check_pcb_graphics_receipt

    check_pcb_graphics_receipt(receipt, limits)
    for output in receipt.outputs:
        if output.outcome["status"] == "written":
            if output.svg is None:
                raise ValueError("Written PCB output requires its written image")
            replace_bundle_file(
                root, output.outcome["file"], output.svg, allowed_paths=allowed
            )
            published.add(output.outcome["file"])
    for path, raw in (
        (receipt.request.file, receipt.index),
        (receipt.request.diagnostics, receipt.report),
    ):
        replace_bundle_file(root, path, raw, allowed_paths=allowed)
        published.add(path)
