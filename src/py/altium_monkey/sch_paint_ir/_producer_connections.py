"""Request-local editor connection occurrences and port presentation state."""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from typing import Literal

from altium_monkey._sch_source_admission import _SourceAdmission
from altium_monkey.altium_record_sch__component import AltiumSchComponent
from altium_monkey.altium_record_sch__pin import AltiumSchPin
from altium_monkey.altium_record_sch__power_port import AltiumSchPowerPort
from altium_monkey.altium_record_sch__parameter import AltiumSchParameter
from altium_monkey.altium_record_sch__sheet_entry import AltiumSchSheetEntry
from altium_monkey.altium_record_sch__harness_connector import AltiumSchHarnessConnector
from altium_monkey.altium_record_sch__harness_entry import AltiumSchHarnessEntry
from altium_monkey.altium_record_sch__sheet_symbol import AltiumSchSheetSymbol

from altium_monkey.altium_netlist_single_sheet import _parse_bus_range
from altium_monkey.altium_netlist_wire_connectivity import (
    WireGeometryIndex,
    _full_points_connected,
    _StoredPoint,
    altium_internal_tolerance_for_display_unit,
    point_on_segment_with_frac,
)
from altium_monkey.altium_record_sch__bus import AltiumSchBus
from altium_monkey.altium_record_sch__bus_entry import AltiumSchBusEntry
from altium_monkey.altium_record_sch__cross_sheet_connector import (
    AltiumSchCrossSheetConnector,
)
from altium_monkey.altium_record_sch__net_label import AltiumSchNetLabel
from altium_monkey.altium_record_sch__port import AltiumSchPort
from altium_monkey.altium_record_sch__signal_harness import AltiumSchSignalHarness
from altium_monkey.altium_record_sch__wire import AltiumSchWire
from altium_monkey.altium_record_types import CoordPoint, SchGraphicalObject

from ._errors import SchPaintRenderError

type NativePoint = tuple[int, int]
type ContactObject = (
    SchGraphicalObject
    | AltiumSchSheetEntry
    | AltiumSchPin
    | AltiumSchHarnessEntry
    | AltiumSchParameter
)
type PortEnd = Literal["none", "origin", "extremity", "both"]
type ContactRole = Literal[
    "placed_pin",
    "power",
    "port",
    "cross_sheet",
    "sheet_entry",
    "harness_entry",
    "harness_output",
]
type ContactArray = Literal["wire", "bus"]
type ContactSource = (
    AltiumSchPin
    | AltiumSchPowerPort
    | AltiumSchPort
    | AltiumSchCrossSheetConnector
    | AltiumSchSheetEntry
    | AltiumSchHarnessConnector
    | AltiumSchHarnessEntry
)
type _OccurrenceKey = tuple[Literal["segment", "pin"], int, int, bool]
type ElectricalSource = (
    AltiumSchNetLabel
    | AltiumSchCrossSheetConnector
    | AltiumSchPort
    | AltiumSchWire
    | AltiumSchBusEntry
)


def native_point(point: CoordPoint) -> NativePoint:
    """Compose an imported coordinate without a mil/float intermediate."""
    return point.x * 100_000 + point.x_frac, point.y * 100_000 + point.y_frac


def _stored(point: NativePoint) -> _StoredPoint:
    x, x_frac = divmod(point[0], 100_000)
    y, y_frac = divmod(point[1], 100_000)
    return _StoredPoint((x, y, x_frac, y_frac))


def port_points(source: AltiumSchPort) -> tuple[NativePoint, NativePoint]:
    origin = native_point(source.location)
    width = source.width * 100_000 + source._width_frac
    if int(source.style) >= 4:
        return origin, (origin[0], origin[1] + width)
    return origin, (origin[0] + width, origin[1])


def hot_spots(source: ElectricalSource) -> tuple[NativePoint, ...]:
    """Retain HotSpotsFinder's per-object point order."""
    if isinstance(source, AltiumSchWire):
        return tuple(native_point(point) for point in source.points)
    if isinstance(source, AltiumSchPort):
        return port_points(source)
    if isinstance(source, AltiumSchBusEntry):
        return native_point(source.location), native_point(source.corner)
    return (native_point(source.location),)


@dataclass(frozen=True, slots=True)
class JunctionState:
    count: int
    size: int
    manual: bool = False


@dataclass(frozen=True, slots=True)
class _Segment:
    owner: int
    index: int
    start: NativePoint
    end: NativePoint
    size: int


