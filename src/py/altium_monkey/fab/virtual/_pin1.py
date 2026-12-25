"""Virtual Pin 1 and polarity marker layers (``PIN1_TOP``, ``PIN1_BOTTOM``).

Two-stage component selection per fitted component on the requested side:
1. Hard visibility gates: per-component override, visibility policy override,
   ``PIN1_MARKER`` parameter, ``exclude_kinds``, and global excluded prefixes.
2. Marker resolution (evaluated before ``pin1.exclude_designator_prefixes``):
   - Explicit ``POSITIVE_PAD`` / ``NEGATIVE_PAD`` (override or parameters):
     draws ``+`` / ``-`` inside the named pad(s) without inferring ``-`` onto
     unrelated pins of multi-pin parts.
   - Explicit ``PIN1_PAD`` (override or parameter) or inductor polarity pad:
     bypasses passive prefix exclusions.
   - Auto-detected diode (when ``diode_ak_labels=True``): draws ``A`` and ``K``
     inside anode/cathode pads.
   - Auto-detected polarized capacitor (when ``cap_polarity_labels=True``):
     draws ``+`` and ``-`` inside positive/negative pads.
   - Generic Pin 1 auto-detection (subject to ``pin1.exclude_designator_prefixes``
     and requiring >= 2 unique pins).

Supports four Pin 1 marker styles (``"dot"``, ``"square"``, ``"pad"``,
``"pin_label"``) and pure geometric knockout (``knockout=True``) via boolean
difference on the pad polygon, preserving counter islands across Gerber,
IPC-2581, and SVG.
"""

from __future__ import annotations

import math
import re
from typing import TYPE_CHECKING, Literal

from msgspec import UNSET
from shapely import affinity
from shapely.geometry import (
    GeometryCollection,
    LineString,
    MultiPolygon,
    Point,
    Polygon,
    box,
)
from shapely.ops import unary_union
from shapely.validation import make_valid

from altium_monkey.fab._view_items import layer_items
from altium_monkey.fab.geometry.placed import (
    PlacedArea,
    PlacedCapsule,
    PlacedDisk,
    PlacedItem,
    PlacedLand,
    PlacedLayer,
    PlacedOutline,
    PlacedPoint,
    PlacedRect,
    PlacedShape,
    PlacedStroke,
    arc_sweep,
    shape_from_geometry,
)
from altium_monkey.fab.geometry.topology import (
    DegenerateGeometryError,
    _polygon_region,
    repair_text_region,
)
from altium_monkey.geom.generated import GeomAffine2D

from ._capacitors import resolve_capacitor_component
from ._cutouts import shape_to_polygon
from ._diodes import _split_pins_by_name, resolve_diode_component
from ._inductors import resolve_inductor_component
from ._params import VirtualDiagnosticCollector
from ._text import (
    DEFAULT_STROKE_WIDTH_RATIO,
    centered_text_items,
    measure_text_aspect,
)
from ._types import (
    VIRTUAL_LAYER_SPECS,
    Pin1Override,
    Pin1Style,
    VirtualFontMode,
    VirtualItemStyle,
    VirtualLayerOptions,
    VirtualLayerResult,
    VirtualParameterSource,
    VirtualStrokeFont,
)
from ._visibility import (
    ComponentVisibilityPolicy,
    has_explicit_visibility_opt_in,
    is_component_fitted_for_assembly,
    lookup_designator_override,
    resolve_component_visibility,
)

if TYPE_CHECKING:
    from altium_monkey.fab.view.queries import FabView
    from altium_monkey.fab_view_contracts.generated import (
        FabComponent,
        FabComponentPin,
    )

_PREFIX_RE = re.compile(r"^([A-Za-z]+)")
_GRID_PIN_RE = re.compile(r"^([A-Za-z]+)(\d+)$")
_SUPPRESS_PAD_TOKENS = frozenset(
    {"none", "false", "off", "no", "0", "disable", "disabled"}
)
_CONNECTOR_PREFIXES = frozenset({"J", "JP", "P", "CN", "CON", "HDR", "USB"})
_MECHANICAL_PAD_RE = re.compile(
    r"^(?:MH|MP|MTG|MOUNT|SH|SHLD|SHIELD|ALIGN|LOC|PEG|TAB|CASE|CHAS|CHASSIS|GND|EP|EPAD|PAD|NC|TH)\d*$",
    re.IGNORECASE,
)
_MIN_SMD_RADIUS_NM = 200_000.0  # 0.20 mm radius (0.40 mm dia)
_DEFAULT_SMD_RADIUS_NM = 300_000.0  # 0.30 mm radius (0.60 mm dia)
_MIN_DIODE_AK_HEIGHT_NM = 80_000.0  # 0.08 mm
_MIN_PIN_LABEL_HEIGHT_NM = 60_000.0  # 0.06 mm
_MAX_PAD_LABEL_HEIGHT_NM = 2_000_000.0  # 2.00 mm
_PAD_LABEL_FILL_RATIO = 0.72
_DIODE_AK_SVG_OPACITY = 0.5
_PIN1_COLOR = "#1479CC"
_PIN1_STROKE = "#0B4F8A"
_PIN1_HALO = "#FFFFFF"


def grid_row_index(row: str) -> int:
    """Convert a BGA/LGA row label such as ``A``, ``B``, or ``AA`` into a sortable index."""
    value = 0
    for char in row.strip().upper():
        if not ("A" <= char <= "Z"):
            return 10**9
        value = value * 26 + (ord(char) - ord("A") + 1)
    return value


def is_grid_pad_designator(designator: str) -> bool:
    """Return true when a pad designator uses BGA/LGA letter-number syntax
    (excluding mechanical/shield/alignment pad names)."""
    cleaned = designator.strip()
    if not cleaned or _MECHANICAL_PAD_RE.match(cleaned):
        return False
    return _GRID_PIN_RE.match(cleaned) is not None


def _designator_prefix(designator: str) -> str:
    match = _PREFIX_RE.match(designator.strip())
    return match.group(1).upper() if match else ""


def choose_pin1_pad_designator(
    pad_designators: list[str] | tuple[str, ...],
    *,
    override: str | None = None,
    component_designator: str = "",
    pad_parameter_value: str | None = None,
) -> str | None:
    """Choose a component's Pin 1 pad designator using the unified FabView rule.

    Precedence:
    1. Explicit ``override`` (``"NONE"``/``"OFF"``/``"FALSE"`` suppresses Pin 1)
    2. Altium ``PIN1_PAD`` parameter (``"NONE"``/``"OFF"``/``"FALSE"`` suppresses Pin 1)
    3. Exact ``"1"`` then exact ``"A1"``
    4. For non-connector parts only: BGA/LGA letter-number grid pads (excluding
       mechanical/shield/mounting tabs), sorted by column first and row second.
    """
    original_by_upper = {
        designator.strip().upper(): designator.strip()
        for designator in pad_designators
        if designator.strip()
    }
    if not original_by_upper:
        return None

    for explicit in (override, pad_parameter_value):
        if explicit is None:
            continue
        cleaned = explicit.strip()
        if not cleaned:
            continue
        if cleaned.lower() in _SUPPRESS_PAD_TOKENS:
            return None
        return original_by_upper.get(cleaned.upper())

    for preferred in ("1", "A1"):
        if preferred in original_by_upper:
            return original_by_upper[preferred]

    if _designator_prefix(component_designator) in _CONNECTOR_PREFIXES:
        return None

    raw_matches: list[tuple[str, int, str, str]] = []
    for normalized, original in original_by_upper.items():
        if _MECHANICAL_PAD_RE.match(normalized):
            continue
        match = _GRID_PIN_RE.match(normalized)
        if match is None:
            continue
        row, col_text = match.groups()
        raw_matches.append((row.upper(), int(col_text), normalized, original))

    if not raw_matches:
        return None

    other_rows = {row for row, _, _, _ in raw_matches if row != "M"}
    filtered = [item for item in raw_matches if item[0] != "M" or len(other_rows) >= 4]
    if not filtered:
        return None

    best = min(
        filtered,
        key=lambda item: (item[1], grid_row_index(item[0]), item[2]),
    )
    return best[3]


