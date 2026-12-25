"""Command-scoped Fabs and Fab views, native workers, diagnostics and wall
timings.

Only register parameter-only variant copies as aliases. Geometry edits require
a new snapshot/job.
"""

from __future__ import annotations

import argparse
from collections.abc import Iterable, Mapping
from contextlib import AbstractContextManager
from dataclasses import dataclass
import json
import logging
from pathlib import Path
import time
from types import TracebackType
from typing import TYPE_CHECKING, Self

if TYPE_CHECKING:
    from altium_monkey.altium_pcbdoc import AltiumPcbDoc
    from altium_monkey.fab import ContextOptions, Fab, FabView

    from .altium_cruncher_pcb_designator_pads import DesignatorPads
    from .altium_cruncher_pcb_svg_component_layers import ComponentLayerSession
    from .pcb_board_region_envelope_index import BoardRegionEnvelopeIndex
    from .pcb_board_surface_appearance import BoardSurfaceAppearanceIndex
    from .pcb_svg_engine import SharedDrawing

from .pcb_svg_model_cache import PcbSvgModelCache
from .pcb_svg_workers import DEFAULT_WORKERS, PcbSvgNativeWorkers
from .toon_diagnostics import (
    ToonDiagnostic,
    ToonDiagnosticCollector,
    ToonWarningCategory,
)

log = logging.getLogger(__name__)


@dataclass
class _TimingFrame:
    row: dict[str, object]
    context: dict[str, object]
    children_seconds: float = 0.0


class _TimingMeasurement(AbstractContextManager[dict[str, object]]):
    """Record timings without asking a generator wrapper to mutate exceptions."""

    def __init__(
        self, job: PcbSvgRenderJob, stage: str, labels: dict[str, object]
    ) -> None:
        self._job = job
        self._stage = stage
        self._labels = labels
        self._parent: _TimingFrame | None = None
        self._frame: _TimingFrame | None = None
        self._started = 0.0

    def __enter__(self) -> dict[str, object]:
        job = self._job
        parent = job._frames[-1] if job._frames else None
        context = {**(parent.context if parent else {}), **self._labels}
        row: dict[str, object] = {
            "id": len(job.events),
            "parent_id": parent.row["id"] if parent else None,
            "stage": self._stage,
            **context,
            "cache": "none",
            "failed": False,
        }
        self._parent = parent
        self._frame = _TimingFrame(row, context)
        job.events.append(row)
        job._frames.append(self._frame)
        self._started = time.perf_counter()
        return row

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> bool:
        frame = self._frame
        assert frame is not None
        if exc_type is not None:
            frame.row["failed"] = True
        elapsed = time.perf_counter() - self._started
        self._job._frames.pop()
        if self._parent:
            self._parent.children_seconds += elapsed
        frame.row.update(
            seconds=elapsed,
            exclusive_seconds=max(0, elapsed - frame.children_seconds),
        )
        self._log(frame, elapsed)
        return False

    def _log(self, frame: _TimingFrame, elapsed: float) -> None:
        if self._stage in {"layer", "view", "variant"}:
            label = " / ".join(
                str(frame.context[key])
                for key in ("board", "variant", "view", "layer")
                if frame.context.get(key) is not None
            )
            log.debug(
                "Render timing %s: %s %.3fs (%s)",
                self._stage,
                label,
                elapsed,
                frame.row["cache"],
            )


