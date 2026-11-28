"""Checked ordinary TRUE pair items for canonical analytic preservation.

This operation does not select physical soldermask or paste aperture policy.
Source owns the saved identities, representation proof and analytic ingress.
"""

from __future__ import annotations

import struct
import math
from typing import TYPE_CHECKING

from altium_monkey.altium_pcbdoc_builder import PcbDocPrimitiveGuidsData
from altium_monkey.altium_record_pcb__region import AltiumPcbRegion
from altium_monkey.altium_record_pcb__shapebased_region import AltiumPcbShapeBasedRegion

if TYPE_CHECKING:
    from altium_monkey.altium_pcb_layer_ref import PcbLayerRef
    from altium_monkey.altium_pcbdoc import AltiumPcbDoc
    from altium_monkey.altium_record_pcb__shapebased_region import PcbExtendedVertex
    from altium_monkey.geom.generated import (
        GeomPathSegment2D,
        GeomPlanarRegion,
        GeomPoint2D,
    )

    from .pcb_fab_view import PcbFabView, DrawnItem, PcbFabDiagnostic


def resolve_ordinary_region_pair(
    view: PcbFabView,
    classic_index: int,
) -> tuple[int, DrawnItem | None, PcbFabDiagnostic | None] | None:
    view._assert_current_revision()
    pcbdoc = view._pcbdoc
    classic = list(pcbdoc.regions)
    shapes = list(pcbdoc.shapebased_regions)
    a = _indexed_classic(classic, classic_index)
    if not _admits_classic(pcbdoc, a):
        return None
    shape_index = _guid_companion(pcbdoc, classic, shapes, classic_index)
    b = shapes[shape_index]
    _required_quantities(b)
    if not _profile(b):
        return None
    owner = _top_owner(pcbdoc, a)
    if owner is None:
        return None
    layer = _joined_layer(a, b, owner)
    if not _bounded_layer_and_net(pcbdoc, a, b, layer):
        return None
    return _pair_result(pcbdoc, a, b, shape_index, layer)


def _indexed_classic(
    classic: list[AltiumPcbRegion], classic_index: int
) -> AltiumPcbRegion:
    """The classic row at ``classic_index``, its required quantities checked."""

    if (
        isinstance(classic_index, bool)
        or not isinstance(classic_index, int)
        or not 0 <= classic_index < len(classic)
    ):
        raise ValueError("ordinary Region physical index is out of range")
    a = classic[classic_index]
    _required_quantities(a)
    return a


def _admits_classic(pcbdoc: AltiumPcbDoc, a: AltiumPcbRegion) -> bool:
    """Whether the classic row is a component's ordinary TRUE Region of this
    bounded profile, on a board without extended primitive information."""

    if not a.is_shapebased or int(a.kind) != 0 or a.component_index in (None, 0xFFFF):
        return False
    # Existing policy-bearing, hole-bearing and nonordinary contexts retain
    # their owning Source resolver; this operation never invents a policy.
    if not _profile(a):
        return False
    return not (
        pcbdoc.extended_primitive_information
        or pcbdoc._raw_streams.get("ExtendedPrimitiveInformation/Data", b"")
    )


def _guid_companion(
    pcbdoc: AltiumPcbDoc,
    classic: list[AltiumPcbRegion],
    shapes: list[AltiumPcbShapeBasedRegion],
    classic_index: int,
) -> int:
    """The Shape row holding the classic row's PrimitiveGuids GUID."""

    from .pcb_fab_view import PcbFabQueryError

    shape_index = _guid_pairs(pcbdoc, classic, shapes).get(classic_index)
    if shape_index is None:
        raise PcbFabQueryError(
            "corrupt_identity",
            "ordinary Region has no unique actual same-GUID companion",
        )
    return shape_index


def _top_owner(pcbdoc: AltiumPcbDoc, a: AltiumPcbRegion) -> int | None:
    """The classic row's component, when the board holds it on top; None
    outside this profile."""

    from .pcb_fab_view import PcbFabQueryError

    owner = a.component_index
    if not isinstance(owner, int) or isinstance(owner, bool):
        raise PcbFabQueryError(
            "corrupt_identity", "ordinary Region has a malformed Source component"
        )
    if not 0 <= owner < len(pcbdoc.components):
        # Altium loads a Region naming a component past the table with no
        # owner; the view draws it so, with a warning, outside this profile.
        return None
    if pcbdoc.components[owner].get_layer_normalized() != "top":
        return None
    return owner