def _shape_min_dim(shape: PlacedShape) -> float:
    if isinstance(shape, PlacedDisk):
        return 2.0 * shape.radius
    if isinstance(shape, PlacedCapsule):
        return 2.0 * shape.radius
    if isinstance(shape, PlacedRect):
        c0, c1, c2, _ = shape.corners
        return min(math.dist(c0, c1), math.dist(c1, c2))
    assert isinstance(shape, PlacedOutline)
    xs: list[float] = []
    ys: list[float] = []
    for piece in shape.pieces:
        pt = piece if isinstance(piece, tuple) else piece.point_at(0.0)
        xs.append(pt[0])
        ys.append(pt[1])
    if not xs:
        return 2.0 * _DEFAULT_SMD_RADIUS_NM
    return min(max(xs) - min(xs), max(ys) - min(ys))


def _shape_center(shape: PlacedShape) -> PlacedPoint:
    if isinstance(shape, PlacedDisk):
        return shape.center
    if isinstance(shape, PlacedCapsule):
        return (
            0.5 * (shape.start[0] + shape.end[0]),
            0.5 * (shape.start[1] + shape.end[1]),
        )
    if isinstance(shape, PlacedRect):
        xs = [c[0] for c in shape.corners]
        ys = [c[1] for c in shape.corners]
        return (sum(xs) / 4.0, sum(ys) / 4.0)
    assert isinstance(shape, PlacedOutline)
    xs = []
    ys = []
    for piece in shape.pieces:
        pt = piece if isinstance(piece, tuple) else piece.point_at(0.0)
        xs.append(pt[0])
        ys.append(pt[1])
    return (sum(xs) / len(xs), sum(ys) / len(ys)) if xs else (0.0, 0.0)


def _shape_bounds_wh(shape: PlacedShape) -> tuple[PlacedPoint, float, float]:
    if isinstance(shape, PlacedDisk):
        d = 2.0 * shape.radius
        return shape.center, d, d
    if isinstance(shape, PlacedCapsule):
        r = shape.radius
        x0 = min(shape.start[0], shape.end[0]) - r
        y0 = min(shape.start[1], shape.end[1]) - r
        x1 = max(shape.start[0], shape.end[0]) + r
        y1 = max(shape.start[1], shape.end[1]) + r
        return (0.5 * (x0 + x1), 0.5 * (y0 + y1)), x1 - x0, y1 - y0
    if isinstance(shape, PlacedRect):
        xs = [c[0] for c in shape.corners]
        ys = [c[1] for c in shape.corners]
        x0, x1 = min(xs), max(xs)
        y0, y1 = min(ys), max(ys)
        return (0.5 * (x0 + x1), 0.5 * (y0 + y1)), x1 - x0, y1 - y0
    assert isinstance(shape, PlacedOutline)
    xs = []
    ys = []
    for piece in shape.pieces:
        pt = piece if isinstance(piece, tuple) else piece.point_at(0.0)
        xs.append(pt[0])
        ys.append(pt[1])
    if not xs:
        return (0.0, 0.0), 0.0, 0.0
    x0, x1 = min(xs), max(xs)
    y0, y1 = min(ys), max(ys)
    return (0.5 * (x0 + x1), 0.5 * (y0 + y1)), x1 - x0, y1 - y0


def _shape_orientation_rad(shape: PlacedShape, comp: FabComponent) -> float:
    if isinstance(shape, PlacedRect):
        c0, c1 = shape.corners[0], shape.corners[1]
        if math.dist(c0, c1) > 1.0:
            return math.atan2(c1[1] - c0[1], c1[0] - c0[0])
    if isinstance(shape, PlacedCapsule) and math.dist(shape.start, shape.end) > 1.0:
        return math.atan2(shape.end[1] - shape.start[1], shape.end[0] - shape.start[0])
    return math.atan2(comp.placement.b, comp.placement.a)


def _rotated_square(
    center: PlacedPoint, half_side: float, angle_rad: float
) -> PlacedRect:
    ca = math.cos(angle_rad)
    sa = math.sin(angle_rad)
    cx, cy = center
    corners: list[PlacedPoint] = []
    for lx, ly in (
        (-half_side, -half_side),
        (half_side, -half_side),
        (half_side, half_side),
        (-half_side, half_side),
    ):
        corners.append((cx + lx * ca - ly * sa, cy + lx * sa + ly * ca))
    return PlacedRect((corners[0], corners[1], corners[2], corners[3]))


def _is_grid_package(pins: tuple[FabComponentPin, ...]) -> bool:
    rows: set[str] = set()
    cols: set[int] = set()
    matched = 0
    for pin in pins:
        m = _GRID_PIN_RE.match(pin.name.strip())
        if m:
            matched += 1
            rows.add(m.group(1).upper())
            cols.add(int(m.group(2)))
    return matched >= 4 and len(rows) >= 2 and len(cols) >= 2


from ._visibility import _raw_parameter_value as _comp_param


def _copper_lands(
    view: FabView, side: Literal["top", "bottom"]
) -> tuple[dict[str, PlacedLand], dict[tuple[str, str], PlacedLand]]:
    copper_key = "TOP" if side == "top" else "BOTTOM"
    comp_ids = {c.id: c.id for c in view.placements()}
    by_owner: dict[str, PlacedLand] = {}
    by_comp_pin: dict[tuple[str, str], PlacedLand] = {}
    for item in layer_items(view, copper_key, comp_ids).items:
        if not isinstance(item, PlacedLand):
            continue
        if item.id:
            by_owner.setdefault(item.id, item)
        if item.component and item.pin is not None:
            key = (item.component, item.pin.strip().casefold())
            by_comp_pin.setdefault(key, item)
    return by_owner, by_comp_pin


def _hole_shapes_by_owner(view: FabView) -> dict[str, PlacedShape]:
    holes: dict[str, PlacedShape] = {}
    for hole in view.holes():
        placement = (
            hole.placement
            if isinstance(hole.placement, GeomAffine2D)
            else GeomAffine2D.identity()
        )
        try:
            shape = shape_from_geometry(hole.shape, placement)
        except Exception:  # noqa: BLE001
            continue
        holes[hole.id] = shape
        if not isinstance(hole.source, type(UNSET)) and hole.source:
            holes[hole.source] = shape
    return holes