@dataclass(frozen=True, slots=True)
class NativeContact:
    """One actual native model pin, independent of body presentation."""

    source: ContactSource
    owner: AltiumSchComponent | AltiumSchSheetSymbol | AltiumSchHarnessConnector | None
    endpoint: int
    point: NativePoint
    role: ContactRole
    array: ContactArray


@dataclass(frozen=True, slots=True)
class QualifiedEditorContacts:
    """Mask-independent contacts and ordered request-local hotspot facts."""

    admission: _SourceAdmission
    contacts: tuple[NativeContact, ...]
    manual_points: frozenset[NativePoint]
    local_hotspots: Mapping[int, tuple[NativePoint, ...]]
    hotspot_children: Mapping[int, tuple[ContactObject, ...]]

    def hotspot_points(self, source: ContactObject) -> Iterator[NativePoint]:
        """Stream child-before-self occurrences without location deduplication."""
        pending: list[tuple[ContactObject, bool]] = [(source, False)]
        while pending:
            current, emit_self = pending.pop()
            source_id = id(current)
            if source_id not in self.local_hotspots:
                raise SchPaintRenderError(
                    "render", "unsupported_direct_contact_hotspots"
                )
            if emit_self:
                yield from self.local_hotspots[source_id]
            else:
                pending.append((current, True))
                pending.extend(
                    (child, False)
                    for child in reversed(self.hotspot_children.get(source_id, ()))
                )

    def component_pin_contacts(
        self, owner: AltiumSchComponent
    ) -> Iterator[NativeContact]:
        """Return actual model-visible pin endpoints for the owner's mask pass."""
        return (
            contact
            for contact in self.contacts
            if contact.role == "placed_pin" and contact.owner is owner
        )