def _joined_layer(
    a: AltiumPcbRegion, b: AltiumPcbShapeBasedRegion, owner: int
) -> PcbLayerRef:
    """The pair's one exact layer; its owner, layer and saved net bytes must
    join."""

    from .pcb_fab_view import PcbFabQueryError, _candidate_layer_scope

    layer, scope = _candidate_layer_scope("regions", a)
    shape_layer, shape_scope = _candidate_layer_scope("shapebased_regions", b)
    a_raw, b_raw = _saved_record(a), _saved_record(b)
    if (
        scope != "exact"
        or shape_scope != "exact"
        or layer is None
        or layer != shape_layer
        or b.component_index != owner
        or a_raw[8:10] != b_raw[8:10]
    ):
        raise PcbFabQueryError(
            "corrupt_identity",
            "ordinary Region companion owner/layer/net join disagrees",
        )
    return layer


def _bounded_layer_and_net(
    pcbdoc: AltiumPcbDoc,
    a: AltiumPcbRegion,
    b: AltiumPcbShapeBasedRegion,
    layer: PcbLayerRef,
) -> bool:
    """Whether the pair's saved layer and net lie in this bounded profile."""

    # This bounded ordinary profile cannot leave the consumer to reinterpret
    # contradictory legacy/V7 identities or manufacture a missing layer.
    raw_layer = int(a.layer)
    if (
        raw_layer != int(b.layer)
        or layer.legacy_layer_id != raw_layer
        or raw_layer not in (*range(1, 33), 37, 38)
    ):
        return False
    net_index = struct.unpack_from("<H", _saved_record(a), 8)[0]
    if net_index != 0xFFFF and not 0 <= net_index < len(pcbdoc.nets):
        # As for a component: no net, which the view draws, outside this profile.
        return False
    return not (raw_layer in (37, 38) and net_index != 0xFFFF)


def _pair_result(
    pcbdoc: AltiumPcbDoc,
    a: AltiumPcbRegion,
    b: AltiumPcbShapeBasedRegion,
    shape_index: int,
    layer: PcbLayerRef,
) -> tuple[int, DrawnItem | None, PcbFabDiagnostic | None]:
    """The pair's analytic item, or the diagnostic of the proof or ingress
    that does not hold."""

    from .pcb_fab_view import (
        PcbFabQueryError,
        DrawnItem,
        _source_diagnostic,
        _source_relationships,
    )

    net, component, diagnostic = _source_relationships(a, pcbdoc, layer)
    if diagnostic is not None:
        raise PcbFabQueryError(diagnostic.code, diagnostic.message)
    pending = _pair_proof_pending(a, b, layer)
    if pending is not None:
        return shape_index, None, pending
    try:
        geometry = _ordinary_analytic_geometry(b)
    except ValueError as error:
        return (
            shape_index,
            None,
            _source_diagnostic(
                "invalid_region_geometry",
                layer,
                b,
                str(error),
            ),
        )
    return (
        shape_index,
        DrawnItem(
            id=f"region.shapebased_region.{shape_index}",
            kind="region",
            ordinal=shape_index,
            layer_ref=layer,
            geometry=geometry,
            source_object=b,
            net=net,
            component=component,
            contributors=(a, b),
        ),
        None,
    )


def _pair_proof_pending(
    a: AltiumPcbRegion, b: AltiumPcbShapeBasedRegion, layer: PcbLayerRef
) -> PcbFabDiagnostic | None:
    """The diagnostic of an unsupported segment generation or a missing
    ordered analytic/classic proof; None when the pair is proved."""

    from .pcb_fab_view import _is_tessellated_realization, _source_diagnostic

    if any(getattr(v, "_is_round_raw", 0) not in (0, 1) for v in b.outline):
        return _source_diagnostic(
            "region_context_resolution_pending",
            layer,
            b,
            "Ordinary Region uses an unsupported extended segment generation.",
        )
    if not _is_tessellated_realization(a, b):
        return _source_diagnostic(
            "region_context_resolution_pending",
            layer,
            a,
            "Same-GUID ordinary Region lacks a complete ordered analytic/classic proof.",
        )
    return None