def _stroke_to_polygon(stroke: PlacedStroke) -> Polygon | None:
    half_w = 0.5 * stroke.width
    if half_w <= 0.0:
        return None
    if stroke.center is None:
        line = LineString([stroke.start, stroke.end])
    else:
        cx, cy = stroke.center
        radius = math.dist(stroke.center, stroke.start)
        start_a = math.atan2(stroke.start[1] - cy, stroke.start[0] - cx)
        sweep = arc_sweep(stroke.start, stroke.end, stroke.center, stroke.clockwise)
        steps = max(8, math.ceil(abs(sweep) / (math.pi / 18.0)))
        pts = [
            (
                cx + radius * math.cos(start_a + sweep * i / steps),
                cy + radius * math.sin(start_a + sweep * i / steps),
            )
            for i in range(steps + 1)
        ]
        line = LineString(pts)
    buffered = line.buffer(half_w, cap_style="round", join_style="round")
    if isinstance(buffered, Polygon) and not buffered.is_empty:
        return buffered
    return None


def _extract_polygons(geom: object) -> list[Polygon]:
    if isinstance(geom, Polygon):
        return [geom] if (not geom.is_empty and geom.area > 0.0) else []
    if isinstance(geom, MultiPolygon):
        return [p for p in geom.geoms if not p.is_empty and p.area > 0.0]
    if isinstance(geom, GeometryCollection):
        out: list[Polygon] = []
        for sub in geom.geoms:
            out.extend(_extract_polygons(sub))
        return out
    return []


def _glyph_union_polygon(
    glyph_items: tuple[PlacedItem, ...],
) -> Polygon | MultiPolygon | None:
    glyph_polys: list[Polygon] = []
    for item in glyph_items:
        if isinstance(item, PlacedArea):
            poly = shape_to_polygon(item.shape)
            if poly is not None and not poly.is_empty:
                glyph_polys.append(poly)
        elif isinstance(item, PlacedStroke):
            poly = _stroke_to_polygon(item)
            if poly is not None and not poly.is_empty:
                glyph_polys.append(poly)
    if not glyph_polys:
        return None
    merged = unary_union(glyph_polys)
    if not merged.is_valid:
        merged = make_valid(merged)
    if isinstance(merged, (Polygon, MultiPolygon)) and not merged.is_empty:
        return merged
    polys = _extract_polygons(merged)
    if not polys:
        return None
    if len(polys) == 1:
        return polys[0]
    return MultiPolygon(polys)


def _knockout_pad_items(
    pad_shape: PlacedShape,
    glyph_items: tuple[PlacedItem, ...],
    *,
    layer_name: str,
    layer_key: str,
    kind: str,
    id_prefix: str,
    pad_poly: Polygon | None = None,
    glyph_union: Polygon | MultiPolygon | None = None,
) -> list[PlacedArea]:
    """Subtract vector/TrueType glyph polygons from ``pad_shape`` and repair on the nm grid."""
    target_pad = pad_poly if pad_poly is not None else shape_to_polygon(pad_shape)
    if target_pad is None or target_pad.is_empty:
        return []
    target_glyph = (
        glyph_union if glyph_union is not None else _glyph_union_polygon(glyph_items)
    )
    if target_glyph is None:
        return []

    if not target_pad.is_valid:
        target_pad = make_valid(target_pad)
    if not target_glyph.is_valid:
        target_glyph = make_valid(target_glyph)

    diff = target_pad.difference(target_glyph)
    parts = sorted(
        _extract_polygons(diff),
        key=lambda part: (part.bounds, -part.area),
    )
    if not parts:
        return []

    out: list[PlacedArea] = []
    out_idx = 0
    for part in parts:
        try:
            region = _polygon_region(part)
            repaired_list = repair_text_region(region)
        except (DegenerateGeometryError, ValueError):
            continue
        for repaired in repaired_list:
            outer_pts = tuple(
                (float(pt.x), float(pt.y)) for pt in repaired.outer.points
            )
            hole_rings = tuple(
                tuple((float(pt.x), float(pt.y)) for pt in h.points)
                for h in repaired.holes
            )
            if len(outer_pts) < 3:
                continue
            out.append(
                PlacedArea(
                    layer=layer_name,
                    net=None,
                    kind=kind,
                    id=f"{id_prefix}.ko{out_idx}",
                    source=None,
                    shape=PlacedOutline(pieces=outer_pts, holes=hole_rings),
                    layer_key=layer_key,
                )
            )
            out_idx += 1
    return out


def _upright_angle_deg(angle_deg: float) -> float:
    """Normalize an orientation angle into readable upright range ``(-90, +90]``."""
    norm = (float(angle_deg) + 90.0) % 180.0 - 90.0
    if norm <= -90.0:
        norm += 180.0
    return 0.0 if abs(norm) <= 1e-6 else norm


_PAD_ELONGATION_MIN_RATIO = 0.80  # Require >= 1.25:1 elongation before tilting 90 deg


def _nearly_square_primary_angle_deg(
    e0: float,
    a0: float,
    e1: float,
    a1: float,
) -> float | None:
    if abs(abs(a0) - abs(a1)) <= 1e-3:
        if abs(e0 - e1) > 1.0:
            best = a0 if e0 >= e1 else a1
        else:
            best = a0 if a0 >= a1 else a1
    else:
        best = a0 if abs(a0) <= abs(a1) else a1
    return None if abs(best) <= 1e-3 else best


def _component_oblique_angle_deg(comp: FabComponent) -> float | None:
    """Return upright component angle in ``(-90, +90]`` if oblique, else ``None``."""
    raw = math.degrees(math.atan2(comp.placement.b, comp.placement.a))
    norm = _upright_angle_deg(raw)
    if abs(norm) <= 1e-3 or abs(abs(norm) - 90.0) <= 1e-3:
        return None
    return norm


def _polarity_label_angle_deg(
    comp: FabComponent,
    pad_shape: PlacedShape,
    orientation: str,
) -> float:
    if orientation != "pad":
        return 0.0
    comp_ang = _component_oblique_angle_deg(comp)
    if comp_ang is not None:
        return comp_ang
    pad_ang = _pad_shape_primary_angle_deg(pad_shape)
    if pad_ang is not None and abs(pad_ang) > 1e-3 and abs(abs(pad_ang) - 90.0) > 1e-3:
        return pad_ang
    return 0.0