class PcbSvgRenderJob:
    """Own snapshot aliases, Fabs and their views, native clients,
    diagnostics and timings."""

    def __init__(
        self,
        *,
        model_cache: PcbSvgModelCache | None = None,
        workers: int = 1,
        repour_polygons: bool = False,
    ) -> None:
        self.model_cache = model_cache
        self.repour_polygons = repour_polygons
        self.native_workers = PcbSvgNativeWorkers(workers)
        self.diagnostics = ToonDiagnosticCollector()
        self.events: list[dict[str, object]] = []
        self._frames: list[_TimingFrame] = []
        self._records: dict[int, object] = {}
        self._sources: dict[int, AltiumPcbDoc] = {}
        self._geometry_sources: dict[int, AltiumPcbDoc] = {}
        self._excluded: dict[int, frozenset[str]] = {}
        self._sessions: dict[int, ComponentLayerSession] = {}
        self.region_envelope_indexes: dict[int, BoardRegionEnvelopeIndex] = {}
        self.surface_appearance_indexes: dict[int, BoardSurfaceAppearanceIndex] = {}
        self._fabs: dict[tuple[int, tuple[tuple[str, str], ...]], Fab] = {}
        self._fab_projects: dict[int, Path] = {}
        self._shared_drawings: dict[int, SharedDrawing] = {}
        # The designators' pads of each query view, by its identity.
        self._designator_pads: dict[int, DesignatorPads] = {}
        # Each Fab's view as pcb-svg's layers and overlays read it.
        self._query_views: dict[int, FabView] = {}
        self._query_view_projects: dict[int, Path] = {}
        self._schematic_params_checked: set[int] = set()
        # The bytes of each model the overlays draw, by view, step and model,
        # read on first use (or why they could not be).
        self._overlay_models: dict[tuple[int, str | None, str], bytes | ValueError] = {}

    @classmethod
    def from_args(cls, args: argparse.Namespace) -> Self:
        return cls(
            model_cache=None
            if getattr(args, "no_cache", False)
            else PcbSvgModelCache(getattr(args, "cache_dir", None)),
            workers=getattr(args, "workers", DEFAULT_WORKERS),
            repour_polygons=bool(getattr(args, "repour", False)),
        )

    def finish(self) -> None:
        self.native_workers.close()
        log.debug(
            "SVG native workers: limit %d, started %d clients",
            self.native_workers.count,
            self.native_workers.started_clients,
        )
        if self.model_cache is not None:
            # Only this run's writes can take the cache past its bound, and
            # the trim walks every entry of the shared cache (1.3 s for 12,000
            # entries), so a run that wrote nothing skips it.
            if self.model_cache.counts["writes"]:
                self.model_cache.prune()
            log.debug("SVG disk cache: %s", self.model_cache.counts)

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.finish()

    def identity(self, value: object) -> int:
        self._records[id(value)] = value
        return id(value)

    def register_board(
        self,
        pcbdoc: AltiumPcbDoc,
        *,
        excluded_designators: frozenset[str] = frozenset(),
    ) -> None:
        """Prepare the union of selected populations, skipping DNP in all of them."""
        key = self.identity(pcbdoc)
        if key in self._excluded and self._excluded[key] != excluded_designators:
            raise ValueError("Cannot change prepared SVG population within a job")
        self._excluded[key] = excluded_designators

    def register_variant(self, pcbdoc: AltiumPcbDoc, source: AltiumPcbDoc) -> None:
        """The caller guarantees only component parameters differ from source."""
        if pcbdoc is not source:
            self._sources[self.identity(pcbdoc)] = self.source(source)

    def source(self, pcbdoc: AltiumPcbDoc) -> AltiumPcbDoc:
        return self._sources.get(self.identity(pcbdoc), pcbdoc)

    def geometry_source(self, pcbdoc: AltiumPcbDoc) -> AltiumPcbDoc:
        source = self.source(pcbdoc)
        return self._geometry_sources.get(self.identity(source), source)

    def fab(
        self,
        pcbdoc: AltiumPcbDoc,
        project_parameters: Mapping[str, str] | None = None,
        context: ContextOptions | None = None,
    ) -> Fab:
        """The board's Fab on its original source geometry; variant
        parameters select a separate Fab. ``context`` is the board's Fab
        context (``board_context``; by default the board's own project, as
        ``AltiumPcbDoc.fab`` finds it), drawn with ``project_parameters``
        over its project's."""

        source = self.geometry_source(pcbdoc)
        parameters = dict(project_parameters or {})
        key = self.identity(source), tuple(sorted(parameters.items()))
        if key not in self._fabs:
            options: ContextOptions = {**(context or {}), "parameters": parameters}
            fab_obj = source.fab(**options)
            if self.repour_polygons:
                fab_obj = fab_obj.with_repour_polygons(True)
            self._fabs[key] = fab_obj
        fab = self._fabs[key]
        project = (context or {}).get("project")
        if isinstance(project, (str, Path)) and str(project):
            self._fab_projects.setdefault(id(fab), Path(project))
        return fab

    def query_view(self, fab: Fab) -> FabView:
        """The Fab view pcb-svg's layers and overlays read, one per Fab, on
        its draw (so the board is drawn once): plotted, a panel's copies
        flattened, the variant as for fabrication."""
        key = id(fab)
        if key not in self._query_views:
            view = fab.view(geometry="plotted", copies="flatten", variant="fabrication")
            self._query_views[key] = view
            project = self._fab_projects.get(key)
            if project is not None:
                self._query_view_projects[id(view)] = project
        return self._query_views[key]

    def ensure_schematic_params(self, query: FabView) -> None:
        """Populate ``query``'s compiled schematic params from disk cache when enabled."""
        key = id(query)
        if key in self._schematic_params_checked or self.model_cache is None:
            return
        self._schematic_params_checked.add(key)
        draw = getattr(query, "_draw", None)
        if getattr(draw, "_schematic_params", None) is not None:
            return
        project = self._query_view_projects.get(key)
        if project is None:
            return
        from .pcb_svg_schematic_cache import ensure_cached_schematic_params

        ensure_cached_schematic_params(query, project, self.model_cache)

    def designator_pads(self, query: FabView) -> DesignatorPads:
        """The pads of a query view's components as the designators fit
        them, from its outer copper keys' lands, one reader for every
        session on the view."""
        from .altium_cruncher_pcb_designator_pads import DesignatorPads

        # Query views live as long as the job, so their identity is stable.
        key = id(query)
        if key not in self._designator_pads:
            self._designator_pads[key] = DesignatorPads(query)
        return self._designator_pads[key]

    def overlay_model_bytes(
        self, query: FabView, step: str | None, model: str
    ) -> bytes:
        """The bytes of one embedded STEP model the overlays draw, by its id
        in ``models()``: of the query view's board (``model_bytes``), or of
        the child board whose step ``step`` names (``child(step)``). Each is
        read once, on first use. Raises a ValueError where the board does not
        give them."""
        key = id(query), step, model
        if key not in self._overlay_models:
            try:
                with self.measure("overlay_models"):
                    found: bytes | ValueError = _model_board(query, step).model_bytes(
                        model
                    )
            except (LookupError, OSError, ValueError) as error:
                found = ValueError(f"model {model!r}: {error}")
            self._overlay_models[key] = found
        found = self._overlay_models[key]
        if isinstance(found, ValueError):
            raise found
        return found

    def shared_drawing(self, fab: Fab) -> SharedDrawing:
        """Canvases and variant-free drawings shared by every session on a Fab."""
        from .pcb_svg_engine import SharedDrawing

        # Fabs live as long as the job, so their identity is stable.
        key = id(fab)
        if key not in self._shared_drawings:
            self._shared_drawings[key] = SharedDrawing(
                designator_pads=self.designator_pads(self.query_view(fab)),
                ensure_schematic_params=self.ensure_schematic_params,
            )
        return self._shared_drawings[key]

    def components(self, pcbdoc: AltiumPcbDoc) -> ComponentLayerSession:
        """Return one component artwork session per source board for the job."""
        from .altium_cruncher_pcb_svg_component_layers import ComponentLayerSession

        # Variant copies share their source's geometry and prepared artwork.
        key = self.identity(self.geometry_source(pcbdoc))
        if key not in self._sessions:
            self._sessions[key] = ComponentLayerSession(
                self._excluded.get(key, frozenset()),
                cache=self.model_cache,
                workers=self.native_workers,
                diagnostic_sink=self.diagnose,
            )
        return self._sessions[key]

    def board_region_envelopes(
        self, query: FabView, pcbdoc: AltiumPcbDoc | None = None
    ) -> BoardRegionEnvelopeIndex:
        """Return one spatial envelope index of a board's regions, from its
        Fab view ``query``: one per source board for all variants and views
        of ``pcbdoc``, else one per view (a panel's child board's)."""

        from .pcb_board_region_envelope_index import BoardRegionEnvelopeIndex

        key = (
            self.identity(self.geometry_source(pcbdoc))
            if pcbdoc is not None
            else self.identity(query)
        )
        if key not in self.region_envelope_indexes:
            self.region_envelope_indexes[key] = BoardRegionEnvelopeIndex.from_view(
                query
            )
        return self.region_envelope_indexes[key]

    def board_surface_appearances(
        self, pcbdoc: AltiumPcbDoc, query: FabView
    ) -> BoardSurfaceAppearanceIndex:
        """Return one source-board region appearance index for all views,
        from the board's Fab view ``query``."""

        from .pcb_board_surface_appearance import BoardSurfaceAppearanceIndex

        key = self.identity(self.geometry_source(pcbdoc))
        if key not in self.surface_appearance_indexes:
            appearance_index = BoardSurfaceAppearanceIndex.from_view(
                query, self.board_region_envelopes(query, pcbdoc)
            )
            self.surface_appearance_indexes[key] = appearance_index
            for invalid in appearance_index.invalid_regions:
                self.diagnose(
                    code="board-region-appearance-unresolved",
                    category="region_resolution",
                    producer="altium-cruncher",
                    message=f"{invalid.name}: {invalid.reason}; using compatibility appearance",
                    detail={
                        "region_index": invalid.source_index,
                        "region_name": invalid.name,
                        "layerstack_id": invalid.layerstack_id,
                        "reason": invalid.reason,
                    },
                    occurrence_key=(
                        f"board-region-appearance:{key}:{invalid.source_index}"
                    ),
                    source_scoped=True,
                )
        return self.surface_appearance_indexes[key]

    def diagnose(
        self,
        *,
        code: str,
        category: ToonWarningCategory,
        producer: str,
        message: str,
        input: str | None = None,
        board: str | None = None,
        variant: str | None = None,
        view: str | None = None,
        component_designator: str | None = None,
        body_index: int | None = None,
        model_identity: str | None = None,
        detail: Mapping[str, object] | None = None,
        occurrence_key: str | None = None,
        source_scoped: bool = False,
    ) -> ToonDiagnostic:
        """Queue one nonfatal diagnostic using the active render context."""

        context = self._frames[-1].context if self._frames else {}
        return self.diagnostics.add(
            code=code,
            category=category,
            producer=producer,
            message=message,
            input=input,
            board=board or _optional_context(context, "board"),
            variant=(
                variant
                if variant is not None
                else None
                if source_scoped
                else _optional_context(context, "variant")
            ),
            view=(
                view
                if view is not None
                else None
                if source_scoped
                else _optional_context(context, "view")
            ),
            component_designator=component_designator,
            body_index=body_index,
            model_identity=model_identity,
            detail=detail,
            occurrence_key=occurrence_key,
        )

    def measure(
        self, stage: str, **labels: object
    ) -> AbstractContextManager[dict[str, object]]:
        return _TimingMeasurement(self, stage, labels)

    def write_timings(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps(
                {
                    "schema": "pcb.svg.timings.a0",
                    "clock": "wall",
                    "workers": self.native_workers.count,
                    "notes": "Parent times include children; exclusive_seconds subtracts measured children. Native waits are included. Variant/job totals include SVG file writing. Fab views last one job; model_cache describes optional persistent geometry/SVG reuse.",
                    "events": self.events,
                    "model_cache": None
                    if self.model_cache is None
                    else {
                        "directory": str(self.model_cache.directory),
                        "counts": self.model_cache.counts,
                        "read_seconds": self.model_cache.read_seconds,
                        "write_seconds": self.model_cache.write_seconds,
                    },
                },
                indent=2,
            ),
            encoding="utf-8",
        )


def _model_board(query: FabView, step: str | None) -> FabView:
    """The Fab view whose board holds a step's models."""
    board = query if step is None else query.child(step)
    if board is None:
        raise ValueError(f"no child board of step {step!r}")
    return board


def layer_side(token: str) -> str:
    for side in ("top", "bottom"):
        if token.startswith(side.upper()) or token.endswith("_" + side.upper()):
            return side
    return "board"


def _optional_context(context: Mapping[str, object], name: str) -> str | None:
    value = context.get(name)
    return None if value is None else str(value)


def view_side(tokens: Iterable[str]) -> str:
    sides = {layer_side(token) for token in tokens} - {"board"}
    return "both" if len(sides) > 1 else next(iter(sides), "board")