class EditorConnections:
    """Project managed editor occurrences without changing parsed sources."""

    def __init__(
        self,
        sources: Sequence[SchGraphicalObject],
        *,
        display_unit: int,
        contacts: QualifiedEditorContacts | None = None,
        masked_source_ids: frozenset[int] | None = None,
        active_directive_ids: frozenset[int] | None = None,
        active_masks: Sequence[tuple[int, int, int, int]] = (),
    ) -> None:
        _require_contact_context(contacts, masked_source_ids, active_directive_ids)
        self._contacts = contacts
        self._masked_source_ids = masked_source_ids
        self._active_directive_ids = active_directive_ids
        self._active_masks = tuple(active_masks)
        wires, buses, harnesses = _partition_wires(sources)
        self._tolerance = altium_internal_tolerance_for_display_unit(display_unit)
        manual_points = contacts.manual_points if contacts is not None else frozenset()
        masked_wire_ids = _fully_masked_wire_link_ids(
            wires,
            self._active_masks,
            self._tolerance,
            manual_points=manual_points,
        )
        masked_bus_ids = _fully_masked_wire_link_ids(
            buses, self._active_masks, self._tolerance
        )
        masked_harness_ids = _fully_masked_wire_link_ids(
            harnesses, self._active_masks, self._tolerance
        )
        self._wire_index = WireGeometryIndex(
            [wire for wire in wires if id(wire) not in masked_wire_ids]
        )
        self._bus_index = WireGeometryIndex(
            [bus for bus in buses if id(bus) not in masked_bus_ids]
            + [h for h in harnesses if id(h) not in masked_harness_ids]
        )
        self._sources = tuple(sources)
        self._stored_points: dict[NativePoint, _StoredPoint] = {}
        self._states: dict[bool, dict[NativePoint, JunctionState]] = {}
        self._segments = {
            False: _segments(wires),
            True: _segments([*buses, *harnesses]),
        }
        self._segment_bounds = {
            segment: (
                min(segment.start[0], segment.end[0]),
                min(segment.start[1], segment.end[1]),
                max(segment.start[0], segment.end[0]),
                max(segment.start[1], segment.end[1]),
            )
            for segments in self._segments.values()
            for segment in segments
        }
        for bus in (False, True):
            self._states[bus] = self._collect(bus)

    def junction(self, point: NativePoint, *, bus: bool) -> JunctionState | None:
        return self._states[bus].get(point)

    def manual_junctions(self) -> Iterator[NativePoint]:
        """Yield eligible manual wire locations in native ConnectionsArray order."""
        yield from sorted(
            point
            for point, state in self._states[False].items()
            if state.manual and state.count >= 3
        )

    @property
    def editor_contacts(self) -> QualifiedEditorContacts | None:
        """The actual provider retained by this request's native occurrence map."""
        return self._contacts

    def connected_end(self, port: AltiumSchPort) -> PortEnd:
        """Follow the scalar-first, bus-second order of Altium's port
        connected-ends calculation."""
        if self._contacts is not None and id(port) in (self._masked_source_ids or ()):
            return "none"
        if port.harness_type:
            return self._harness_connected_end(port)
        points = port_points(port)
        bus = _parse_bus_range(port.name) is not None
        connected = tuple(self._connected(point, bus, port) for point in points)
        if not bus and not any(connected):
            connected = tuple(self._connected(point, True, port) for point in points)
        return _connected_end(connected[0], connected[1])

    def _harness_connected_end(self, port: AltiumSchPort) -> PortEnd:
        first, second = port_points(port)
        return _connected_end(
            self._connected(first, True, port), self._connected(second, True, port)
        )

    def _connected(self, point: NativePoint, bus: bool, port: AltiumSchPort) -> bool:
        # Unmasked wire/bus/harness link connects; empty link inside a CompileMask
        # is masked; otherwise fall back to direct pin contacts.
        index = self._bus_index if bus else self._wire_index
        precise = self._stored_point(point)
        key = (precise.x, precise.y, precise.x_frac, precise.y_frac)
        if index.find_wire_connections_for_break_point(key, self._tolerance):
            return True
        if self._active_masks and any(
            left < point[0] < right and bottom < point[1] < top
            for left, bottom, right, top in self._active_masks
        ):
            return False
        if self._contacts is not None and self._qualified_pin_at(point, bus, port):
            return True
        return any(
            self._direct_contact(point, source, bus, port) for source in self._sources
        )

    def _direct_contact(
        self,
        point: NativePoint,
        source: SchGraphicalObject,
        bus: bool,
        port: AltiumSchPort,
    ) -> bool:
        if self._contacts is not None:
            return self._qualified_direct_contact(point, source, bus, port)
        if source is port:
            return False
        if isinstance(source, AltiumSchPort):
            return (_parse_bus_range(source.name) is not None) == bus and any(
                self._equal(point, candidate) for candidate in port_points(source)
            )
        if isinstance(source, AltiumSchNetLabel):
            return (_parse_bus_range(source.text) is not None) == bus and self._equal(
                point, native_point(source.location)
            )
        if isinstance(source, AltiumSchCrossSheetConnector):
            return not bus and self._equal(point, native_point(source.location))
        return False

    def _equal(self, first: NativePoint, second: NativePoint) -> bool:
        return _full_points_connected(
            self._stored_point(first), self._stored_point(second), self._tolerance
        )

    def _stored_point(self, point: NativePoint) -> _StoredPoint:
        stored = self._stored_points.get(point)
        if stored is None:
            # Cache the exact value, never the mutable object's identity. All
            # consumers read these private snapshots without modifying them.
            stored = _stored(point)
            self._stored_points[point] = stored
        return stored

    def _segment_endpoint(self, point: NativePoint, segment: _Segment) -> bool:
        """Altium's section endpoint test: within tolerance of an end is that end."""
        if point == segment.start or point == segment.end:
            return True
        return self._tolerance > 0 and (
            self._equal(point, segment.start) or self._equal(point, segment.end)
        )

    def _within_segment_bounds(self, point: NativePoint, segment: _Segment) -> bool:
        left, bottom, right, top = self._segment_bounds[segment]
        width = max(0, self._tolerance)
        # This inclusive box only rejects points the unchanged native predicate
        # cannot accept; its diagonal boundary and distance rules still decide.
        return (
            left - width <= point[0] <= right + width
            and bottom - width <= point[1] <= top + width
        )

    def _collect(self, bus: bool) -> dict[NativePoint, JunctionState]:
        if self._contacts is not None:
            return self._qualified_collect(bus)
        # ConnectionInfo equality includes owner segment and first occurrence.
        # A midpoint contributes two distinct records, not one flattened net.
        occurrences: dict[NativePoint, dict[tuple[int, int, bool], int]] = {}
        segments = self._segments[bus]
        for segment in segments:
            for point in (segment.start, segment.end):
                _add(occurrences, point, segment, True)
        contacts = self._pin_contacts(bus)
        for point, owner, pin in contacts:
            occurrences.setdefault(point, {})[(owner, pin, True)] = 0
        candidates = set(occurrences)
        # Cross-sheet pins may touch either segment kind; their own occurrence
        # remains in the scalar array (AnalyzeConnectionBetweenPinBaseAndSegment).
        candidates.update(
            native_point(source.location)
            for source in self._sources
            if isinstance(source, AltiumSchCrossSheetConnector)
        )
        for point in candidates:
            self._midpoints(point, segments, occurrences)
        return {
            point: JunctionState(len(values), max(values.values()))
            for point, values in occurrences.items()
        }

    def _pin_contacts(self, bus: bool) -> list[tuple[NativePoint, int, int]]:
        result: list[tuple[NativePoint, int, int]] = []
        for source in self._sources:
            if isinstance(source, AltiumSchPort):
                if (_parse_bus_range(source.name) is not None) == bus:
                    for index, point in enumerate(port_points(source)):
                        result.append((point, id(source), -index - 1))
            elif isinstance(source, AltiumSchCrossSheetConnector) and not bus:
                result.append((native_point(source.location), id(source), -1))
        # NetLabels add spatial locations, not ConnectionInfo; bus-entry pins
        # are excluded by Altium's pin connection analysis.
        return result

    def _midpoints(
        self,
        point: NativePoint,
        segments: tuple[_Segment, ...],
        occurrences: dict[NativePoint, dict[tuple[int, int, bool], int]],
    ) -> None:
        precise: _StoredPoint | None = None
        for segment in segments:
            if self._segment_endpoint(point, segment):
                continue
            if not self._within_segment_bounds(point, segment):
                continue
            if precise is None:
                precise = self._stored_point(point)
            if point_on_segment_with_frac(
                precise,
                self._stored_point(segment.start),
                self._stored_point(segment.end),
                self._tolerance,
            ):
                _add(occurrences, point, segment, True)
                _add(occurrences, point, segment, False)

    def _qualified_direct_contact(
        self,
        point: NativePoint,
        source: SchGraphicalObject,
        bus: bool,
        port: AltiumSchPort,
    ) -> bool:
        assert self._contacts is not None
        if source is port or id(source) in (self._masked_source_ids or ()):
            return False
        if isinstance(source, AltiumSchNetLabel):
            return (_parse_bus_range(source.text) is not None) == bus and self._equal(
                point, native_point(source.location)
            )
        if not bus and id(source) in (self._active_directive_ids or ()):
            return self._equal(point, native_point(source.location))
        return False

    def _qualified_pin_at(
        self, point: NativePoint, bus: bool, port: AltiumSchPort
    ) -> bool:
        assert self._contacts is not None
        return any(
            contact.source is not port
            and id(contact.source) not in (self._masked_source_ids or ())
            and not (
                contact.role == "harness_output"
                and self._active_masks
                and any(
                    left < contact.point[0] < right and bottom < contact.point[1] < top
                    for left, bottom, right, top in self._active_masks
                )
            )
            and (contact.array == "bus") == bus
            and self._equal(point, contact.point)
            for contact in self._contacts.contacts
        )

    def _qualified_collect(self, bus: bool) -> dict[NativePoint, JunctionState]:
        assert self._contacts is not None
        occurrences: dict[NativePoint, dict[_OccurrenceKey, int]] = {}
        segments = self._segments[bus]
        candidates = _qualified_entries(self._contacts, bus, segments, occurrences)
        for point in candidates:
            self._qualified_midpoints(point, segments, occurrences)
        return {
            point: JunctionState(
                len(values),
                max(values.values()),
                not bus and point in self._contacts.manual_points,
            )
            for point, values in occurrences.items()
        }

    def _qualified_midpoints(
        self,
        point: NativePoint,
        segments: tuple[_Segment, ...],
        occurrences: dict[NativePoint, dict[_OccurrenceKey, int]],
    ) -> None:
        precise: _StoredPoint | None = None
        for segment in segments:
            if self._segment_endpoint(point, segment):
                continue
            if not self._within_segment_bounds(point, segment):
                continue
            if precise is None:
                precise = self._stored_point(point)
            if point_on_segment_with_frac(
                precise,
                self._stored_point(segment.start),
                self._stored_point(segment.end),
                self._tolerance,
            ):
                _add_qualified(occurrences, point, segment, True)
                _add_qualified(occurrences, point, segment, False)