def _pad_shape_primary_angle_deg(shape: PlacedShape) -> float | None:
    """Return the pad's long-axis orientation angle in ``(-90, +90]``, or ``None`` if rotationally symmetric."""
    if isinstance(shape, PlacedRect):
        c0, c1, c2 = shape.corners[0], shape.corners[1], shape.corners[2]
        e0 = math.dist(c0, c1)
        e1 = math.dist(c1, c2)
        max_e = max(e0, e1)
        if max_e <= 1.0:
            return None
        if min(e0, e1) / max_e >= _PAD_ELONGATION_MIN_RATIO:
            a0 = _upright_angle_deg(
                math.degrees(math.atan2(c1[1] - c0[1], c1[0] - c0[0]))
            )
            a1 = _upright_angle_deg(
                math.degrees(math.atan2(c2[1] - c1[1], c2[0] - c1[0]))
            )
            return _nearly_square_primary_angle_deg(e0, a0, e1, a1)
        p0, p1 = (c0, c1) if e0 >= e1 else (c1, c2)
        return _upright_angle_deg(
            math.degrees(math.atan2(p1[1] - p0[1], p1[0] - p0[0]))
        )
    if isinstance(shape, PlacedCapsule):
        span = math.dist(shape.start, shape.end)
        if span <= 1.0:
            return None
        angle = _upright_angle_deg(
            math.degrees(
                math.atan2(shape.end[1] - shape.start[1], shape.end[0] - shape.start[0])
            )
        )
        # Consistent >= 1.25:1 elongation rule: total_len = span + 2r, width = 2r ->
        # width / total_len < 0.80 iff span > 0.5 * r.
        if span <= 0.5 * shape.radius and (
            abs(angle) <= 1e-3 or abs(abs(angle) - 90.0) <= 1e-3
        ):
            return None
        return angle
    if isinstance(shape, PlacedOutline):
        poly = shape_to_polygon(shape)
        if poly is not None and not poly.is_empty:
            mrr = poly.minimum_rotated_rectangle
            if isinstance(mrr, Polygon) and len(mrr.exterior.coords) >= 4:
                coords = list(mrr.exterior.coords)
                e0 = math.dist(coords[0], coords[1])
                e1 = math.dist(coords[1], coords[2])
                if max(e0, e1) > 1.0:
                    if min(e0, e1) / max(e0, e1) >= _PAD_ELONGATION_MIN_RATIO:
                        a0 = _upright_angle_deg(
                            math.degrees(
                                math.atan2(
                                    coords[1][1] - coords[0][1],
                                    coords[1][0] - coords[0][0],
                                )
                            )
                        )
                        a1 = _upright_angle_deg(
                            math.degrees(
                                math.atan2(
                                    coords[2][1] - coords[1][1],
                                    coords[2][0] - coords[1][0],
                                )
                            )
                        )
                        return _nearly_square_primary_angle_deg(e0, a0, e1, a1)
                    if e1 > e0:
                        p0, p1 = coords[1], coords[2]
                    else:
                        p0, p1 = coords[0], coords[1]
                    return _upright_angle_deg(
                        math.degrees(math.atan2(p1[1] - p0[1], p1[0] - p0[0]))
                    )
    return None


def _pad_label_candidate_angles(
    shape: PlacedShape,
    *,
    allow_rotate_90: bool,
    orientation: str | None = None,
    forced_angle_deg: float | None = None,
) -> tuple[float, ...]:
    if forced_angle_deg is not None:
        return (forced_angle_deg,)
    if orientation == "upright":
        return (0.0,)
    if orientation == "orthogonal":
        base = _pad_shape_primary_angle_deg(shape)
        if base is None:
            return (0.0,)
        # Follow the pad's long axis snapped to 0 deg (horizontal) or 90 deg (vertical),
        # so single-digit labels (1-9) never flip sideways on horizontal QFP/SMD pads.
        return (0.0,) if abs(base) <= 45.0 else (90.0,)
    if orientation == "pad":
        base = _pad_shape_primary_angle_deg(shape)
        return (0.0,) if base is None else (base,)

    if not allow_rotate_90:
        return (0.0,)
    base = _pad_shape_primary_angle_deg(shape)
    return (0.0,) if base is None else (base,)


def _inset_pad_polygon(shape: PlacedShape, *, knockout: bool) -> Polygon | None:
    pad_poly = shape_to_polygon(shape)
    if pad_poly is None or pad_poly.is_empty:
        return None
    min_dim = _shape_min_dim(shape)
    margin = min(min_dim * (0.12 if knockout else 0.08), 120_000.0)
    inset = pad_poly.buffer(-margin) if margin > 0.0 else pad_poly
    if inset.is_empty:
        inset = pad_poly.buffer(-min_dim * 0.04)
    if inset.is_empty:
        inset = pad_poly
    if isinstance(inset, Polygon) and not inset.is_empty:
        return inset
    polys = _extract_polygons(inset)
    return max(polys, key=lambda p: p.area) if polys else pad_poly


def fit_pad_label_geometry(
    shape: PlacedShape,
    label: str,
    *,
    font_mode: VirtualFontMode = "stroke",
    stroke_font: VirtualStrokeFont = "sans_serif",
    font_family: str = "Arial",
    font_bold: bool = True,
    stroke_width_ratio: float = DEFAULT_STROKE_WIDTH_RATIO,
    knockout: bool = False,
    fill_ratio: float | None = None,
    min_height_nm: float = _MIN_PIN_LABEL_HEIGHT_NM,
    max_height_nm: float = _MAX_PAD_LABEL_HEIGHT_NM,
    allow_rotate_90: bool = False,
    orientation: str | None = None,
    forced_angle_deg: float | None = None,
) -> tuple[PlacedPoint, float, float] | None:
    """Fit ``label`` strictly inside an inset of the actual pad polygon."""
    aspect = measure_text_aspect(
        label,
        font_mode=font_mode,
        stroke_font=stroke_font,
        font_family=font_family,
        font_bold=font_bold,
    )
    denom = max(aspect, 0.35)
    eff_fill = (
        max(0.10, min(1.0, float(fill_ratio)))
        if fill_ratio is not None
        else _PAD_LABEL_FILL_RATIO
    )
    target = _inset_pad_polygon(shape, knockout=knockout)
    if target is None:
        center, pw, ph = _shape_bounds_wh(shape)
        if pw <= 0.0 or ph <= 0.0:
            return None
        height = min(
            ph * eff_fill,
            (pw * eff_fill) / denom,
            max_height_nm,
        )
        return (center, height, 0.0) if height >= min_height_nm else None

    center = _shape_center(shape)
    if not target.contains(Point(center)):
        rp = target.representative_point()
        center = (float(rp.x), float(rp.y))

    min_x, min_y, max_x, max_y = target.bounds
    max_span = math.hypot(max_x - min_x, max_y - min_y)
    if max_span <= 0.0:
        return None
    upper_bound = min(max_height_nm, max_span)
    stroke_pad = stroke_width_ratio if font_mode == "stroke" else 0.0

    best_h = 0.0
    best_angle = 0.0
    for angle in _pad_label_candidate_angles(
        shape,
        allow_rotate_90=allow_rotate_90,
        orientation=orientation,
        forced_angle_deg=forced_angle_deg,
    ):
        lo = 0.0
        hi = upper_bound
        for _ in range(14):
            mid = 0.5 * (lo + hi)
            eff_w = mid * denom + mid * stroke_pad
            eff_h = mid + mid * stroke_pad
            rect = box(
                center[0] - 0.5 * eff_w,
                center[1] - 0.5 * eff_h,
                center[0] + 0.5 * eff_w,
                center[1] + 0.5 * eff_h,
            )
            if abs(angle) > 1e-6:
                rect = affinity.rotate(rect, angle, origin=center)
            if target.covers(rect):
                lo = mid
            else:
                hi = mid
        threshold = (
            best_h * 1.08 if abs(best_angle) <= 1e-6 and abs(angle) > 1e-6 else best_h
        )
        if lo > threshold:
            best_h = lo
            best_angle = angle

    if fill_ratio is not None:
        # _inset_pad_polygon leaves ~84% of the pad interior (76% for knockout).
        # Scale proportionally when caller requests a tighter fill_ratio.
        inset_frac = 0.76 if knockout else 0.84
        if eff_fill < inset_frac:
            best_h *= eff_fill / inset_frac

    best_h = min(best_h, max_height_nm)
    if best_h < min_height_nm:
        return None
    return center, best_h, best_angle