def _saved_record(row: AltiumPcbRegion | AltiumPcbShapeBasedRegion) -> bytes:
    """The row's saved binary record; a pair is joined on its saved net bytes."""

    from .pcb_fab_view import PcbFabQueryError

    if row._raw_binary is None:
        raise PcbFabQueryError(
            "corrupt_identity", "ordinary Region companion has no saved record"
        )
    return row._raw_binary


def _required_quantities(row: AltiumPcbRegion | AltiumPcbShapeBasedRegion) -> None:
    from .pcb_fab_view import PcbFabQueryError

    if isinstance(row, AltiumPcbRegion):
        vertices = [
            *row.outline_vertices,
            *(v for hole in row.hole_vertices for v in hole),
        ]
        valid = all(math.isfinite(v.x_raw) and math.isfinite(v.y_raw) for v in vertices)
    else:
        valid = all(
            math.isfinite(v.start_angle) and math.isfinite(v.end_angle)
            for v in row.outline_vertices
        ) and all(
            math.isfinite(v.x) and math.isfinite(v.y)
            for hole in row.holes
            for v in hole
        )
    if not valid:
        raise PcbFabQueryError(
            "invalid_region_geometry", "nonfinite required ordinary Region quantity"
        )
    try:
        for key in ("KIND", "SUBPOLYINDEX", "UNIONINDEX"):
            if key in row.properties:
                int(row.properties[key])
        if "CAVITYHEIGHT" in row.properties:
            value = float(
                row.properties["CAVITYHEIGHT"].strip().lower().removesuffix("mil")
            )
            if not math.isfinite(value):
                raise ValueError("nonfinite cavity")
    except ValueError as error:
        raise PcbFabQueryError(
            "invalid_region_geometry", "malformed required ordinary Region scalar"
        ) from error


def _ordinary_analytic_geometry(source: AltiumPcbShapeBasedRegion) -> GeomPlanarRegion:
    """One analytic Source contour, with bounded circle ingress only.

    The full-arc budget is the 200 nm arc ingress budget from the raw IU
    authored circle, including
    center/radius unit quantization. This does not select mask/paste apertures.
    """
    from . import pcb_fab_view

    ordered = list(source.outline)
    if len(ordered) > 1 and (ordered[0].x, ordered[0].y) == (
        ordered[-1].x,
        ordered[-1].y,
    ):
        ordered.pop()
    if len(ordered) < 3:
        raise ValueError("Analytic region ring needs three distinct points.")
    original = [pcb_fab_view._region_point(vertex) for vertex in ordered]
    if len(set(original)) != len(original):
        raise ValueError("Analytic region ring repeats a point.")
    points: list[GeomPoint2D] = []
    segments: list[GeomPathSegment2D] = []
    authored_directions: list[GeomPathSegment2D] = []
    for index, vertex in enumerate(ordered):
        if not vertex.is_round:
            points.append(original[index])
            segment = pcb_fab_view.GeomPathSegmentLine()
            segments.append(segment)
            authored_directions.append(segment)
            continue
        arc_points, arc_segments = _ordinary_arc_path(
            vertex,
            ordered[(index + 1) % len(ordered)],
            original[index],
            original[(index + 1) % len(original)],
        )
        points.extend(arc_points[:-1])
        segments.extend(arc_segments)
        authored_directions.append(arc_segments[0])
    if len(set(points)) != len(points):
        raise ValueError("Analytic region ingress repeats a point.")
    # The existing Source area check integrates each entire authored sweep;
    # child leaves retain its direction and do not replace that Source span.
    if (
        pcb_fab_view._analytic_ring_area_twice(original, authored_directions, ordered)
        < 0
    ):
        points, segments = pcb_fab_view._reverse_custom_pad_ring(points, segments)
        # Match Geom reverse_ring: preserve the actual Source start vertex.
        points, segments = points[-1:] + points[:-1], segments[-1:] + segments[:-1]
    return pcb_fab_view.GeomPlanarRegion(
        outer=pcb_fab_view.GeomRing2D(points=points, segs=segments), holes=[]
    )


