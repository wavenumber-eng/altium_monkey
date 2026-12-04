"""ODB++ standard parametric symbol matching and custom symbol deduplication."""

from __future__ import annotations

from dataclasses import dataclass

from altium_monkey.geom.generated import (
    GeomAnnulus2D,
    GeomArea2D,
    GeomCapsule2D,
    GeomChamferedRectangle2D,
    GeomDisk2D,
    GeomRectangle2D,
    GeomRoundedRectangle2D,
)

from .model import (
    OdbContour,
    OdbSegArc,
    OdbSurface,
    OdbSymbolDef,
)
from .naming import NameAllocator
from .units import (
    OdbUnits,
    coord_ticks,
    feature_size_ticks,
    format_feature_size,
    format_feature_size_from_ticks,
)

_CHAMFER_CORNER_CODE: dict[str, str] = {
    "upper_right": "1",
    "upper_left": "2",
    "lower_left": "3",
    "lower_right": "4",
}


@dataclass(frozen=True, slots=True)
class StandardSymbolMatch:
    """Result of matching a shape to a standard ODB++ parametric symbol."""

    name: str
    center_x_nm: int
    center_y_nm: int
    isotropic: bool


def round_symbol_name(diameter_nm: int, units: OdbUnits) -> str:
    """Format a standard ODB++ round symbol ``r<d>``."""

    return f"r{format_feature_size(diameter_nm, units)}"


def _positive_size(size_nm: int, units: OdbUnits) -> str | None:
    if size_nm <= 0:
        return None
    ticks = feature_size_ticks(size_nm, units)
    if ticks <= 0:
        return None
    return format_feature_size_from_ticks(ticks, units)


def _match_disk(shape: GeomDisk2D, units: OdbUnits) -> StandardSymbolMatch | None:
    diam = _positive_size(2 * shape.radius, units)
    if diam is None:
        return None
    return StandardSymbolMatch(f"r{diam}", shape.center.x, shape.center.y, True)


def _match_annulus(shape: GeomAnnulus2D, units: OdbUnits) -> StandardSymbolMatch | None:
    if shape.outer_radius <= shape.inner_radius:
        return None
    od = _positive_size(2 * shape.outer_radius, units)
    if od is None:
        return None
    id_str = _positive_size(2 * shape.inner_radius, units)
    name = f"r{od}" if id_str is None else f"donut_r{od}x{id_str}"
    return StandardSymbolMatch(name, shape.center.x, shape.center.y, True)


def _match_rectangle(
    shape: GeomRectangle2D, units: OdbUnits
) -> StandardSymbolMatch | None:
    w = _positive_size(shape.width, units)
    h = _positive_size(shape.height, units)
    if w is None or h is None:
        return None
    name = f"s{w}" if w == h else f"rect{w}x{h}"
    return StandardSymbolMatch(name, shape.center.x, shape.center.y, False)


def _match_capsule(shape: GeomCapsule2D, units: OdbUnits) -> StandardSymbolMatch | None:
    length = _positive_size(shape.length, units)
    width = _positive_size(shape.width, units)
    if length is None or width is None:
        return None
    if shape.length <= shape.width or length == width:
        return StandardSymbolMatch(f"r{width}", shape.center.x, shape.center.y, True)
    return StandardSymbolMatch(
        f"oval{length}x{width}", shape.center.x, shape.center.y, False
    )