def _fit_pad_label_geometry(
    shape: PlacedShape,
    label: str,
    options: VirtualLayerOptions,
    *,
    knockout: bool = False,
    min_height_nm: float,
    allow_rotate_90: bool = False,
) -> tuple[PlacedPoint, float, float] | None:
    """Fit ``label`` strictly inside an inset of the actual pad polygon."""
    return fit_pad_label_geometry(
        shape,
        label,
        font_mode=options.font_mode,
        stroke_font=options.stroke_font,
        font_family=options.font_family,
        font_bold=options.font_bold,
        knockout=knockout,
        min_height_nm=min_height_nm,
        allow_rotate_90=allow_rotate_90,
    )


def emit_pad_label(
    shape: PlacedShape,
    label: str,
    side: Literal["top", "bottom"],
    *,
    font_mode: VirtualFontMode = "stroke",
    stroke_font: VirtualStrokeFont = "sans_serif",
    font_family: str = "Arial",
    font_bold: bool = True,
    stroke_width_ratio: float = DEFAULT_STROKE_WIDTH_RATIO,
    knockout: bool = False,
    fill_ratio: float | None = None,
    min_height_nm: float = _MIN_PIN_LABEL_HEIGHT_NM,
    max_height_nm: float = _MAX_PAD_LABEL_HEIGHT_NM,
    allow_rotate_90: bool = True,
    orientation: str | None = None,
    forced_angle_deg: float | None = None,
    layer_name: str,
    layer_key: str,
    kind: str,
    id_prefix: str,
    color: str = _PIN1_COLOR,
    opacity: float = 1.0,
) -> tuple[list[PlacedItem], dict[str, VirtualItemStyle]]:
    """Fit and render a pad-bounded text label (or geometric knockout) for ``shape``."""
    fitted = fit_pad_label_geometry(
        shape,
        label,
        font_mode=font_mode,
        stroke_font=stroke_font,
        font_family=font_family,
        font_bold=font_bold,
        stroke_width_ratio=stroke_width_ratio,
        knockout=knockout,
        fill_ratio=fill_ratio,
        min_height_nm=min_height_nm,
        max_height_nm=max_height_nm,
        allow_rotate_90=allow_rotate_90,
        orientation=orientation,
        forced_angle_deg=forced_angle_deg,
    )
    if fitted is None:
        return [], {}
    center, height, angle = fitted

    if knockout:
        pad_poly = shape_to_polygon(shape)
        if pad_poly is not None and not pad_poly.is_empty:
            min_rim = min(_shape_min_dim(shape) * 0.03, 25_000.0)
            safe_pad = pad_poly.buffer(-min_rim) if min_rim > 0.0 else pad_poly
            if safe_pad.is_empty:
                safe_pad = pad_poly
            chosen_rendered: tuple[PlacedItem, ...] = ()
            chosen_union: Polygon | MultiPolygon | None = None
            for scale in (1.0, 0.85, 0.72):
                cand_h = height * scale
                if cand_h < min_height_nm and chosen_rendered:
                    break
                rendered = centered_text_items(
                    label,
                    center,
                    cand_h,
                    angle_deg=angle,
                    mirror_x=(side == "bottom"),
                    font_mode=font_mode,
                    stroke_font=stroke_font,
                    font_family=font_family,
                    font_bold=font_bold,
                    stroke_width_ratio=stroke_width_ratio,
                    layer_name=layer_name,
                    layer_key=layer_key,
                    kind=kind,
                    id_prefix=id_prefix,
                )
                if not rendered:
                    continue
                g_union = _glyph_union_polygon(rendered)
                chosen_rendered = rendered
                chosen_union = g_union
                if g_union is not None and safe_pad.covers(g_union):
                    break
            if chosen_rendered:
                ko_items = _knockout_pad_items(
                    shape,
                    chosen_rendered,
                    layer_name=layer_name,
                    layer_key=layer_key,
                    kind=kind,
                    id_prefix=id_prefix,
                    pad_poly=pad_poly,
                    glyph_union=chosen_union,
                )
                if ko_items:
                    ko_style = VirtualItemStyle(fill=color)
                    return list(ko_items), {item.id: ko_style for item in ko_items}
                label_style = VirtualItemStyle(
                    fill=color,
                    stroke=color,
                    opacity=opacity,
                )
                return list(chosen_rendered), {
                    item.id: label_style for item in chosen_rendered
                }
        return [], {}

    rendered = centered_text_items(
        label,
        center,
        height,
        angle_deg=angle,
        mirror_x=(side == "bottom"),
        font_mode=font_mode,
        stroke_font=stroke_font,
        font_family=font_family,
        font_bold=font_bold,
        stroke_width_ratio=stroke_width_ratio,
        layer_name=layer_name,
        layer_key=layer_key,
        kind=kind,
        id_prefix=id_prefix,
    )
    if not rendered:
        return [], {}
    label_style = VirtualItemStyle(
        fill=color,
        stroke=color,
        opacity=opacity,
    )
    return list(rendered), {item.id: label_style for item in rendered}


def _emit_pad_label(
    shape: PlacedShape,
    label: str,
    side: Literal["top", "bottom"],
    options: VirtualLayerOptions,
    *,
    knockout: bool,
    min_height_nm: float,
    allow_rotate_90: bool,
    orientation: str | None = None,
    forced_angle_deg: float | None = None,
    layer_name: str,
    layer_key: str,
    kind: str,
    id_prefix: str,
    opacity: float = _DIODE_AK_SVG_OPACITY,
) -> tuple[list[PlacedItem], dict[str, VirtualItemStyle]]:
    return emit_pad_label(
        shape,
        label,
        side,
        font_mode=options.font_mode,
        stroke_font=options.stroke_font,
        font_family=options.font_family,
        font_bold=options.font_bold,
        knockout=knockout,
        min_height_nm=min_height_nm,
        allow_rotate_90=allow_rotate_90,
        orientation=orientation,
        forced_angle_deg=forced_angle_deg,
        layer_name=layer_name,
        layer_key=layer_key,
        kind=kind,
        id_prefix=id_prefix,
        color=_PIN1_COLOR,
        opacity=opacity,
    )


def _pin_pad_shape(
    comp: FabComponent,
    pin: FabComponentPin,
    lands_by_owner: dict[str, PlacedLand],
    lands_by_comp_pin: dict[tuple[str, str], PlacedLand],
    hole_shapes: dict[str, PlacedShape],
) -> tuple[PlacedLand | None, PlacedShape | None, PlacedShape | None]:
    owner_id = pin.owner if isinstance(pin.owner, str) else None
    land = (
        lands_by_owner.get(owner_id) if owner_id is not None else None
    ) or lands_by_comp_pin.get((comp.id, pin.name.strip().casefold()))
    hole = hole_shapes.get(owner_id) if owner_id is not None else None
    pad_shape = land.shape if land is not None else hole
    return land, hole, pad_shape