def _ordinary_arc_path(
    vertex: PcbExtendedVertex,
    next_vertex: PcbExtendedVertex,
    start: GeomPoint2D,
    end: GeomPoint2D,
) -> tuple[list[GeomPoint2D], list[GeomPathSegment2D]]:
    from . import pcb_fab_view

    sweep, ccw_sweep = pcb_fab_view._custom_pad_arc_sweeps(vertex, next_vertex)
    direction = pcb_fab_view._custom_pad_arc_direction(vertex, sweep, ccw_sweep)
    sign = -1 if direction == "cw" else 1
    phase = (vertex.end_angle if direction == "cw" else vertex.start_angle) % 360
    actual_phase = math.degrees(
        math.atan2(vertex.y - vertex.center_y, vertex.x - vertex.center_x)
    )
    tolerance = pcb_fab_view._arc_phase_tolerance_degrees(vertex.radius, sweep)
    if abs((actual_phase - phase + 180) % 360 - 180) > tolerance:
        raise ValueError(
            "Ordinary Region first endpoint disagrees with its oriented Source phase."
        )

    center = pcb_fab_view._geom_point(vertex.center_x, vertex.center_y)
    radius = pcb_fab_view.pcb_internal_to_nm(vertex.radius)
    limit = 1 << 40
    if not 0 < radius <= limit or any(
        abs(value) > limit
        for point in (start, end)
        for value in (point.x - center.x, point.y - center.y)
    ):
        raise ValueError("Circle interval exceeds checked numeric range.")
    error_x = abs(127 * vertex.center_x - 50 * center.x) / 50
    error_y = abs(127 * vertex.center_y - 50 * center.y) / 50
    error_radius = abs(127 * vertex.radius - 50 * radius) / 50
    source_quantization = math.hypot(error_x, error_y) + error_radius
    source_quantization += 32 * math.ulp(1.0) * (error_x + error_y + error_radius)
    budget = pcb_fab_view._ARC_INGRESS_ERROR_NM - source_quantization
    phase_rounding = 128 * math.ulp(1.0) * 360

    def ideal(advance: float) -> tuple[float, float]:
        angle = math.radians((phase + sign * advance) % 360)
        return radius * math.cos(angle), radius * math.sin(angle)

    def lift(x: float, y: float, expected: float) -> float:
        raw = (sign * (math.degrees(math.atan2(y, x)) - phase)) % 360
        return raw + 360 * round((expected - raw) / 360)

    for count in (1, 2):
        subspan = sweep / count
        points = [start]
        if count == 2:
            x, y = ideal(subspan)
            points.append(
                pcb_fab_view.GeomPoint2D(center.x + round(x), center.y + round(y))
            )
        points.append(end)
        if any(a == b for a, b in zip(points, points[1:])):
            continue
        segments: list[GeomPathSegment2D] = []
        for index, (a, b) in enumerate(zip(points, points[1:])):
            try:
                leaf = pcb_fab_view._quantized_arc_segment(
                    center,
                    a,
                    b,
                    radius,
                    subspan,
                    direction=direction,
                    ingress_error_nm=budget,
                    exact_circle_error=True,
                )
            except ValueError:
                break
            ax, ay = a.x - center.x, a.y - center.y
            bx, by = b.x - center.x, b.y - center.y
            if isinstance(leaf, pcb_fab_view.GeomPathSegmentCircularArc):
                cx, cy, leaf_radius = 0.0, 0.0, math.hypot(ax, ay)
            else:
                # Reuse the Source radius resolver's exact candidate policy;
                # this shared helper is factored from its existing implementation.
                relative_a, relative_b = (
                    pcb_fab_view.GeomPoint2D(ax, ay),
                    pcb_fab_view.GeomPoint2D(bx, by),
                )
                ca, cb = (
                    (relative_a, relative_b)
                    if direction == "ccw"
                    else (relative_b, relative_a)
                )
                candidates = pcb_fab_view._ccw_radius_arc_circle_candidates(
                    ca, cb, leaf.radius, exact_height=True
                )
                matching = [
                    c
                    for c in candidates
                    if pcb_fab_view._ccw_arc_is_major(ca, cb, c) is leaf.major_arc
                ]
                if len(matching) != 1:
                    break
                cx, cy = matching[0]
                leaf_radius = leaf.radius
            rounding = (
                128
                * math.ulp(1.0)
                * (
                    abs(ax)
                    + abs(ay)
                    + abs(bx)
                    + abs(by)
                    + abs(cx)
                    + abs(cy)
                    + leaf_radius
                    + radius
                )
            )
            distance = math.hypot(cx, cy)
            if distance + rounding >= leaf_radius:
                break
            epsilon = distance + abs(leaf_radius - radius) + rounding
            qa, qb = ideal(subspan * index), ideal(subspan * (index + 1))
            delta = (
                max(
                    math.hypot(ax - qa[0], ay - qa[1]),
                    math.hypot(bx - qb[0], by - qb[1]),
                )
                + rounding
            )
            if 2 * epsilon + delta > budget:
                break
            pa, pb = lift(ax, ay, subspan * index), lift(bx, by, subspan * (index + 1))
            if pa + phase_rounding >= pb or pb - pa >= 360 - phase_rounding:
                break
            la, lb = math.atan2(ay - cy, ax - cx), math.atan2(by - cy, bx - cx)
            emitted_span = (sign * (lb - la)) % math.tau
            if (subspan > 180) != (emitted_span > math.pi):
                break
            middle = la + sign * emitted_span / 2
            pm = lift(
                cx + leaf_radius * math.cos(middle),
                cy + leaf_radius * math.sin(middle),
                (pa + pb) / 2,
            )
            if pm <= pa + phase_rounding or pm >= pb - phase_rounding:
                break
            segments.append(leaf)
        if len(segments) == count:
            return points, segments
    raise ValueError(
        "Authored circle interval exceeds its bounded analytic ingress profile."
    )


