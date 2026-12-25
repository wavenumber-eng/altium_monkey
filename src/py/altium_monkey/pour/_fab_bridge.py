"""Bridge between semantic polygon repour results and Python FabView layer items."""

from __future__ import annotations

from typing import TYPE_CHECKING

from msgspec import UNSET
from shapely.geometry import Polygon

from altium_monkey.fab.view.normalize import LayerAnswer, LayerEntry
from altium_monkey.fab_view_contracts.generated import (
    FabArea,
    FabLayerItems,
    FabStroke,
)
from altium_monkey.geom.generated import (
    GeomPath2D,
    GeomPathSegment2D,
    GeomPathSegmentLine,
    GeomPlanarRegion,
    GeomPoint2D,
    GeomRing2D,
    GeomSweptPath2D,
)

from ._hatch import HatchStroke
from ._models import PourResult

if TYPE_CHECKING:
    from altium_monkey.altium_pcbdoc import AltiumPcbDoc


def _append_repoured_items(
    pcbdoc: AltiumPcbDoc,
    layer_pours: list[object],
    regular_areas: list[FabArea],
    kept_strokes: list[FabStroke],
    kept_entries: list[LayerEntry],
) -> None:
    for rp in layer_pours:
        pidx = int(getattr(rp, "polygon_index"))
        src = f"polygon.{pidx}"
        rp_net = getattr(rp, "net")
        net = rp_net if rp_net is not None else UNSET
        added_areas = 0
        added_strokes = 0
        rp_strokes = getattr(rp, "strokes")
        if rp_strokes:
            for stroke in rp_strokes:
                if isinstance(stroke, HatchStroke):
                    kept_strokes.append(_hatch_stroke_to_fab(stroke, net=net, source=src))
                    added_strokes += 1
            for spoke in getattr(rp, "spoke_polygons_nm", ()):
                region = _shapely_to_planar_region(spoke)
                if region is not None:
                    regular_areas.append(
                        FabArea(kind="polygon_copper", net=net, source=src, shape=region)
                    )
                    added_areas += 1
        else:
            for poly in getattr(rp, "polygons_nm"):
                region = _shapely_to_planar_region(poly)
                if region is not None:
                    regular_areas.append(
                        FabArea(kind="polygon_copper", net=net, source=src, shape=region)
                    )
                    added_areas += 1
        if (added_areas or added_strokes) and 0 <= pidx < len(pcbdoc.polygons):
            kept_entries.append(
                LayerEntry(
                    item=pcbdoc.polygons[pidx],
                    kind="polygon_copper",
                    areas=added_areas,
                    strokes=added_strokes,
                )
            )


def apply_repour_to_layer_answer(
    pcbdoc: AltiumPcbDoc,
    layer_key: str,
    pour_result: PourResult,
    answer: LayerAnswer,
) -> LayerAnswer:
    """Replace cached polygon copper on `layer_key` with semantically repoured items."""
    repoured_indices = {rp.polygon_index for rp in pour_result.polygons}
    if not repoured_indices:
        return answer
    layer_pours: list[object] = [
        rp for rp in pour_result.polygons if rp.layer_key == layer_key
    ]
    owner_sources = _polygon_child_sources(pcbdoc, repoured_indices)
    repoured_poly_ids = {
        id(pcbdoc.polygons[idx])
        for idx in repoured_indices
        if 0 <= idx < len(pcbdoc.polygons)
    }

    existing_areas = () if answer.items.areas is UNSET else answer.items.areas
    existing_strokes = () if answer.items.strokes is UNSET else answer.items.strokes
    split = min(answer.stroke_area_start, len(existing_areas))
    regular_areas = [
        area
        for area in existing_areas[:split]
        if area.copy is not UNSET
        or (
            area.source not in owner_sources
            and not (area.source is UNSET and area.kind == "polygon_copper")
        )
    ]
    stroke_areas = [
        area
        for area in existing_areas[split:]
        if area.copy is not UNSET
        or (
            area.source not in owner_sources
            and not (area.source is UNSET and area.kind == "polygon_copper")
        )
    ]
    kept_strokes = [
        stroke
        for stroke in existing_strokes
        if stroke.copy is not UNSET or stroke.source not in owner_sources
    ]

    kept_entries: list[LayerEntry] = [
        entry
        for entry in answer.entries
        if getattr(entry.item, "board_copy", None) is not None
        or entry.kind != "polygon_copper"
    ]

    _append_repoured_items(pcbdoc, layer_pours, regular_areas, kept_strokes, kept_entries)

    new_stroke_area_start = len(regular_areas)
    all_areas = tuple(regular_areas) + tuple(stroke_areas)
    all_strokes = tuple(kept_strokes)

    kept_diags = tuple(
        diag
        for diag in answer.diagnostics
        if not (
            diag.code == "unpoured_polygon"
            and id(diag.source_object) in repoured_poly_ids
        )
    )
    items = FabLayerItems(
        key=answer.items.key,
        lands=answer.items.lands,
        areas=all_areas or UNSET,
        strokes=all_strokes or UNSET,
        clears=answer.items.clears,
    )
    return LayerAnswer(
        items=items,
        entries=tuple(kept_entries),
        stroke_area_start=new_stroke_area_start,
        diagnostics=kept_diags,
        artwork_diagnostics=answer.artwork_diagnostics,
    )