def _pad_group_label_items(
    comp: FabComponent,
    side: Literal["top", "bottom"],
    options: VirtualLayerOptions,
    *,
    labeled_groups: tuple[tuple[str, str, tuple[FabComponentPin, ...]], ...],
    knockout: bool,
    lands_by_owner: dict[str, PlacedLand],
    lands_by_comp_pin: dict[tuple[str, str], PlacedLand],
    hole_shapes: dict[str, PlacedShape],
    layer_name: str,
    layer_key: str,
    kind: str,
) -> tuple[list[PlacedItem], dict[str, VirtualItemStyle]]:
    """Render pad-bounded labels (``A``/``K``, ``+``/``-``, or custom symbol) on pin groups."""
    out_items: list[PlacedItem] = []
    out_styles: dict[str, VirtualItemStyle] = {}
    for label, id_tag, pins in labeled_groups:
        seen_pads: set[str] = set()
        for pin in pins:
            owner_id = pin.owner if isinstance(pin.owner, str) else None
            pin_key = owner_id or pin.name.strip().casefold()
            if pin_key in seen_pads:
                continue
            seen_pads.add(pin_key)
            _, _, pad_shape = _pin_pad_shape(
                comp, pin, lands_by_owner, lands_by_comp_pin, hole_shapes
            )
            if pad_shape is None:
                continue
            pol_angle = _polarity_label_angle_deg(
                comp, pad_shape, options.pin1.label_orientation
            )
            emitted, emitted_styles = _emit_pad_label(
                pad_shape,
                label,
                side,
                options,
                knockout=knockout,
                min_height_nm=_MIN_DIODE_AK_HEIGHT_NM,
                allow_rotate_90=(options.pin1.label_orientation != "upright"),
                orientation=options.pin1.label_orientation,
                forced_angle_deg=pol_angle,
                layer_name=layer_name,
                layer_key=layer_key,
                kind=kind,
                id_prefix=f"pin1.{comp.id}.{id_tag}.{pin.name.strip()}",
            )
            out_items.extend(emitted)
            out_styles.update(emitted_styles)
    return out_items, out_styles


def _resolve_explicit_polarity_pins(
    comp: FabComponent,
    pins: tuple[FabComponentPin, ...],
    override: Pin1Override | None,
    options: VirtualLayerOptions,
    *,
    view: FabView | None = None,
    collector: VirtualDiagnosticCollector | None = None,
) -> tuple[tuple[FabComponentPin, ...], tuple[FabComponentPin, ...]] | None:
    """Resolve explicit ``POSITIVE_PAD`` / ``NEGATIVE_PAD`` from override or component params.

    Never infers ``-`` onto unrelated pins of multi-pin components.
    """
    cfg = options.pin1
    pos_raw = (
        override.positive_pad
        if override is not None and override.positive_pad is not None
        else _comp_param(
            comp,
            cfg.positive_parameter,
            view=view,
            parameter_source=options.parameter_source,
            collector=collector,
        )
    )
    neg_raw = (
        override.negative_pad
        if override is not None and override.negative_pad is not None
        else _comp_param(
            comp,
            cfg.negative_parameter,
            view=view,
            parameter_source=options.parameter_source,
            collector=collector,
        )
    )
    pos_spec = (
        pos_raw
        if pos_raw is not None and pos_raw.strip().lower() not in _SUPPRESS_PAD_TOKENS
        else None
    )
    neg_spec = (
        neg_raw
        if neg_raw is not None and neg_raw.strip().lower() not in _SUPPRESS_PAD_TOKENS
        else None
    )
    if pos_spec is None and neg_spec is None:
        return None

    unique_names = {p.name.strip().casefold() for p in pins if p.name.strip()}
    pos_pins: tuple[FabComponentPin, ...] = ()
    neg_pins: tuple[FabComponentPin, ...] = ()
    if pos_spec is not None:
        pos_pins, pos_rest = _split_pins_by_name(pins, pos_spec)
    else:
        pos_rest = ()
    if neg_spec is not None:
        neg_pins, neg_rest = _split_pins_by_name(pins, neg_spec)
    else:
        neg_rest = ()

    # Infer the opposite pole ONLY on 2-terminal parts when one pole is declared.
    if pos_spec is not None and neg_spec is None and len(unique_names) == 2:
        neg_pins = pos_rest
    elif neg_spec is not None and pos_spec is None and len(unique_names) == 2:
        pos_pins = neg_rest

    if not pos_pins and not neg_pins:
        return None
    return pos_pins, neg_pins


def _smd_marker_radius_nm(shape: PlacedShape, options: VirtualLayerOptions) -> float:
    cfg = options.pin1
    min_r = max(0.0, float(cfg.min_dot_diameter_mm)) * 500_000.0
    max_r = max(min_r, float(cfg.max_dot_diameter_mm)) * 500_000.0
    if cfg.dot_diameter_mm is not None:
        return max(10_000.0, float(cfg.dot_diameter_mm) * 500_000.0)
    min_dim = _shape_min_dim(shape)
    return min(max(min_dim * 0.35, min_r), max_r)


def _emit_pin1_marker(
    comp: FabComponent,
    pin: FabComponentPin,
    *,
    is_grid: bool,
    side: Literal["top", "bottom"],
    style: Pin1Style,
    knockout: bool,
    custom_symbol: str | None,
    options: VirtualLayerOptions,
    lands_by_owner: dict[str, PlacedLand],
    lands_by_comp_pin: dict[tuple[str, str], PlacedLand],
    hole_shapes: dict[str, PlacedShape],
    layer_name: str,
    layer_key: str,
) -> tuple[list[PlacedItem], dict[str, VirtualItemStyle]]:
    """Emit the Pin 1 marker for ``pin`` according to ``style``, ``knockout``, and ``custom_symbol``."""
    cfg = options.pin1
    land, hole_shape, pad_shape = _pin_pad_shape(
        comp, pin, lands_by_owner, lands_by_comp_pin, hole_shapes
    )
    pin_label = pin.name.strip()
    item_id = f"pin1.{comp.id}.{pin_label}"

    # Custom symbol override takes precedence over geometric dot/square/pad.
    if custom_symbol is not None and custom_symbol.strip() and pad_shape is not None:
        emitted, emitted_styles = _emit_pad_label(
            pad_shape,
            custom_symbol.strip(),
            side,
            options,
            knockout=knockout,
            min_height_nm=_MIN_PIN_LABEL_HEIGHT_NM,
            allow_rotate_90=(cfg.label_orientation != "upright"),
            orientation=cfg.label_orientation,
            layer_name=layer_name,
            layer_key=layer_key,
            kind="pin1_symbol_label",
            id_prefix=f"pin1.{comp.id}.sym.{pin_label}",
            opacity=1.0,
        )
        if emitted:
            return emitted, emitted_styles

    # Style "pin_label": vector pin designator fitted inside pad (fallback to "dot" if too small).
    if style == "pin_label" and pad_shape is not None:
        emitted, emitted_styles = _emit_pad_label(
            pad_shape,
            pin_label,
            side,
            options,
            knockout=knockout,
            min_height_nm=_MIN_PIN_LABEL_HEIGHT_NM,
            allow_rotate_90=(cfg.label_orientation != "upright"),
            orientation=cfg.label_orientation,
            layer_name=layer_name,
            layer_key=layer_key,
            kind="pin1_label",
            id_prefix=item_id,
            opacity=1.0,
        )
        if emitted:
            return emitted, emitted_styles

    # Style "pad": full copper pad shape (fallback to hole shape).
    min_r = max(0.0, float(cfg.min_dot_diameter_mm)) * 500_000.0
    marker_shape: PlacedShape | None = None
    if style == "pad":
        marker_shape = pad_shape
    elif hole_shape is not None:
        # Through-hole Pin 1: drilled hole or slot.
        if isinstance(hole_shape, PlacedDisk):
            marker_shape = PlacedDisk(
                hole_shape.center,
                max(hole_shape.radius, min_r if min_r > 0.0 else _MIN_SMD_RADIUS_NM),
            )
        else:
            marker_shape = hole_shape
    elif is_grid and cfg.grid_pad_fill and land is not None:
        marker_shape = land.shape
    elif land is not None:
        center = _shape_center(land.shape)
        radius = _smd_marker_radius_nm(land.shape, options)
        if style == "square":
            angle = _shape_orientation_rad(land.shape, comp)
            marker_shape = _rotated_square(center, radius, angle)
        else:
            marker_shape = PlacedDisk(center, radius)

    if marker_shape is None:
        return [], {}
    area = PlacedArea(
        layer=layer_name,
        net=None,
        kind="pin1_marker",
        id=item_id,
        source=None,
        shape=marker_shape,
        layer_key=layer_key,
    )
    marker_style = VirtualItemStyle(
        fill=_PIN1_COLOR,
        stroke=_PIN1_STROKE,
        halo_color=_PIN1_HALO,
        halo_width_nm=120_000.0,
    )
    return [area], {item_id: marker_style}


