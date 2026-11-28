"""Native harness braces and their actual ordered owned entries."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from types import MappingProxyType
from typing import TYPE_CHECKING

from altium_monkey._sch_managed_numeric import unchecked_i32
from altium_monkey._sch_source_admission import _SourceAdmission
from altium_monkey._sch_managed_matrix import NativeMatrixSession
from altium_monkey.altium_netlist_wire_connectivity import (
    altium_internal_tolerance_for_display_unit,
)
from altium_monkey.altium_record_sch__harness_connector import AltiumSchHarnessConnector
from altium_monkey.altium_record_sch__harness_entry import AltiumSchHarnessEntry
from altium_monkey.altium_record_sch__harness_type import AltiumSchHarnessType
from altium_monkey.altium_record_sch__port import AltiumSchPort
from altium_monkey.altium_record_sch__signal_harness import AltiumSchSignalHarness
from altium_monkey.altium_record_sch__wire import AltiumSchWire
from altium_monkey._sch_paint_source_context import _PaintSourceContext

from . import generated as dto
from ._errors import SchPaintError, SchPaintRenderError, _record_preparation_diagnostic
from ._producer import STORAGE_UNITS_PER_MIL

if TYPE_CHECKING:
    from ._diagnostics import SchPaintDiagnostic
from ._producer import SceneBuilder
from ._producer_connections import (
    EditorConnections,
    NativePoint,
    QualifiedEditorContacts,
    _fully_masked_wire_link_ids,
    port_points,
)
from ._producer_harness import (
    QualifiedHarnessBodyContext,
    qualify_document_harness_bodies,
)
from ._producer_harnessentry import (
    HarnessFrame,
    emit_harness_entry,
    emit_harness_type,
    harness_entry_point,
    harness_frame,
)
from ._producer_label import LabelPainter
from ._producer_nettext import NetTextPainter
from ._producer_pin import solid_brush
from ._producer_sheet import _NATIVE_ZOOM, _f32, _native_point_storage, _project
from ._producer_sheetowners import (
    SheetOwners,
    _on_wire,
)
from ._producer_wires import (
    EffectiveJunctionColors,
    EffectiveJunctionSettings,
    emit_junction_points,
    emit_native_line,
    native_stroke,
)

type HarnessChild = AltiumSchHarnessEntry | AltiumSchHarnessType
type ArcSpec = tuple[NativePoint, float, float]


@dataclass(frozen=True, slots=True)
class PreparedHarnessConnector:
    frame: HarnessFrame
    children: tuple[HarnessChild, ...]

    @property
    def painted_source_ids(self) -> frozenset[int]:
        return frozenset(
            (
                id(self.frame.source),
                *(id(child) for child in self.children if _child_has_items(child)),
            )
        )


@dataclass(frozen=True, slots=True)
class HarnessPortState:
    is_harness: bool
    color: int
    harness_type: str


@dataclass(frozen=True, slots=True)
class DocumentHarnesses:
    admission: _SourceAdmission
    owners: Mapping[int, PreparedHarnessConnector]
    bodies: QualifiedHarnessBodyContext
    ports: Mapping[int, HarnessPortState]
    connected_entries: frozenset[int]
    contacts: QualifiedEditorContacts


def prepare_document_harnesses(
    admission: _SourceAdmission,
    context: _PaintSourceContext,
    *,
    display_unit: int,
    sheet_owners: SheetOwners | None = None,
    display_crossovers: bool | None = None,
    active_masks: Sequence[tuple[int, int, int, int]] = (),
    _svg_diagnostics: list[SchPaintDiagnostic] | None = None,
    _svg_context: str = "",
    _diagnosed_source_ids: set[int] | None = None,
) -> DocumentHarnesses | None:
    sources = tuple(admission.admitted(admission.source_objects))
    owners = _prepare_owners(
        sources,
        admission,
        _svg_diagnostics=_svg_diagnostics,
        _svg_context=_svg_context,
        _diagnosed_source_ids=_diagnosed_source_ids,
    )
    if (
        not owners
        and not _has_stored_harness_ports(sources)
        and not any(type(source) is AltiumSchSignalHarness for source in sources)
    ):
        return None
    bodies = (
        qualify_document_harness_bodies(
            admission,
            context,
            display_crossovers=display_crossovers,
            _svg_diagnostics=_svg_diagnostics,
            _svg_context=_svg_context,
            _diagnosed_source_ids=_diagnosed_source_ids,
        )
        if sheet_owners is None
        else sheet_owners.harness_bodies
    )
    ports = prepare_harness_port_states(
        admission,
        bodies,
        display_unit=display_unit,
        owners=owners,
        active_masks=active_masks,
    )
    wires = tuple(source for source in sources if isinstance(source, AltiumSchWire))
    tolerance = altium_internal_tolerance_for_display_unit(display_unit)
    connected, contacts = _harness_contacts(
        admission,
        owners,
        bodies,
        wires,
        ports,
        tolerance,
        sheet_owners,
        active_masks=active_masks,
    )
    return DocumentHarnesses(
        admission,
        MappingProxyType(owners),
        bodies,
        ports,
        connected,
        contacts,
    )


def _has_stored_harness_ports(sources: Sequence[object]) -> bool:
    return any(
        isinstance(source, AltiumSchPort) and bool(source.harness_type)
        for source in sources
    )


def prepare_harness_port_states(
    admission: _SourceAdmission,
    bodies: QualifiedHarnessBodyContext,
    *,
    display_unit: int,
    owners: Mapping[int, PreparedHarnessConnector] | None = None,
    active_masks: Sequence[tuple[int, int, int, int]] = (),
) -> Mapping[int, HarnessPortState]:
    sources = tuple(admission.admitted(admission.source_objects))
    wires = tuple(source for source in sources if isinstance(source, AltiumSchWire))
    tolerance = altium_internal_tolerance_for_display_unit(display_unit)
    masked_harness_ids = _fully_masked_wire_link_ids(
        [body.source for body in bodies.bodies], active_masks, tolerance
    )
    types = _link_types(
        {} if owners is None else owners,
        bodies,
        tolerance,
        active_masks=active_masks,
        masked_harness_ids=masked_harness_ids,
    )
    return MappingProxyType(
        _prepare_ports(
            sources,
            bodies,
            wires,
            types,
            tolerance,
            active_masks=active_masks,
            masked_harness_ids=masked_harness_ids,
        )
    )


def _harness_contacts(
    admission: _SourceAdmission,
    owners: Mapping[int, PreparedHarnessConnector],
    bodies: QualifiedHarnessBodyContext,
    wires: tuple[AltiumSchWire, ...],
    ports: Mapping[int, HarnessPortState],
    tolerance: int,
    sheet_owners: SheetOwners | None,
    *,
    active_masks: Sequence[tuple[int, int, int, int]] = (),
) -> tuple[frozenset[int], QualifiedEditorContacts]:
    if sheet_owners is not None and sheet_owners.contacts is not None:
        if (
            sheet_owners.admission is not admission
            or sheet_owners.contacts.admission is not admission
        ):
            raise SchPaintRenderError(
                "render", "unsupported_direct_harness_contact_context"
            )
        connected = frozenset(
            identity
            for identity, state in (sheet_owners.entry_harness or {}).items()
            if state.connection is not None
        )
        return connected, sheet_owners.contacts
    connected = _connected_entries(
        owners, admission, bodies, wires, tolerance, active_masks=active_masks
    )
    from ._producer_contacts import prepare_editor_contacts

    contacts = prepare_editor_contacts(
        admission,
        connected_harness_entry_ids=connected,
        harness_port_ids=frozenset(
            identity for identity, state in ports.items() if state.is_harness
        ),
    )
    return connected, contacts


def _prepare_owners(
    sources: Sequence[object],
    admission: _SourceAdmission,
    *,
    _svg_diagnostics: list[SchPaintDiagnostic] | None = None,
    _svg_context: str = "",
    _diagnosed_source_ids: set[int] | None = None,
) -> dict[int, PreparedHarnessConnector]:
    result: dict[int, PreparedHarnessConnector] = {}
    for source in sources:
        if type(source) is not AltiumSchHarnessConnector:
            continue
        if _diagnosed_source_ids is not None and id(source) in _diagnosed_source_ids:
            continue
        try:
            result[id(source)] = _prepare_owner(source, admission)
        except SchPaintError as error:
            if _svg_diagnostics is None:
                raise
            _record_preparation_diagnostic(
                _svg_diagnostics,
                error,
                source,
                owner=admission.parent(source),
                source_objects=admission.source_objects,
                parents=admission.parent_by_source_id,
                context=_svg_context,
            )
            if _diagnosed_source_ids is not None:
                _diagnosed_source_ids.add(id(source))
    return result


def _prepare_ports(
    sources: Sequence[object],
    bodies: QualifiedHarnessBodyContext,
    wires: tuple[AltiumSchWire, ...],
    types: Mapping[int, str],
    tolerance: int,
    *,
    active_masks: Sequence[tuple[int, int, int, int]] = (),
    masked_harness_ids: frozenset[int] = frozenset(),
) -> dict[int, HarnessPortState]:
    return {
        id(source): _port_state(
            source,
            bodies,
            wires,
            types,
            tolerance,
            active_masks=active_masks,
            masked_harness_ids=masked_harness_ids,
        )
        for source in sources
        if isinstance(source, AltiumSchPort)
    }


def _connected_entries(
    owners: Mapping[int, PreparedHarnessConnector],
    admission: _SourceAdmission,
    bodies: QualifiedHarnessBodyContext,
    wires: tuple[AltiumSchWire, ...],
    tolerance: int,
    *,
    active_masks: Sequence[tuple[int, int, int, int]] = (),
) -> frozenset[int]:
    masked_harness_ids = _fully_masked_wire_link_ids(
        [body.source for body in bodies.bodies], active_masks, tolerance
    )
    result: set[int] = set()
    for owner in owners.values():
        for child in owner.children:
            if not isinstance(child, AltiumSchHarnessEntry):
                continue
            pt = harness_entry_point(child, owner.frame.source, admission)
            if active_masks and any(
                left < pt[0] < right and bottom < pt[1] < top
                for left, bottom, right, top in active_masks
            ):
                continue
            if (
                _connected_body(
                    pt,
                    bodies,
                    wires,
                    tolerance,
                    masked_harness_ids=masked_harness_ids,
                )
                is not None
            ):
                result.add(id(child))
    return frozenset(result)


def _prepare_owner(
    source: AltiumSchHarnessConnector, admission: _SourceAdmission
) -> PreparedHarnessConnector:
    if admission.parent(source) is not None:
        raise SchPaintRenderError("render", "unsupported_direct_harness_owner")
    children = tuple(
        _child(child, source, admission) for child in admission.children(source, ())
    )
    return PreparedHarnessConnector(harness_frame(source), children)


def _child(
    child: object, owner: AltiumSchHarnessConnector, admission: _SourceAdmission
) -> HarnessChild:
    if not isinstance(child, (AltiumSchHarnessEntry, AltiumSchHarnessType)):
        raise SchPaintRenderError("render", "unsupported_direct_harness_child")
    if admission.parent(child) is not owner or any(admission.children(child, ())):
        raise SchPaintRenderError("render", "unsupported_direct_harness_child")
    return child


def _owner_type(owner: PreparedHarnessConnector) -> str:
    fields = tuple(
        child for child in owner.children if isinstance(child, AltiumSchHarnessType)
    )
    if len(fields) != 1:
        return ""
    return fields[0].text


def _child_has_items(child: HarnessChild) -> bool:
    # Altium's geometry group drawing suppresses groups with no items or children.
    return not isinstance(child, AltiumSchHarnessType) or not child.is_hidden


def _link_types(
    owners: Mapping[int, PreparedHarnessConnector],
    bodies: QualifiedHarnessBodyContext,
    tolerance: int,
    *,
    active_masks: Sequence[tuple[int, int, int, int]] = (),
    masked_harness_ids: frozenset[int] = frozenset(),
) -> Mapping[int, str]:
    result: dict[int, str] = {}
    for body in bodies.bodies:
        if id(body.source) in masked_harness_ids:
            continue
        outputs = tuple(
            owner
            for owner in owners.values()
            if not (
                active_masks
                and any(
                    left < owner.frame.master[0] < right
                    and bottom < owner.frame.master[1] < top
                    for left, bottom, right, top in active_masks
                )
            )
            and _on_wire(owner.frame.master, body.source, tolerance)
        )
        # The first output on the harness supplies its type.
        if outputs and (inferred := _owner_type(outputs[0])):
            result[id(body.source)] = inferred
    return MappingProxyType(result)


def _connected_body(
    point: NativePoint,
    bodies: QualifiedHarnessBodyContext,
    wires: tuple[AltiumSchWire, ...],
    tolerance: int,
    *,
    masked_harness_ids: frozenset[int] = frozenset(),
) -> AltiumSchWire | None:
    matching = tuple(wire for wire in wires if _on_wire(point, wire, tolerance))
    actual = tuple(
        body.source
        for body in bodies.bodies
        if id(body.source) not in masked_harness_ids
        and any(body.source is wire for wire in matching)
    )
    # The first harness at the point links it, as Rust's contact pass does.
    return actual[0] if actual else None


def _port_state(
    source: AltiumSchPort,
    bodies: QualifiedHarnessBodyContext,
    wires: tuple[AltiumSchWire, ...],
    types: Mapping[int, str],
    tolerance: int,
    *,
    active_masks: Sequence[tuple[int, int, int, int]] = (),
    masked_harness_ids: frozenset[int] = frozenset(),
) -> HarnessPortState:
    origin, far = port_points(source)
    if active_masks and any(
        left < origin[0] < right
        and bottom < origin[1] < top
        and left < far[0] < right
        and bottom < far[1] < top
        for left, bottom, right, top in active_masks
    ):
        # A masked port is never treated as a harness object.
        return HarnessPortState(False, 15_187_117, source.harness_type)
    actual = tuple(
        _connected_body(
            point, bodies, wires, tolerance, masked_harness_ids=masked_harness_ids
        )
        for point in (origin, far)
    )
    # A port whose two ends touch different harnesses takes the first end's
    # harness, as Rust's contact pass does.
    links = tuple(link for link in actual if link is not None)
    if not links:
        return HarnessPortState(
            bool(source.harness_type), source.harness_color, source.harness_type
        )
    # The native IsHarnessObject flag is distinct from successful type inference.
    # Calculate(Port) keeps the stored type when output-only inference fails.
    return HarnessPortState(
        True, int(links[0].color or 0), types.get(id(links[0]), source.harness_type)
    )


def emit_harness_connector(
    builder: SceneBuilder,
    owner: PreparedHarnessConnector,
    prepared: DocumentHarnesses,
    labels: LabelPainter,
    text: NetTextPainter,
    connections: EditorConnections,
    links: Mapping[int, dto.SourceLink | None],
    *,
    junction_settings: EffectiveJunctionSettings | None,
    junction_colors: EffectiveJunctionColors | None,
    masked_colors: Mapping[int, int] | None = None,
) -> dict[int, str]:
    source = owner.frame.source
    occurrences = {id(source): builder.begin("source", links.get(id(source)))}
    owner_masked = None if masked_colors is None else masked_colors.get(id(source))
    _body(builder, owner.frame, effective_color=owner_masked)
    _junctions(
        builder, source, prepared, connections, junction_settings, junction_colors
    )
    for child in owner.children:
        if not _child_has_items(child):
            continue
        child_masked = None if masked_colors is None else masked_colors.get(id(child))
        occurrences[id(child)] = builder.begin("source", links.get(id(child)))
        if isinstance(child, AltiumSchHarnessEntry):
            point = harness_entry_point(child, source, prepared.admission)
            emit_harness_entry(
                builder, child, owner.frame, point, text, effective_color=child_masked
            )
            _junctions(
                builder,
                child,
                prepared,
                connections,
                junction_settings,
                junction_colors,
            )
        else:
            emit_harness_type(builder, child, labels, effective_color=child_masked)
        builder.end()
    builder.end()
    return occurrences


def _junctions(
    builder: SceneBuilder,
    source: AltiumSchHarnessConnector | AltiumSchHarnessEntry,
    prepared: DocumentHarnesses,
    connections: EditorConnections,
    settings: EffectiveJunctionSettings | None,
    colors: EffectiveJunctionColors | None,
) -> None:
    # The caller's connections retain the same full native contact admission.
    contacts = connections.editor_contacts
    if contacts is None or contacts.admission is not prepared.admission:
        raise SchPaintRenderError(
            "render", "unsupported_direct_harness_contact_context"
        )
    emit_junction_points(
        builder,
        contacts.hotspot_points(source),
        connections,
        junction_settings=settings,
        junction_colors=colors,
    )


def _body(
    builder: SceneBuilder,
    frame: HarnessFrame,
    *,
    effective_color: int | None = None,
) -> None:
    source = frame.source
    area = int(source.area_color or 0) if effective_color is None else effective_color
    line = int(source.color or 0) if effective_color is None else effective_color
    brush = solid_brush(area, 125)
    boundary = native_stroke(0, area)
    from msgspec.structs import replace

    boundary = replace(boundary, color=brush.color)
    pen = native_stroke(
        (0, 100_000, 300_000, 500_000)[int(source.line_width)], line
    )
    paints = (
        dto.PolygonFillPaint(brush=brush, fill_rule="alternate"),
        dto.StrokePaint(stroke=boundary),
    )
    _check_body(builder, paints, pen)
    points = _polygon(frame)
    realized = tuple(_project(_native_point_storage(*point)) for point in points)
    if len(realized) > 1 and realized[0] == realized[-1]:
        realized = realized[:-1]
    for paint in paints:
        builder.polygon(realized, paint)
    size = _f32(float(frame.radius) * 2.0 * _NATIVE_ZOOM) / STORAGE_UNITS_PER_MIL
    for center, start, end in _arcs(frame):
        builder.arc(
            _project(_native_point_storage(*center)),
            (size, size),
            start,
            (end - start) % 360.0,
            pen,
        )
    for first, second in _lines(frame):
        emit_native_line(builder, first, second, pen)


def _check_body(
    builder: SceneBuilder, paints: tuple[dto.PolygonPaint, ...], pen: dto.Stroke
) -> None:
    packet: tuple[dto.DrawPolygons | dto.DrawArc | dto.DrawLines, ...] = (
        *(
            dto.DrawPolygons(figures_mil=[], paint=paint, source=None, extensions={})
            for paint in paints
        ),
        *(
            (
                dto.DrawArc(
                    center_mil=[],
                    width_mil=0.0,
                    height_mil=0.0,
                    start_degree=0.0,
                    sweep_degree=90.0,
                    stroke=pen,
                    source=None,
                    extensions={},
                ),
            )
            * 4
        ),
        *((dto.DrawLines(points_mil=[], stroke=pen, source=None, extensions={}),) * 2),
    )
    builder.check_draw_packet(packet, point_count=38, has_bounds=True)


def _polygon(frame: HarnessFrame) -> tuple[NativePoint, ...]:
    x, y = frame.master
    r, p = frame.radius, frame.primary
    width, height = (
        (frame.height, frame.width) if frame.side >= 2 else (frame.width, frame.height)
    )
    offsets = (
        (width, p),
        (2 * r, p),
        (3 * r // 2, p - r // 8),
        (9 * r // 8, p - r // 2),
        (r, p - r),
        (r, 3 * r // 4),
        (3 * r // 4, r // 3),
        (r // 4, 0),
        (3 * r // 4, -(r // 3)),
        (r, -(3 * r // 4)),
        (r, p - height + r),
        (9 * r // 8, p - height + r // 2),
        (3 * r // 2, p - height + r // 8),
        (2 * r, p - height),
        (width, p - height),
    )
    points = tuple((unchecked_i32(x + dx), unchecked_i32(y + dy)) for dx, dy in offsets)
    if frame.side >= 2:
        with NativeMatrixSession() as matrix:
            points = matrix.rotate_at_runs(
                frame.master, 270 if frame.side == 2 else 90, (points,)
            )[0]
    if frame.side in (1, 2):
        points = tuple(
            (unchecked_i32(x - unchecked_i32(px - x)), py) for px, py in points
        )
    return points


def _arcs(frame: HarnessFrame) -> tuple[ArcSpec, ...]:
    x, y = frame.location
    mx, my = frame.master
    r, w, h = frame.radius, frame.width, frame.height
    definitions = (
        (
            ((x, my - r), 0.0, 90.0),
            ((x, my + r), 270.0, 0.0),
            ((x + 2 * r, y - r), 90.0, 180.0),
            ((x + 2 * r, y + r - h), 180.0, 270.0),
        ),
        (
            ((x + w, my - r), 90.0, 180.0),
            ((x + w, my + r), 180.0, 270.0),
            ((x + w - 2 * r, y - r), 0.0, 90.0),
            ((x + w - 2 * r, y + r - h), 270.0, 0.0),
        ),
        (
            ((mx - r, y), 270.0, 0.0),
            ((mx + r, y), 180.0, 270.0),
            ((x + r, y - 2 * r), 90.0, 180.0),
            ((x + w - r, y - 2 * r), 0.0, 90.0),
        ),
        (
            ((mx - r, my), 0.0, 90.0),
            ((mx + r, my), 90.0, 180.0),
            ((x + r, y - h + 2 * r), 180.0, 270.0),
            ((x + w - r, y - h + 2 * r), 270.0, 0.0),
        ),
    )
    return tuple(
        ((unchecked_i32(cx), unchecked_i32(cy)), start, end)
        for (cx, cy), start, end in definitions[frame.side]
    )


def _lines(frame: HarnessFrame) -> tuple[tuple[NativePoint, NativePoint], ...]:
    x, y = frame.location
    mx, my = frame.master
    r, w, h = frame.radius, frame.width, frame.height
    definitions = (
        (((x + r, y - r), (x + r, my + r)), ((x + r, my - r), (x + r, y + r - h))),
        (
            ((x + w - r, y - r), (x + w - r, my + r)),
            ((x + w - r, my - r), (x + w - r, y + r - h)),
        ),
        (((x + r, y - r), (mx - r, y - r)), ((mx + r, my - r), (x + w - r, y - r))),
        (
            ((x + r, y + r - h), (mx - r, y + r - h)),
            ((mx + r, y + r - h), (x + w - r, y + r - h)),
        ),
    )
    return tuple(
        ((unchecked_i32(ax), unchecked_i32(ay)), (unchecked_i32(bx), unchecked_i32(by)))
        for (ax, ay), (bx, by) in definitions[frame.side]
    )