def _profile(row: AltiumPcbRegion | AltiumPcbShapeBasedRegion) -> bool:
    raw = row._raw_binary
    if raw is None or len(raw) < 23 or raw[0] != 11:
        return False
    if row._raw_binary_signature != row._state_signature():
        return False
    if struct.unpack_from("<I", raw, 1)[0] != len(raw) - 5:
        return False
    if (
        raw[6:8] != b"\x0c\0"
        or raw[14:19] != b"\xff\xff\xff\xff\0"
        or raw[21:23] != b"\0\0"
    ):
        return False
    if (
        row.hole_vertices
        or row.polygon_index != 0xFFFF
        or row.is_keepout
        or row.is_board_cutout
        or not row.is_shapebased
    ):
        return False
    props = row.properties
    if any(key in props for key in ("PADINDEX", "LAYERSTACKID")):
        return False
    try:
        if (
            int(props.get("KIND", "-1")) != 0
            or int(props.get("SUBPOLYINDEX", "0")) != -1
            or int(props.get("UNIONINDEX", "0")) != 0
        ):
            return False
        cavity = props.get("CAVITYHEIGHT", "0mil").strip().lower()
        if float(cavity.removesuffix("mil")) != 0.0:
            return False
    except ValueError:
        # A malformed or unproved profile keeps the existing producer path.
        return False
    if isinstance(row, AltiumPcbRegion) and row._trailing_data:
        return False
    return True


def _guid_pairs(
    pcbdoc: object,
    classic: list[AltiumPcbRegion],
    shapes: list[AltiumPcbShapeBasedRegion],
) -> dict[int, int]:
    streams = getattr(pcbdoc, "_raw_streams", {})
    if "PrimitiveGuids/Data" not in streams:
        return {}
    for name, rows in (("Regions6", classic), ("ShapeBasedRegions6", shapes)):
        if streams.get(f"{name}/Header") != struct.pack("<I", len(rows)):
            return {}
        frames = [row._raw_binary for row in rows]
        if any(frame is None for frame in frames) or streams.get(
            f"{name}/Data"
        ) != b"".join(frame for frame in frames if frame is not None):
            return {}
    if len(streams["PrimitiveGuids/Data"]) % 24:
        return {}
    table = PcbDocPrimitiveGuidsData.from_bytes(streams["PrimitiveGuids/Data"])
    if streams.get("PrimitiveGuids/Header") != table.build_header():
        return {}
    by_index: dict[int, dict[int, object]] = {0x1359: {}, 0x1459: {}}
    by_guid: dict[int, dict[object, int]] = {0x1359: {}, 0x1459: {}}
    counts = {0x1359: len(classic), 0x1459: len(shapes)}
    for record in table.records:
        kind = record.type_id
        if kind not in counts:
            continue
        if (
            not 0 <= record.index < counts[kind]
            or record.guid.int == 0
            or record.index in by_index[kind]
            or record.guid in by_guid[kind]
        ):
            return {}
        by_index[kind][record.index] = record.guid
        by_guid[kind][record.guid] = record.index
    return {
        index: by_guid[0x1459][guid]
        for index, guid in by_index[0x1359].items()
        if guid in by_guid[0x1459]
    }