def _match_rounded_rectangle(
    shape: GeomRoundedRectangle2D, units: OdbUnits
) -> StandardSymbolMatch | None:
    w = _positive_size(shape.width, units)
    h = _positive_size(shape.height, units)
    if w is None or h is None:
        return None
    rad_nm = min(shape.radius, shape.width // 2, shape.height // 2)
    r = _positive_size(rad_nm, units)
    if r is None:
        name = f"s{w}" if w == h else f"rect{w}x{h}"
        return StandardSymbolMatch(name, shape.center.x, shape.center.y, False)
    if 2 * rad_nm >= min(shape.width, shape.height):
        if w == h:
            return StandardSymbolMatch(f"r{w}", shape.center.x, shape.center.y, True)
        return StandardSymbolMatch(
            f"oval{w}x{h}", shape.center.x, shape.center.y, False
        )
    return StandardSymbolMatch(
        f"rect{w}x{h}xr{r}", shape.center.x, shape.center.y, False
    )


def _match_chamfered_rectangle(
    shape: GeomChamferedRectangle2D, units: OdbUnits
) -> StandardSymbolMatch | None:
    w = _positive_size(shape.width, units)
    h = _positive_size(shape.height, units)
    if w is None or h is None:
        return None
    ch_nm = min(shape.chamfer, shape.width // 2, shape.height // 2)
    c = _positive_size(ch_nm, units)
    if c is None:
        name = f"s{w}" if w == h else f"rect{w}x{h}"
        return StandardSymbolMatch(name, shape.center.x, shape.center.y, False)
    codes = sorted(
        _CHAMFER_CORNER_CODE[corner]
        for corner in shape.corners
        if corner in _CHAMFER_CORNER_CODE
    )
    if not codes:
        name = f"s{w}" if w == h else f"rect{w}x{h}"
    elif len(codes) == 4:
        name = f"oct{w}x{h}x{c}"
    else:
        name = f"rect{w}x{h}xc{c}x{''.join(codes)}"
    return StandardSymbolMatch(name, shape.center.x, shape.center.y, False)


def standard_symbol_for_shape(
    shape: GeomArea2D, units: OdbUnits
) -> StandardSymbolMatch | None:
    """Match a closed shape to a standard ODB++ symbol, or ``None`` if custom."""

    if isinstance(shape, GeomDisk2D):
        return _match_disk(shape, units)
    if isinstance(shape, GeomAnnulus2D):
        return _match_annulus(shape, units)
    if isinstance(shape, GeomRectangle2D):
        return _match_rectangle(shape, units)
    if isinstance(shape, GeomCapsule2D):
        return _match_capsule(shape, units)
    if isinstance(shape, GeomRoundedRectangle2D):
        return _match_rounded_rectangle(shape, units)
    if isinstance(shape, GeomChamferedRectangle2D):
        return _match_chamfered_rectangle(shape, units)
    return None


def _contour_key(contour: OdbContour, units: OdbUnits) -> tuple[object, ...]:
    """Canonical quantized key preserving exact X/Y signs and arc direction."""

    seg_keys: list[tuple[object, ...]] = []
    for seg in contour.segments:
        ex = coord_ticks(seg.xe_nm, units)
        ey = coord_ticks(seg.ye_nm, units)
        if isinstance(seg, OdbSegArc):
            cx = coord_ticks(seg.xc_nm, units)
            cy = coord_ticks(seg.yc_nm, units)
            seg_keys.append(("OC", ex, ey, cx, cy, seg.clockwise))
        else:
            seg_keys.append(("OS", ex, ey))
    return (
        contour.kind,
        coord_ticks(contour.xs_nm, units),
        coord_ticks(contour.ys_nm, units),
        tuple(seg_keys),
    )


def _surface_key(surface: OdbSurface, units: OdbUnits) -> tuple[object, ...]:
    return (
        surface.positive,
        tuple(_contour_key(contour, units) for contour in surface.contours),
    )


class SymbolLibrary:
    """Deduplicating registry of custom user-defined ODB++ symbols."""

    __slots__ = ("_allocator", "_by_key", "_defs", "_units")

    def __init__(self, units: OdbUnits) -> None:
        self._units: OdbUnits = units
        self._allocator = NameAllocator()
        self._by_key: dict[tuple[object, ...], str] = {}
        self._defs: list[OdbSymbolDef] = []

    def register_custom_surface(self, surface: OdbSurface) -> str:
        """Deduplicate a local-origin surface into a custom user symbol name."""

        key = _surface_key(surface, self._units)
        existing = self._by_key.get(key)
        if existing is not None:
            return existing
        name = self._allocator.allocate(f"sym_{len(self._defs) + 1}")
        self._by_key[key] = name
        self._defs.append(
            OdbSymbolDef(
                name=name,
                units=self._units,
                features=(surface,),
                attrs=(),
            )
        )
        return name

    def definitions(self) -> tuple[OdbSymbolDef, ...]:
        """Return all registered custom symbols in deterministic creation order."""

        return tuple(self._defs)


__all__ = [
    "StandardSymbolMatch",
    "SymbolLibrary",
    "round_symbol_name",
    "standard_symbol_for_shape",
]