def _require_contact_context(
    contacts: QualifiedEditorContacts | None,
    masked_source_ids: frozenset[int] | None,
    active_directive_ids: frozenset[int] | None,
) -> None:
    if contacts is None:
        if masked_source_ids is not None or active_directive_ids is not None:
            raise SchPaintRenderError("render", "unsupported_direct_contact_context")
        return
    if masked_source_ids is None or active_directive_ids is None:
        raise SchPaintRenderError("render", "unsupported_direct_contact_context")
    source_ids = {
        id(source)
        for source in contacts.admission.admitted(contacts.admission.source_objects)
    }
    if not (masked_source_ids | active_directive_ids) <= source_ids:
        raise SchPaintRenderError("render", "unsupported_direct_contact_context")


def _contact_midpoint_eligible(contact: NativeContact, bus: bool) -> bool:
    if contact.role in ("sheet_entry", "harness_entry", "harness_output"):
        return False
    if contact.role in ("power", "cross_sheet"):
        return True
    if contact.role == "placed_pin" and bus:
        return False
    return (contact.array == "bus") == bus


def _qualified_entries(
    contacts: QualifiedEditorContacts,
    bus: bool,
    segments: tuple[_Segment, ...],
    occurrences: dict[NativePoint, dict[_OccurrenceKey, int]],
) -> set[NativePoint]:
    """Add segment-end and PinBase entries; return the candidate points."""
    candidates: set[NativePoint] = set()
    for segment in segments:
        for point in (segment.start, segment.end):
            _add_qualified(occurrences, point, segment, True)
            candidates.add(point)
    for contact in contacts.contacts:
        if (contact.array == "bus") == bus:
            occurrences.setdefault(contact.point, {})[
                ("pin", id(contact.source), contact.endpoint, True)
            ] = 0
        if _contact_midpoint_eligible(contact, bus):
            candidates.add(contact.point)
    if not bus:
        # A locked junction location links the wires passing through it
        # (Altium's manual junction state update), so it is a candidate point too.
        candidates.update(contacts.manual_points)
    return candidates