def _find_pin_by_name(
    pins: tuple[FabComponentPin, ...], name: str
) -> FabComponentPin | None:
    wanted = name.strip().casefold()
    for pin in pins:
        if pin.name.strip().casefold() == wanted:
            return pin
    return None


def _select_pin1(
    component: FabComponent,
    *,
    excluded_prefixes: frozenset[str],
    two_pin_excluded_prefixes: frozenset[str] = frozenset(),
    explicit_polarity_params: tuple[str, ...] = (),
    overrides: dict[str, Pin1Override],
    visibility: ComponentVisibilityPolicy,
    pad_parameter: str = "PIN1_PAD",
    visibility_mode: Literal["all", "explicit"] = "all",
    view: FabView | None = None,
    parameter_source: VirtualParameterSource = "pcb_then_schematic",
    collector: VirtualDiagnosticCollector | None = None,
) -> tuple[FabComponentPin, bool] | None:
    """Return ``(pin, is_grid)`` for generic Pin 1 selection of ``component``, or None."""
    if not component.fitted:
        return None
    pins = component.pins
    if isinstance(pins, type(UNSET)) or not pins:
        return None

    ref = (
        component.output_designator
        if isinstance(component.output_designator, str) and component.output_designator
        else component.designator
    ).strip()
    override = lookup_designator_override(overrides, component)
    override_enabled = override.enabled if override is not None else None
    visible = resolve_component_visibility(
        component,
        "pin1",
        visibility,
        override=override_enabled,
        extra_excluded_prefixes=excluded_prefixes,
        visibility_mode=visibility_mode,
        view=view,
        parameter_source=parameter_source,
        collector=collector,
    )
    if not visible:
        return None

    explicit_opt_in = has_explicit_visibility_opt_in(
        component,
        "pin1",
        visibility,
        override=override_enabled,
        view=view,
        parameter_source=parameter_source,
        collector=collector,
    )
    unique_names = sorted({pin.name.strip() for pin in pins if pin.name.strip()})
    pad_param_val = _comp_param(
        component,
        pad_parameter,
        view=view,
        parameter_source=parameter_source,
        collector=collector,
    )
    if (
        len(unique_names) < 2
        and (override is None or override.pad is None)
        and pad_param_val is None
        and not explicit_opt_in
    ):
        return None
    if (
        len(unique_names) == 2
        and _designator_prefix(ref) in two_pin_excluded_prefixes
        and (override is None or override.pad is None)
        and pad_param_val is None
        and not explicit_opt_in
        and not any(
            _comp_param(
                component,
                pname,
                view=view,
                parameter_source=parameter_source,
                collector=collector,
            )
            is not None
            for pname in explicit_polarity_params
        )
    ):
        return None

    selected_name = choose_pin1_pad_designator(
        unique_names,
        override=override.pad if override is not None else None,
        component_designator=ref,
        pad_parameter_value=pad_param_val,
    )
    if selected_name is None:
        return None

    pin = _find_pin_by_name(pins, selected_name)
    if pin is None:
        return None
    return pin, (is_grid_pad_designator(pin.name) or _is_grid_package(pins))


def _resolve_explicit_pin1_marker_pin(
    comp: FabComponent,
    pins: tuple[FabComponentPin, ...],
    override_pad: str | None,
    pin1_param: str | None,
) -> tuple[FabComponentPin, bool] | None:
    unique_names = sorted({p.name.strip() for p in pins if p.name.strip()})
    ref = (
        comp.output_designator
        if isinstance(comp.output_designator, str) and comp.output_designator
        else comp.designator
    ).strip()
    chosen_name = choose_pin1_pad_designator(
        unique_names,
        override=override_pad,
        component_designator=ref,
        pad_parameter_value=pin1_param,
    )
    if chosen_name is None:
        return None
    chosen_pin = _find_pin_by_name(pins, chosen_name)
    if chosen_pin is None:
        return None
    is_grid = is_grid_pad_designator(chosen_pin.name) or _is_grid_package(pins)
    return chosen_pin, is_grid


def _resolve_auto_labeled_groups(
    comp: FabComponent,
    options: VirtualLayerOptions,
    diode_prefixes: frozenset[str],
    *,
    view: FabView | None = None,
    collector: VirtualDiagnosticCollector | None = None,
) -> tuple[str, tuple[tuple[str, str, tuple[FabComponentPin, ...]], ...]] | None:
    cfg = options.pin1
    if cfg.diode_ak_labels:
        resolved_diode = resolve_diode_component(
            comp,
            options,
            prefixes=diode_prefixes,
            view=view,
            collector=collector,
        )
        if resolved_diode is not None:
            if resolved_diode.diode_type == "bidirectional_tvs":
                return ("pin1_diode_label", ())
            return (
                "pin1_diode_label",
                (
                    ("A", "diode_A", resolved_diode.anode_pins),
                    ("K", "diode_K", resolved_diode.cathode_pins),
                ),
            )
    if cfg.cap_polarity_labels:
        resolved_cap = resolve_capacitor_component(
            comp, options, view=view, collector=collector
        )
        if resolved_cap is not None and resolved_cap.polarized:
            return (
                "pin1_polarity_label",
                (
                    ("+", "cap_pos", resolved_cap.positive_pins),
                    ("-", "cap_neg", resolved_cap.negative_pins),
                ),
            )
    return None