def _polygon_child_sources(
    pcbdoc: AltiumPcbDoc, target_indices: set[int]
) -> set[str]:
    sources: set[str] = set()
    for idx, track in enumerate(pcbdoc.tracks):
        pidx = getattr(track, "polygon_index", None)
        if isinstance(pidx, int) and pidx in target_indices:
            sources.add(f"track.{idx}")
    for idx, arc in enumerate(pcbdoc.arcs):
        pidx = getattr(arc, "polygon_index", None)
        if isinstance(pidx, int) and pidx in target_indices:
            sources.add(f"arc.{idx}")
    for idx, region in enumerate(pcbdoc.regions):
        pidx = getattr(region, "polygon_index", None)
        if isinstance(pidx, int) and pidx in target_indices:
            sources.add(f"region.{idx}")
            sources.add(f"shapebased_region.{idx}")
    return sources


def _shapely_to_planar_region(poly: Polygon) -> GeomPlanarRegion | None:
    outer = _coords_to_ring(list(poly.exterior.coords))
    if outer is None:
        return None
    holes: list[GeomRing2D] = []
    for interior in poly.interiors:
        ring = _coords_to_ring(list(interior.coords))
        if ring is not None:
            holes.append(ring)
    return GeomPlanarRegion(outer=outer, holes=holes) if holes else GeomPlanarRegion(outer=outer)


def _coords_to_ring(coords: list[tuple[float, ...]]) -> GeomRing2D | None:
    pts: list[GeomPoint2D] = []
    raw = coords[:-1] if len(coords) >= 2 and coords[0] == coords[-1] else coords
    for xy in raw:
        pt = GeomPoint2D(x=round(float(xy[0])), y=round(float(xy[1])))
        if not pts or pts[-1] != pt:
            pts.append(pt)
    if len(pts) >= 2 and pts[0] == pts[-1]:
        pts.pop()
    if len(pts) < 3:
        return None
    segs: list[GeomPathSegment2D] = [GeomPathSegmentLine() for _ in pts]
    return GeomRing2D(points=pts, segs=segs)


def _hatch_stroke_to_fab(
    stroke: HatchStroke,
    *,
    net: object,
    source: str,
) -> FabStroke:
    p0 = GeomPoint2D(x=round(stroke.start_nm[0]), y=round(stroke.start_nm[1]))
    p1 = GeomPoint2D(x=round(stroke.end_nm[0]), y=round(stroke.end_nm[1]))
    return FabStroke(
        kind="polygon_copper",
        net=net,  # type: ignore[arg-type]
        source=source,
        shape=GeomSweptPath2D(
            path=GeomPath2D(points=[p0, p1], segs=[GeomPathSegmentLine()]),
            width=max(1, round(stroke.width_nm)),
            cap="round",
            join="round",
        ),
    )