def _add_qualified(
    occurrences: dict[NativePoint, dict[_OccurrenceKey, int]],
    point: NativePoint,
    segment: _Segment,
    first: bool,
) -> None:
    occurrences.setdefault(point, {})[
        ("segment", segment.owner, segment.index, first)
    ] = segment.size


def _partition_wires(
    sources: Sequence[SchGraphicalObject],
) -> tuple[
    list[AltiumSchWire], list[AltiumSchBus], list[AltiumSchSignalHarness]
]:
    wires: list[AltiumSchWire] = []
    buses: list[AltiumSchBus] = []
    harnesses: list[AltiumSchSignalHarness] = []
    for source in sources:
        if type(source) is AltiumSchSignalHarness:
            assert isinstance(source, AltiumSchSignalHarness)
            harnesses.append(source)
        elif isinstance(source, AltiumSchBus):
            buses.append(source)
        elif isinstance(source, AltiumSchWire):
            wires.append(source)
    return wires, buses, harnesses


def _segments(wires: Iterable[AltiumSchWire]) -> tuple[_Segment, ...]:
    result: list[_Segment] = []
    for wire in wires:
        points: list[NativePoint] = []
        for point in wire.points:
            native = native_point(point)
            if not points or native != points[-1]:
                points.append(native)
        for index, (start, end) in enumerate(zip(points, points[1:])):
            result.append(_Segment(id(wire), index, start, end, int(wire.line_width)))
    return tuple(result)


def _add(
    occurrences: dict[NativePoint, dict[tuple[int, int, bool], int]],
    point: NativePoint,
    segment: _Segment,
    first: bool,
) -> None:
    occurrences.setdefault(point, {})[(segment.owner, segment.index, first)] = (
        segment.size
    )


def _wire_has_masked_segment(
    wire: AltiumSchWire, masks: Sequence[tuple[int, int, int, int]]
) -> bool:
    if not masks or len(wire.points) < 2:
        return False
    pts = [native_point(point) for point in wire.points]
    for start, end in zip(pts, pts[1:]):
        if start == end:
            continue
        if any(
            left < start[0] < right
            and bottom < start[1] < top
            and left < end[0] < right
            and bottom < end[1] < top
            for left, bottom, right, top in masks
        ):
            return True
    return False


def _wires_touch(
    first: AltiumSchWire, second: AltiumSchWire, tolerance: int
) -> bool:
    pts_a = [_stored(native_point(point)) for point in first.points]
    pts_b = [_stored(native_point(point)) for point in second.points]
    for point in pts_a:
        for start, end in zip(pts_b, pts_b[1:]):
            if point_on_segment_with_frac(point, start, end, tolerance):
                return True
    for point in pts_b:
        for start, end in zip(pts_a, pts_a[1:]):
            if point_on_segment_with_frac(point, start, end, tolerance):
                return True
    return False