def _resolve_component_pin1_items(
    comp: FabComponent,
    side: Literal["top", "bottom"],
    options: VirtualLayerOptions,
    *,
    view: FabView,
    collector: VirtualDiagnosticCollector,
    excluded: frozenset[str],
    two_pin_excluded: frozenset[str],
    overrides: dict[str, Pin1Override],
    diode_prefixes: frozenset[str],
    lands_by_owner: dict[str, PlacedLand],
    lands_by_comp_pin: dict[tuple[str, str], PlacedLand],
    hole_shapes: dict[str, PlacedShape],
    layer_name: str,
    layer_key: str,
) -> tuple[list[PlacedItem], dict[str, VirtualItemStyle]]:
    pins = comp.pins
    if isinstance(pins, type(UNSET)) or not pins:
        return [], {}

    cfg = options.pin1
    override = lookup_designator_override(overrides, comp)

    if not resolve_component_visibility(
        comp,
        "pin1",
        options.visibility,
        override=(override.enabled if override is not None else None),
        extra_excluded_prefixes=(),
        visibility_mode=cfg.visibility_mode,
        view=view,
        parameter_source=options.parameter_source,
        collector=collector,
    ):
        return [], {}

    effective_style: Pin1Style = (
        override.style
        if override is not None and override.style is not None
        else cfg.style
    )
    effective_knockout: bool = (
        override.knockout
        if override is not None and override.knockout is not None
        else cfg.knockout
    )
    custom_symbol = override.symbol if override is not None else None

    explicit_pol = _resolve_explicit_polarity_pins(
        comp, pins, override, options, view=view, collector=collector
    )
    if explicit_pol is not None:
        pos_pins, neg_pins = explicit_pol
        return _pad_group_label_items(
            comp,
            side,
            options,
            labeled_groups=(("+", "pol_pos", pos_pins), ("-", "pol_neg", neg_pins)),
            knockout=effective_knockout,
            lands_by_owner=lands_by_owner,
            lands_by_comp_pin=lands_by_comp_pin,
            hole_shapes=hole_shapes,
            layer_name=layer_name,
            layer_key=layer_key,
            kind="pin1_polarity_label",
        )

    override_pad = override.pad if override is not None else None
    pin1_param = _comp_param(
        comp,
        cfg.pad_parameter,
        view=view,
        parameter_source=options.parameter_source,
        collector=collector,
    )
    if override_pad is not None or pin1_param is not None:
        explicit_marker = _resolve_explicit_pin1_marker_pin(
            comp, pins, override_pad, pin1_param
        )
        if explicit_marker is None:
            return [], {}
        chosen_pin, is_grid = explicit_marker
        return _emit_pin1_marker(
            comp,
            chosen_pin,
            is_grid=is_grid,
            side=side,
            style=effective_style,
            knockout=effective_knockout,
            custom_symbol=custom_symbol,
            options=options,
            lands_by_owner=lands_by_owner,
            lands_by_comp_pin=lands_by_comp_pin,
            hole_shapes=hole_shapes,
            layer_name=layer_name,
            layer_key=layer_key,
        )

    if cfg.inductor_polarity_markers:
        resolved_ind = resolve_inductor_component(
            comp, options, view=view, collector=collector
        )
        if (
            resolved_ind is not None
            and resolved_ind.polarized
            and resolved_ind.polarity_pins
        ):
            return _emit_pin1_marker(
                comp,
                resolved_ind.polarity_pins[0],
                is_grid=False,
                side=side,
                style=effective_style,
                knockout=effective_knockout,
                custom_symbol=custom_symbol,
                options=options,
                lands_by_owner=lands_by_owner,
                lands_by_comp_pin=lands_by_comp_pin,
                hole_shapes=hole_shapes,
                layer_name=layer_name,
                layer_key=layer_key,
            )

    auto_groups = _resolve_auto_labeled_groups(
        comp, options, diode_prefixes, view=view, collector=collector
    )
    if auto_groups is not None:
        kind, labeled_groups = auto_groups
        return _pad_group_label_items(
            comp,
            side,
            options,
            labeled_groups=labeled_groups,
            knockout=effective_knockout,
            lands_by_owner=lands_by_owner,
            lands_by_comp_pin=lands_by_comp_pin,
            hole_shapes=hole_shapes,
            layer_name=layer_name,
            layer_key=layer_key,
            kind=kind,
        )

    selected = _select_pin1(
        comp,
        excluded_prefixes=excluded,
        two_pin_excluded_prefixes=two_pin_excluded,
        explicit_polarity_params=(
            options.diodes.cathode_parameter,
            options.diodes.anode_parameter,
        ),
        overrides=overrides,
        visibility=options.visibility,
        pad_parameter=cfg.pad_parameter,
        visibility_mode=cfg.visibility_mode,
        view=view,
        parameter_source=options.parameter_source,
        collector=collector,
    )
    if selected is None:
        return [], {}
    pin, is_grid = selected
    return _emit_pin1_marker(
        comp,
        pin,
        is_grid=is_grid,
        side=side,
        style=effective_style,
        knockout=effective_knockout,
        custom_symbol=custom_symbol,
        options=options,
        lands_by_owner=lands_by_owner,
        lands_by_comp_pin=lands_by_comp_pin,
        hole_shapes=hole_shapes,
        layer_name=layer_name,
        layer_key=layer_key,
    )


def build_pin1_layer(
    view: FabView,
    side: Literal["top", "bottom"],
    options: VirtualLayerOptions,
) -> VirtualLayerResult:
    """Build ``PIN1_TOP`` or ``PIN1_BOTTOM``."""
    key = "PIN1_TOP" if side == "top" else "PIN1_BOTTOM"
    spec = VIRTUAL_LAYER_SPECS[key]
    layer = PlacedLayer(spec.name, spec.role, spec.side)

    cfg = options.pin1
    excluded = frozenset(p.strip().upper() for p in cfg.exclude_designator_prefixes)
    two_pin_excluded = frozenset(
        p.strip().upper() for p in cfg.exclude_two_pin_prefixes if p.strip()
    )
    overrides = dict(cfg.overrides)
    diode_prefixes = frozenset(
        p.strip().upper() for p in options.diodes.designator_prefixes if p.strip()
    )

    lands_by_owner, lands_by_comp_pin = _copper_lands(view, side)
    hole_shapes = _hole_shapes_by_owner(view)

    items: list[PlacedItem] = []
    styles: dict[str, VirtualItemStyle] = {}
    owners: dict[str, str] = {}
    collector = VirtualDiagnosticCollector()

    for comp in view.placements():
        if comp.side != side or not is_component_fitted_for_assembly(
            comp, view, options.visibility
        ):
            continue
        comp_items, comp_styles = _resolve_component_pin1_items(
            comp,
            side,
            options,
            view=view,
            collector=collector,
            excluded=excluded,
            two_pin_excluded=two_pin_excluded,
            overrides=overrides,
            diode_prefixes=diode_prefixes,
            lands_by_owner=lands_by_owner,
            lands_by_comp_pin=lands_by_comp_pin,
            hole_shapes=hole_shapes,
            layer_name=spec.name,
            layer_key=spec.key,
        )
        for item in comp_items:
            items.append(item)
            owners[item.id] = comp.id
        styles.update(comp_styles)

    return VirtualLayerResult(
        key=spec.key,
        layer=layer,
        placed=tuple(items),
        styles=styles,
        color_mode=cfg.color_mode,
        owners=owners,
        diagnostics=collector.to_tuple(),
    )