def _dsu_find(parent: list[int], index: int) -> int:
    while parent[index] != index:
        parent[index] = parent[parent[index]]
        index = parent[index]
    return index


def _dsu_union(parent: list[int], a: int, b: int) -> None:
    ra, rb = _dsu_find(parent, a), _dsu_find(parent, b)
    if ra != rb:
        parent[ra] = rb


def _wire_bounds_and_stored_points(
    wires: Sequence[AltiumSchWire],
) -> tuple[list[tuple[int, int, int, int]], list[list[_StoredPoint]]]:
    bounds: list[tuple[int, int, int, int]] = []
    stored_pts: list[list[_StoredPoint]] = []
    for wire in wires:
        pts = [native_point(point) for point in wire.points]
        stored_pts.append([_stored(pt) for pt in pts])
        if pts:
            xs = [p[0] for p in pts]
            ys = [p[1] for p in pts]
            bounds.append((min(xs), min(ys), max(xs), max(ys)))
        else:
            bounds.append((0, 0, -1, -1))
    return bounds, stored_pts


def _union_touching_wires(
    wires: Sequence[AltiumSchWire],
    bounds: list[tuple[int, int, int, int]],
    parent: list[int],
    tolerance: int,
) -> None:
    pad = max(0, tolerance)
    count = len(wires)
    for i in range(count):
        if bounds[i][2] < bounds[i][0]:
            continue
        for j in range(i + 1, count):
            if bounds[j][2] < bounds[j][0]:
                continue
            if (
                bounds[i][2] + pad < bounds[j][0]
                or bounds[j][2] + pad < bounds[i][0]
                or bounds[i][3] + pad < bounds[j][1]
                or bounds[j][3] + pad < bounds[i][1]
            ):
                continue
            if _wires_touch(wires[i], wires[j], tolerance):
                _dsu_union(parent, i, j)


def _union_manual_junction_wires(
    manual_points: Iterable[NativePoint],
    bounds: list[tuple[int, int, int, int]],
    stored_pts: list[list[_StoredPoint]],
    parent: list[int],
    tolerance: int,
) -> None:
    pad = max(0, tolerance)
    count = len(bounds)
    for jpt in manual_points:
        stored_jpt = _stored(jpt)
        touching: list[int] = []
        for idx in range(count):
            if (
                bounds[idx][2] < bounds[idx][0]
                or jpt[0] < bounds[idx][0] - pad
                or jpt[0] > bounds[idx][2] + pad
                or jpt[1] < bounds[idx][1] - pad
                or jpt[1] > bounds[idx][3] + pad
            ):
                continue
            pts_s = stored_pts[idx]
            if any(
                point_on_segment_with_frac(stored_jpt, start, end, tolerance)
                for start, end in zip(pts_s, pts_s[1:])
            ):
                touching.append(idx)
        for other in touching[1:]:
            _dsu_union(parent, touching[0], other)


def _fully_masked_wire_link_ids(
    wires: Sequence[AltiumSchWire],
    masks: Sequence[tuple[int, int, int, int]],
    tolerance: int,
    *,
    manual_points: Iterable[NativePoint] = (),
) -> frozenset[int]:
    if not masks or not wires:
        return frozenset()
    masked_flags = [_wire_has_masked_segment(wire, masks) for wire in wires]
    if not any(masked_flags):
        return frozenset()
    if all(masked_flags):
        return frozenset(id(wire) for wire in wires)
    count = len(wires)
    parent = list(range(count))
    bounds, stored_pts = _wire_bounds_and_stored_points(wires)
    _union_touching_wires(wires, bounds, parent, tolerance)
    _union_manual_junction_wires(manual_points, bounds, stored_pts, parent, tolerance)
    comp_all_masked: dict[int, bool] = {}
    for index in range(count):
        root = _dsu_find(parent, index)
        comp_all_masked[root] = comp_all_masked.get(root, True) and masked_flags[index]
    return frozenset(
        id(wires[index])
        for index in range(count)
        if comp_all_masked[_dsu_find(parent, index)]
    )


def _connected_end(origin: bool, extremity: bool) -> PortEnd:
    if origin and extremity:
        return "both"
    if origin:
        return "origin"
    return "extremity" if extremity else "none"
