"""
Dimensions as Altium draws them.

Altium saves a dimension (``Dimensions6``) as its settings, references and
text placements, not as drawn primitives. On load its positioner builds the
tracks, arcs and texts the dimension draws, and its outputs draw those like
any other track, arc and text on the dimension's layer. This module is that
positioner: each dimension becomes the tracks, arcs and texts Altium builds
for it, which the Fab view then draws by its ordinary track, arc and text
rules.

The rules are Altium's own positioners, one per dimension kind (the
Dimensions6 record notes, "How Altium draws a dimension", hold the
evidence).
Coordinates are internal units (10000 per mil) and round where Altium rounds;
angles are radians unless a name says degrees.
"""

from __future__ import annotations

import math
from collections.abc import Callable
from typing import Any
from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal

from altium_monkey.altium_pcb_dimension import (
    AltiumPcbDimension,
    AltiumPcbDimensionReference,
)
from altium_monkey.altium_pcb_layer_ref import PcbLayerRef
from altium_monkey.altium_pcbdoc_builder_primitives import (
    build_authored_arc,
    build_authored_track,
)
from altium_monkey.altium_pcbdoc_builder_text import build_authored_text
from altium_monkey.altium_record_pcb__arc import AltiumPcbArc
from altium_monkey.altium_record_pcb__text import AltiumPcbText
from altium_monkey.altium_record_pcb__track import AltiumPcbTrack
from altium_monkey.fab.view.resolved_inputs import drawn_arc
from altium_monkey.altium_text_codec import (
    decode_altium_ansi,
    encode_altium_ansi_best_fit,
)

Point = tuple[int, int]
# A text's rectangle relative to its location: (x1, y1, x2, y2), unrotated.
TextBox = tuple[int, int, int, int]
TextMeasure = Callable[[AltiumPcbText], TextBox]
# A pad's size as the margin halves it, by its index in Pads6 (source units).
PadSize = Callable[[int], int]

_UNITS_PER_MIL = 10000

# The text positions, as Altium saves them.
_TEXT_AUTO = 0
_TEXT_CENTER = 1
_TEXT_TOP = 2
_TEXT_BOTTOM = 3
_TEXT_RIGHT = 4
_TEXT_LEFT = 5
_TEXT_INSIDE_RIGHT = 6
_TEXT_INSIDE_LEFT = 7
_TEXT_UNIDIRECTIONAL = 8
_TEXT_MANUAL = 9
_TEXT_POSITIONS = {
    "auto": _TEXT_AUTO,
    "center": _TEXT_CENTER,
    "top": _TEXT_TOP,
    "bottom": _TEXT_BOTTOM,
    "right": _TEXT_RIGHT,
    "left": _TEXT_LEFT,
    "insideright": _TEXT_INSIDE_RIGHT,
    "insideleft": _TEXT_INSIDE_LEFT,
    "unidirectional": _TEXT_UNIDIRECTIONAL,
    "manual": _TEXT_MANUAL,
}
# Altium rotates the text onto the line and gives its clip span for these
# positions, 1 to 7.
_ALONG_LINE_POSITIONS = frozenset(range(1, 8))
# The positions an angular dimension places on the chord across its arc's
# middle.
_CHORD_POSITIONS = frozenset(
    {_TEXT_CENTER, _TEXT_TOP, _TEXT_BOTTOM, _TEXT_UNIDIRECTIONAL}
)
# How ordering its line's ends swaps an angular dimension's end text: Right
# and Left, Inside Right and Inside Left.
_SWAPPED_SIDES = {
    _TEXT_RIGHT: _TEXT_LEFT,
    _TEXT_LEFT: _TEXT_RIGHT,
    _TEXT_INSIDE_RIGHT: _TEXT_INSIDE_LEFT,
    _TEXT_INSIDE_LEFT: _TEXT_INSIDE_RIGHT,
}
# The "no room for the text" bound: 40 internal units.
_NO_ROOM_UNITS = 40

# The dimension units, with the unit word the distance text appends.
_UNIT_WORDS = {
    "mils": "mil",
    "inches": "in",
    "millimeters": "mm",
    "centimeters": "cm",
}

# Referenced object kinds (a reference's saved object id or OBJECTSTRING).
_ARC_OBJECT = "arc"
_PAD_OBJECT = "pad"
_VIA_OBJECT = "via"
_TRACK_OBJECT = "track"
_NO_OBJECT = "noobject"
_OBJECT_IDS = {
    "1": _ARC_OBJECT,
    "2": _PAD_OBJECT,
    "3": _VIA_OBJECT,
    "4": _TRACK_OBJECT,
    "-1": _NO_OBJECT,
}


@dataclass
class DimensionGraphics:
    """The tracks, arcs and texts Altium builds for one dimension."""

    tracks: list[AltiumPcbTrack] = field(default_factory=list)
    arcs: list[AltiumPcbArc] = field(default_factory=list)
    texts: list[AltiumPcbText] = field(default_factory=list)


@dataclass(frozen=True)
class _Settings:
    """The dimension's drawing settings, as Altium reads them."""

    layer: PcbLayerRef
    text_height: int
    text_line_width: int
    stroke_font: str
    text_position: int
    text_gap: int
    text_format: str
    text_unit: str
    text_precision: int
    text_prefix: str
    text_suffix: str
    arrow_size: int
    arrow_line_width: int
    arrow_length: int
    arrows_outside: bool
    extension_offset: int
    extension_line_width: int
    extension_pick_gap: int
    use_truetype: bool
    bold: bool
    italic: bool
    font_name: str
    kind: int
    angle_step: float


class DimensionDrawingError(ValueError):
    """A dimension Altium would draw that this positioner cannot read."""


def dimension_graphics(
    dimension: AltiumPcbDimension,
    pcbdoc: object,
    measure: TextMeasure,
    pad_size: PadSize,
) -> DimensionGraphics | None:
    """
    The primitives Altium draws for ``dimension``, or None for a kind not yet
    drawn here.

    ``measure`` gives a text's rectangle as Altium's text object reports it,
    relative to the text's location and before rotation;
    ``pad_size`` a referenced pad's size as Altium's margin halves it.
    """

    kind = dimension.kind_name
    positioner: type[_Positioner]
    if kind == "linear":
        positioner = _LinearPositioner
    elif kind == "datum":
        positioner = _DatumPositioner
    elif kind == "baseline":
        positioner = _BaselinePositioner
    elif kind == "linear_diameter":
        positioner = _LinearDiameterPositioner
    elif kind in {"radial", "radial_diameter"}:
        positioner = _RadialPositioner
    elif kind == "center":
        positioner = _CenterPositioner
    elif kind == "angular":
        positioner = _AngularPositioner
    elif kind == "unknown_2":
        positioner = _OriginalPositioner
    else:
        return None
    return positioner(dimension, pcbdoc, measure, pad_size).graphics()


# --------------------------------------------------------------------------
# Altium's integer geometry (the Dimensions6 record notes, "Shared geometry").


from .normalize import round_nm as _round


def _distance(a: Point, b: Point) -> float:
    return math.hypot(b[0] - a[0], b[1] - a[1])


def _vector_angle(dx: float, dy: float) -> float:
    """The direction of (dx, dy) in [0, 2 pi)."""

    if dx == 0:
        if dy > 0:
            return math.pi / 2
        if dy < 0:
            return 3 * math.pi / 2
        return 0.0
    base = math.atan(abs(dy / dx))
    if dx >= 0:
        return 2 * math.pi - base if dy < 0 else base
    return math.pi - base if dy >= 0 else math.pi + base


def _point_angle(head: Point, tail: Point) -> float:
    """The direction from ``head`` to ``tail``."""

    if head[0] == tail[0]:
        if tail[1] > head[1]:
            return math.pi / 2
        if tail[1] < head[1]:
            return 3 * math.pi / 2
        return 0.0
    return _vector_angle(tail[0] - head[0], tail[1] - head[1])


def _rotate(point: Point, angle: float) -> Point:
    """Rotate about the origin, rounding each coordinate."""

    cos, sin = math.cos(angle), math.sin(angle)
    x, y = point
    return _round(x * cos - y * sin), _round(y * cos + x * sin)


def _add(a: Point, b: Point) -> Point:
    return a[0] + b[0], a[1] + b[1]


def _extend_tail(head: Point, tail: Point, distance: int) -> Point:
    """
    ``tail`` moved ``distance`` further from ``head`` along their line (a
    negative distance moves it back towards ``head``).
    """

    length = _round(_distance(head, tail))
    return _add(head, _rotate((length + distance, 0), _point_angle(head, tail)))


def _ordered(a: Point, b: Point) -> tuple[Point, Point, bool]:
    """The two points left to right (bottom to top), and whether they were
    swapped."""

    if a[0] > b[0] or (a[0] == b[0] and a[1] > b[1]):
        return b, a, True
    return a, b, False


def _project(point: Point, through: Point, angle: float) -> Point:
    """
    The foot of ``point`` on the line through ``through`` at ``angle``, as a
    linear dimension finds it.
    """

    slope = math.tan(angle)
    if abs(slope) < 0.0001:
        return point[0], through[1]
    k = 1.0 / slope
    x = _round(
        (k * point[1] - k * through[1] + through[0] + k * k * point[0]) / (k * k + 1.0)
    )
    y = _round(point[1] + k * point[0] - k * x)
    return x, y


# --------------------------------------------------------------------------
# Settings, references and the dimension's text.


def _units(value: int | None) -> int:
    return int(value or 0)


def _dimension_layer_token(dimension: AltiumPcbDimension) -> str:
    return (
        dimension.layer_v7_token
        or dimension.dimension_layer_v7_token
        or dimension.dimension_layer_token
        or dimension.layer_token
    )


def _settings(dimension: AltiumPcbDimension) -> _Settings:
    layer_token = _dimension_layer_token(dimension)
    try:
        layer = PcbLayerRef.parse(layer_token)
    except ValueError as exc:
        raise DimensionDrawingError(
            f"Dimension layer {layer_token!r} is not a PCB layer."
        ) from exc
    position = _TEXT_POSITIONS.get(dimension.text_position_mode.strip().lower())
    if position is None:
        raise DimensionDrawingError(
            f"Dimension text position {dimension.text_position_mode!r} is not one Altium saves."
        )
    return _Settings(
        layer=layer,
        text_height=_units(dimension.text_height),
        text_line_width=_units(dimension.text_line_width),
        stroke_font=(dimension.font or "DEFAULT").strip().lower(),
        text_position=position,
        text_gap=_units(dimension.text_gap),
        text_format=dimension.text_format,
        text_unit=dimension.text_dimension_unit.strip().lower(),
        text_precision=int(dimension.text_precision or 0),
        text_prefix=_spaced(dimension.decoded_text_prefix),
        text_suffix=_spaced(dimension.decoded_text_suffix),
        arrow_size=_units(dimension.arrow_size),
        arrow_line_width=_units(dimension.arrow_line_width),
        arrow_length=_units(dimension.arrow_length),
        arrows_outside=dimension.arrow_position.strip().lower() == "outside",
        extension_offset=_units(dimension.extension_offset),
        extension_line_width=_units(dimension.extension_line_width),
        extension_pick_gap=_units(dimension.extension_pick_gap),
        use_truetype=bool(dimension.use_ttf_fonts),
        bold=bool(dimension.bold),
        italic=bool(dimension.italic),
        font_name=dimension.font_name or "Arial",
        kind=int(dimension.dimension_kind or 0),
        angle_step=float(dimension.angle_step or 0.0),
    )


def _spaced(text: str) -> str:
    """
    The plain prefix and suffix copies store each space as byte FF; without the UNIV
    field Altium still draws a space there (``TEXTSUFFIX`` byte FF, then ``(mm)``, draws "10.85 (mm)"
    in Altium's Gerber).
    """

    return text.replace("\xff", " ")


def _reference_point(reference: AltiumPcbDimensionReference) -> Point:
    x, y = reference.point_x, reference.point_y
    if x is None or y is None:
        raise DimensionDrawingError("A dimension reference has no saved point.")
    return x, y


def _reference_kind(reference: AltiumPcbDimensionReference) -> str:
    named = reference.object_string.strip().lower()
    return named or _OBJECT_IDS.get(reference.object_id.strip(), named)


def _referenced(
    pcbdoc: object, collection: str, reference: AltiumPcbDimensionReference
) -> Any:
    try:
        index = int(reference.primitive_ref)
    except ValueError:
        return None
    items = getattr(pcbdoc, collection, None) or ()
    return items[index] if 0 <= index < len(items) else None


def _margin(
    settings: _Settings,
    pcbdoc: object,
    reference: AltiumPcbDimensionReference,
    pad_size: PadSize,
) -> int:
    """
    How far an extension line stops short of its reference. Nothing for a
    free point; otherwise the pick gap, plus half the
    referenced arc's or track's width, a via's diameter, or a pad's size
    (``pad_size``, the view's ``_dimension_pad_size``: the largest of its
    larger top size grown by its solder mask expansion on both sides, its
    hole, and, on a board with internal planes, its hole grown by its plane
    clearance on both sides).
    """

    kind = _reference_kind(reference)
    if kind == _NO_OBJECT or _stale_track(pcbdoc, reference):
        return 0
    margin = settings.extension_pick_gap
    if kind == _ARC_OBJECT:
        arc = _referenced(pcbdoc, "arcs", reference)
        margin += int(getattr(arc, "width", 0) or 0) // 2
    elif kind == _PAD_OBJECT:
        pad = _referenced(pcbdoc, "pads", reference)
        if pad is not None:
            margin += pad_size(int(reference.primitive_ref)) // 2
    elif kind == _VIA_OBJECT:
        via = _referenced(pcbdoc, "vias", reference)
        margin += int(getattr(via, "diameter", 0) or 0) // 2
    elif kind == _TRACK_OBJECT:
        track = _referenced(pcbdoc, "tracks", reference)
        margin += int(getattr(track, "width", 0) or 0) // 2
    return margin


def _stale_track(pcbdoc: object, reference: AltiumPcbDimensionReference) -> bool:
    """
    A Track reference whose saved point is not its track's anchor end (1 the
    start, 2 the end) holds no object: Altium measures from the saved point
    with no margin, and Altium's extensions reach those points.
    """

    if _reference_kind(reference) != _TRACK_OBJECT:
        return False
    track = _referenced(pcbdoc, "tracks", reference)
    if track is None:
        return True
    anchor = reference.anchor.strip()
    if anchor == "1":
        end = (track.start_x, track.start_y)
    elif anchor == "2":
        end = (track.end_x, track.end_y)
    else:
        return False
    return end != (reference.point_x, reference.point_y)


def _fixed(value: float, precision: int) -> str:
    """Altium's fixed-point format: decimal rounding, half away from zero."""

    quantum = Decimal(1).scaleb(-precision)
    rounded = Decimal(repr(value)).quantize(quantum, rounding=ROUND_HALF_UP)
    return f"{rounded:.{precision}f}"


def _formatted_distance(settings: _Settings, distance: int) -> str:
    """
    The distance in the dimension's unit and precision, as its format ("10",
    "10mil" or "10 (mil)") spells it, between its prefix and suffix (the
    Dimensions6 record notes, "Text").
    """

    unit = settings.text_unit
    if unit == "millimeters":
        value = distance / _UNITS_PER_MIL * 0.0254
    elif unit == "centimeters":
        value = distance / _UNITS_PER_MIL * 0.00254
    elif unit == "inches":
        value = distance / _UNITS_PER_MIL / 1000.0
    elif unit == "mils":
        value = distance / _UNITS_PER_MIL
    else:
        raise DimensionDrawingError(
            f"Dimension unit {settings.text_unit!r} is not drawn yet."
        )
    number = _fixed(value, max(0, settings.text_precision))
    word = _UNIT_WORDS[unit]
    if settings.text_format == "10":
        body = number
    elif settings.text_format == "10mil":
        body = number + word
    elif settings.text_format == "10 (mil)":
        body = f"{number} ({word})"
    else:
        body = ""
    prefix = settings.text_prefix
    if settings.kind in _DIAMETER_KINDS:
        prefix = _diameter_prefix()
    text = f"{prefix}{body}{settings.text_suffix}"
    if not settings.use_truetype:
        text = _stroke_symbol_bytes(text)
    return text


def _stroke_symbol_bytes(text: str) -> str:
    """
    The distance text's two byte replacements on stroke text: each takes
    the text to ANSI (Windows-1252, best fit), replaces one byte and takes
    it back, first the diameter sign 0xF8 by
    0x9B, then the degree sign 0xB0 by 0xF8. The stroke font draws the
    diameter sign at 0x9B and the degree sign at 0xF8, so the text
    comes back with U+203A for the diameter sign and U+00F8 for the degree
    sign, which the stroke font looks up by those bytes.
    """

    data = encode_altium_ansi_best_fit(text)
    return decode_altium_ansi(data.replace(b"\xf8", b"\x9b").replace(b"\xb0", b"\xf8"))


_LINEAR_DIAMETER = 9
_RADIAL_DIAMETER = 10
_DIAMETER_KINDS = frozenset({_LINEAR_DIAMETER, _RADIAL_DIAMETER})


def _diameter_prefix() -> str:
    """
    A diameter's prefix (the Dimensions6 record notes, "Diameter text"):
    always U+00F8 and a space (the diameter sign and a space), in stroke and
    TrueType text alike, whatever the saved prefix.
    """

    return "\xf8 "


@dataclass
class _Text:
    """One dimension text: its string, placement and rectangle."""

    string: str
    location: Point
    rotation_degrees: float
    mirrored: bool
    box: TextBox


class _Positioner:
    """The rules every dimension kind shares."""

    def __init__(
        self,
        dimension: AltiumPcbDimension,
        pcbdoc: object,
        measure: TextMeasure,
        pad_size: PadSize,
    ) -> None:
        self.dimension = dimension
        self.pcbdoc = pcbdoc
        self.measure = measure
        self.pad_size = pad_size
        # A positioner whose margin is one value for every reference.
        self.margin_override: int | None = None
        self.settings = _settings(dimension)
        self.out = DimensionGraphics()

    # The tracks, arcs and texts a dimension draws, with its settings.
    def track(self, start: Point, end: Point, width: int) -> None:
        self.out.tracks.append(
            build_authored_track(
                start_mils=(start[0] / _UNITS_PER_MIL, start[1] / _UNITS_PER_MIL),
                end_mils=(end[0] / _UNITS_PER_MIL, end[1] / _UNITS_PER_MIL),
                width_mils=width / _UNITS_PER_MIL,
                layer=self.settings.layer,
            )
        )

    def arc(
        self,
        center: Point,
        radius: int,
        start_degrees: float,
        end_degrees: float,
        width: int,
    ) -> None:
        self.out.arcs.append(
            build_authored_arc(
                center_mils=(center[0] / _UNITS_PER_MIL, center[1] / _UNITS_PER_MIL),
                radius_mils=radius / _UNITS_PER_MIL,
                start_angle=start_degrees,
                end_angle=end_degrees,
                width_mils=width / _UNITS_PER_MIL,
                layer=self.settings.layer,
            )
        )

    def text_record(
        self, string: str, location: Point, rotation_degrees: float, mirrored: bool
    ) -> AltiumPcbText:
        settings = self.settings
        record = build_authored_text(
            text=string,
            position_mils=(location[0] / _UNITS_PER_MIL, location[1] / _UNITS_PER_MIL),
            height_mils=settings.text_height / _UNITS_PER_MIL,
            layer=settings.layer,
            rotation_degrees=rotation_degrees,
            stroke_width_mils=settings.text_line_width / _UNITS_PER_MIL,
            font_kind="truetype" if settings.use_truetype else "stroke",
            stroke_font_type=_STROKE_FONTS.get(settings.stroke_font, "default"),
            font_name=settings.font_name,
            bold=settings.bold,
            italic=settings.italic,
            is_mirrored=mirrored,
        )
        # The positioner's whole units, as Altium sets the text's: the
        # builder's mil conversion truncates, so a unit can read back one
        # less.
        record.x, record.y = location
        record.height = settings.text_height
        record.stroke_width = record.width = settings.text_line_width
        return record

    def new_text(self, string: str) -> _Text:
        """A text with the dimension's settings, and its rectangle before
        placement."""

        box = self.measure(self.text_record(string, (0, 0), 0.0, False))
        return _Text(string, (0, 0), 0.0, False, box)

    def saved_text(self, text: _Text, number: int) -> None:
        """A Manual text stays where it was saved (TEXT{n}X, TEXT{n}Y,
        TEXT{n}ANGLE, TEXT{n}MIRROR)."""

        for point in self.dimension.text_points:
            if point.index == number:
                if point.x is None or point.y is None:
                    break
                text.location = (point.x, point.y)
                text.rotation_degrees = float(point.angle_deg or 0.0)
                text.mirrored = bool(point.mirrored)
                return
        raise DimensionDrawingError(
            f"Manual dimension text {number} has no saved location."
        )

    def emit_text(self, text: _Text) -> None:
        self.out.texts.append(
            self.text_record(
                text.string, text.location, text.rotation_degrees, text.mirrored
            )
        )

    def _reference_margin(self, reference: AltiumPcbDimensionReference) -> int:
        if self.margin_override is not None:
            return self.margin_override
        return _margin(self.settings, self.pcbdoc, reference, self.pad_size)

    def arrow(self, head: Point, tail: Point) -> None:
        """An arrow: two strokes from ``head`` opening towards ``tail``."""

        size = self.settings.arrow_size
        third = int(size / 3)
        angle = _vector_angle(tail[0] - head[0], tail[1] - head[1])
        for side in (third, -third):
            self.track(
                head,
                _add(head, _rotate((size, side), angle)),
                self.settings.arrow_line_width,
            )

    def extension(
        self, offset_end: Point, reference: AltiumPcbDimensionReference
    ) -> None:
        """
        An extension line: from the reference, stopped short by its margin,
        past the dimension line by the extension offset; a short tick across
        the line where the reference is on it.
        """

        settings = self.settings
        point = _reference_point(reference)
        if point == offset_end:
            x, y = offset_end
            self.track(
                (x, y + settings.extension_offset),
                (x, y - settings.extension_offset),
                settings.extension_line_width,
            )
            return
        start = _extend_tail(
            offset_end,
            point,
            -self._reference_margin(reference),
        )
        end = _extend_tail(start, offset_end, settings.extension_offset)
        self.track(start, end, settings.extension_line_width)

    def auto_position(
        self,
        text: _Text,
        start: Point,
        end: Point,
        position: int,
    ) -> tuple[Point, Point]:
        """
        Put the text along the line from ``start`` to ``end`` and return the
        span of that line it covers (the Dimensions6 record notes, "Text rectangle and
        placement").
        """

        settings = self.settings
        gap = settings.text_gap
        length = _round(_distance(start, end))
        angle = _point_angle(start, end)
        x1, y1, x2, y2 = text.box
        width, height = x2 - x1, y2 - y1
        padded = 2 * gap + width
        half_height = int(height / 2)
        x = y = 0
        if position == _TEXT_CENTER:
            x, y = int((length - padded) / 2), -half_height
        elif position == _TEXT_TOP:
            x, y = int((length - padded) / 2), height
        elif position == _TEXT_BOTTOM:
            x, y = int((length - padded) / 2), -2 * height
        elif position == _TEXT_RIGHT:
            x, y = length + gap, -half_height
        elif position == _TEXT_LEFT:
            x, y = -(gap + width), -half_height
        elif position == _TEXT_INSIDE_RIGHT:
            x, y = length - (width + gap + settings.arrow_length), -half_height
        elif position == _TEXT_INSIDE_LEFT:
            x, y = gap + settings.arrow_length, -half_height
        if position in _ALONG_LINE_POSITIONS:
            near_x = max(0, x - gap)
            far_x = min(length, near_x + padded)
            near = _add(start, _rotate((near_x, half_height + y), angle))
            far = _add(start, _rotate((far_x, half_height + y), angle))
            text.location = _add(start, _rotate((x, y), angle))
            text.rotation_degrees = math.degrees(angle)
            return near, far
        if position == _TEXT_UNIDIRECTIONAL:
            text.location = (
                int((start[0] + end[0] - width) / 2),
                int((start[1] + end[1] - height) / 2),
            )
            sine = math.sin(angle)
            across = _round(height / sine) if abs(sine) > 0.001 else width
            near_x = int((length - (2 * gap + across)) / 2)
            near = _add(start, _rotate((near_x, 0), angle))
            far = _add(start, _rotate((length - near_x, 0), angle))
            text.rotation_degrees = 0.0
            return near, far
        raise DimensionDrawingError(
            f"Text position {position} is not placed along a line."
        )

    def clip(
        self, text: _Text, start: Point, end: Point, near: Point, far: Point
    ) -> tuple[Point, Point]:
        """
        Where the line from ``start`` to ``end`` enters and leaves the
        text's rectangle grown by the text gap. Both ends in the text keep
        a one-unit stub; a line that misses the text runs whole (both clip
        points at its middle); a single crossing keeps ``near`` and ``far``.
        """

        if self._in_text(text, start, 0) and self._in_text(text, end, 0):
            return (start[0] + 1, start[1]), (end[0] + 1, end[1])
        corners = self._text_corners(text, self.settings.text_gap)
        crossings: list[tuple[float, float]] = []
        for index in range(4):
            hit = _segment_intersection(
                start, end, corners[index], corners[(index + 1) % 4]
            )
            if hit is not None:
                crossings.append(hit)
        if not crossings:
            middle = (int((start[0] + end[0]) / 2), int((start[1] + end[1]) / 2))
            return middle, middle
        if len(crossings) == 2:
            first, second = sorted(
                crossings,
                key=lambda hit: math.hypot(hit[0] - start[0], hit[1] - start[1]),
            )
            return (_round(first[0]), _round(first[1])), (
                _round(second[0]),
                _round(second[1]),
            )
        return near, far

    def _text_corners(self, text: _Text, grow: int) -> list[tuple[float, float]]:
        x1, y1, x2, y2 = text.box
        angle = math.radians(text.rotation_degrees)
        cos, sin = math.cos(angle), math.sin(angle)
        corners = []
        for x, y in (
            (x1 - grow, y1 - grow),
            (x2 + grow, y1 - grow),
            (x2 + grow, y2 + grow),
            (x1 - grow, y2 + grow),
        ):
            if text.mirrored:
                x = -x
            corners.append(
                (
                    text.location[0] + x * cos - y * sin,
                    text.location[1] + x * sin + y * cos,
                )
            )
        return corners

    def _in_text(self, text: _Text, point: Point, grow: int) -> bool:
        corners = self._text_corners(text, grow)
        inside = False
        px, py = point
        for index in range(4):
            ax, ay = corners[index]
            bx, by = corners[(index + 1) % 4]
            if (ay > py) != (by > py):
                cross = ax + (py - ay) * (bx - ax) / (by - ay)
                if px < cross:
                    inside = not inside
        return inside


def _segment_intersection(
    a: Point, b: Point, c: tuple[float, float], d: tuple[float, float]
) -> tuple[float, float] | None:
    rx, ry = b[0] - a[0], b[1] - a[1]
    sx, sy = d[0] - c[0], d[1] - c[1]
    denominator = rx * sy - ry * sx
    if denominator == 0:
        return None
    t = ((c[0] - a[0]) * sy - (c[1] - a[1]) * sx) / denominator
    u = ((c[0] - a[0]) * ry - (c[1] - a[1]) * rx) / denominator
    if 0.0 <= t <= 1.0 and 0.0 <= u <= 1.0:
        return a[0] + t * rx, a[1] + t * ry
    return None


_STROKE_FONTS = {"default": "default", "sansserif": "sans-serif", "serif": "serif"}


class _LinearPositioner(_Positioner):
    """A linear dimension (the Dimensions6 record notes, "Linear")."""

    def graphics(self) -> DimensionGraphics:
        dimension = self.dimension
        if len(dimension.references) < 2:
            raise DimensionDrawingError("A linear dimension needs two references.")
        through = (dimension.text_x, dimension.text_y)
        if through[0] is None or through[1] is None:
            raise DimensionDrawingError(
                "A linear dimension has no saved line point (TEXTX, TEXTY)."
            )
        self.draw_linear(
            dimension.references[0],
            dimension.references[1],
            (through[0], through[1]),
            math.radians(dimension.angle_deg or 0.0),
            1,
        )
        return self.out

    def draw_linear(
        self,
        positive: AltiumPcbDimensionReference,
        negative: AltiumPcbDimensionReference,
        through: Point,
        angle: float,
        text_number: int,
    ) -> None:
        """
        One linear dimension between two references, its line through
        ``through`` at ``angle``; ``text_number`` names its saved text.
        """

        settings = self.settings
        # The line's ends: each reference's foot on the line.
        line_positive = _project(_reference_point(positive), through, angle)
        line_negative = _project(_reference_point(negative), through, angle)
        length = _round(_distance(line_positive, line_negative))
        arrows_outside = settings.arrows_outside
        # The text.
        text = self.new_text(_formatted_distance(settings, length))
        if settings.text_position == _TEXT_MANUAL:
            self.saved_text(text, text_number)
            near, far = line_negative, line_positive
        else:
            width = text.box[2] - text.box[0]
            room = int((length - (2 * settings.text_gap + width)) / 2)
            position = settings.text_position
            if position == _TEXT_AUTO:
                if room < _NO_ROOM_UNITS:
                    side_positive = self._side(
                        line_positive, _reference_point(positive), angle
                    )
                    side_negative = self._side(
                        line_negative, _reference_point(negative), angle
                    )
                    if side_positive > 0 and side_negative > 0:
                        position = _TEXT_TOP
                    elif side_positive <= 0 and side_negative <= 0:
                        position = _TEXT_BOTTOM
                    else:
                        position = _TEXT_RIGHT
                    arrows_outside = True
                else:
                    position = _TEXT_CENTER
            start, end = line_positive, line_negative
            if arrows_outside:
                end = _extend_tail(start, end, settings.arrow_length)
                start = _extend_tail(end, start, settings.arrow_length)
            start, end, _ = _ordered(start, end)
            near, far = self.auto_position(text, start, end, position)
        self.emit_text(text)
        # The extension lines.
        self.extension(line_positive, positive)
        self.extension(line_negative, negative)
        # The arrows and the dimension line.
        width = settings.arrow_line_width
        if line_positive == line_negative:
            x, y = line_positive
            tail = (x - settings.arrow_length, y)
            self.arrow(line_positive, tail)
            self.track(line_positive, tail, width)
            x, y = line_negative
            tail = (x + settings.arrow_length, y)
            self.arrow(line_negative, tail)
            self.track(line_negative, tail, width)
        elif not arrows_outside:
            self.arrow(line_positive, line_negative)
            self.arrow(line_negative, line_positive)
            near, far = self.clip(text, line_positive, line_negative, near, far)
            self.track(line_positive, near, width)
            self.track(line_negative, far, width)
        else:
            beyond = _extend_tail(line_positive, line_negative, settings.arrow_length)
            self.arrow(line_negative, beyond)
            self.track(line_negative, beyond, width)
            beyond = _extend_tail(line_negative, line_positive, settings.arrow_length)
            self.arrow(line_positive, beyond)
            self.track(line_positive, beyond, width)

    @staticmethod
    def _side(line_point: Point, reference: Point, angle: float) -> int:
        """Which side of the dimension line a reference is on."""

        slope = math.tan(angle)
        if abs(1.0 / slope if slope else math.inf) < 0.0001:
            return reference[0] - line_point[0]
        return _round(
            slope * (reference[0] - line_point[0]) - (reference[1] - line_point[1])
        )


class _DatumPositioner(_Positioner):
    """Ordinate dimensions (the Dimensions6 record notes, "Datum")."""

    def graphics(self) -> DimensionGraphics:
        settings = self.settings
        dimension = self.dimension
        text_x, text_y = dimension.text_x, dimension.text_y
        if text_x is None or text_y is None:
            raise DimensionDrawingError(
                "A datum dimension has no saved line point (TEXTX, TEXTY)."
            )
        through = (text_x, text_y)
        angle = math.radians(dimension.angle_deg or 0.0)
        if not dimension.references:
            raise DimensionDrawingError("A datum dimension has no references.")
        on_line: list[Point] = []
        starts: list[Point] = []
        for reference in dimension.references:
            point = _reference_point(reference)
            foot = _project(point, through, angle)
            on_line.append(foot)
            starts.append(
                _extend_tail(
                    foot,
                    point,
                    -self._reference_margin(reference),
                )
            )
        for index, (foot, start) in enumerate(zip(on_line, starts)):
            distance = _round(_distance(on_line[0], foot))
            text = self.new_text(_formatted_distance(settings, distance))
            if settings.text_position == _TEXT_MANUAL:
                self.saved_text(text, index + 1)
            elif settings.text_position == _TEXT_UNIDIRECTIONAL:
                # Position 8: the text's line runs from the
                # extension's start on past the foot by the extension's
                # length, twice the gap and the text's extent along it; the
                # text sits upright on its middle.
                x1, y1, x2, y2 = text.box
                along = _point_angle(start, foot)
                extent = _round(
                    abs((x2 - x1) * math.cos(along)) + abs((y2 - y1) * math.sin(along))
                )
                beyond = _round(_distance(start, foot)) + 2 * settings.text_gap + extent
                self.auto_position(
                    text,
                    start,
                    _extend_tail(start, foot, beyond),
                    _TEXT_UNIDIRECTIONAL,
                )
            else:
                low, high, swapped = _ordered(foot, start)
                self.auto_position(
                    text, low, high, _TEXT_RIGHT if swapped else _TEXT_LEFT
                )
            self.emit_text(text)
        for foot, start in zip(on_line, starts):
            self.track(start, foot, settings.extension_line_width)
        return self.out


class _BaselinePositioner(_LinearPositioner):
    """
    A baseline dimension (the Dimensions6 record notes, "Baseline"): a linear dimension
    from the first
    reference to each later one, the k-th on its own line through
    TEXTLOCATIONS{k-1} with its own text (TEXT{k}).
    """

    def graphics(self) -> DimensionGraphics:
        dimension = self.dimension
        references = dimension.references
        if len(references) < 2:
            raise DimensionDrawingError("A baseline dimension needs two references.")
        angle = math.radians(dimension.angle_deg or 0.0)
        for step in range(1, len(references)):
            through = _saved_point(
                dimension, f"TEXTLOCATIONSX{step - 1}", f"TEXTLOCATIONSY{step - 1}"
            )
            self.draw_linear(references[0], references[step], through, angle, step)
        return self.out


def _saved_point(dimension: AltiumPcbDimension, x_key: str, y_key: str) -> Point:
    x = _mils_token(dimension.properties.get(x_key, ""))
    y = _mils_token(dimension.properties.get(y_key, ""))
    if x is None or y is None:
        raise DimensionDrawingError(f"The dimension has no saved {x_key}/{y_key}.")
    return x, y


def _mils_token(token: str) -> int | None:
    """A saved length ("1900.6338mil", or bare mils) in internal units."""

    text = token.strip().lower().removesuffix("mil").strip()
    if not text:
        return None
    try:
        return _round(float(text) * _UNITS_PER_MIL)
    except ValueError:
        return None


class _LinearDiameterPositioner(_LinearPositioner):
    """
    A linear diameter dimension (the Dimensions6 record notes, "Linear diameter"): a
    linear dimension across a circle, between its points at ANGLE + 180 and
    ANGLE degrees. Both are free points whose extensions stop the pick gap
    short.
    """

    def graphics(self) -> DimensionGraphics:
        dimension = self.dimension
        if len(dimension.references) < 2:
            raise DimensionDrawingError(
                "A linear diameter dimension needs two references."
            )
        through = (dimension.text_x, dimension.text_y)
        if through[0] is None or through[1] is None:
            raise DimensionDrawingError(
                "A linear diameter dimension has no saved line point (TEXTX, TEXTY)."
            )
        center, radius = _circle(self.pcbdoc, dimension.references[0])
        degrees = dimension.angle_deg or 0.0
        self.margin_override = self.settings.extension_pick_gap
        self.draw_linear(
            _free_reference(_on_circle(center, degrees + 180.0, radius)),
            _free_reference(_on_circle(center, degrees, radius)),
            (through[0], through[1]),
            math.radians(degrees),
            1,
        )
        return self.out


def _circle(
    pcbdoc: object, reference: AltiumPcbDimensionReference
) -> tuple[Point, int]:
    """The referenced arc's centre and radius; a free point is a circle of no
    radius there."""

    if _reference_kind(reference) == _ARC_OBJECT:
        arc = _referenced(pcbdoc, "arcs", reference)
        if arc is not None:
            return (arc.center_x, arc.center_y), drawn_arc(arc)[0]
    return _reference_point(reference), 0


def _free_reference(point: Point) -> AltiumPcbDimensionReference:
    return AltiumPcbDimensionReference(
        anchor="-1",
        object_id="-1",
        object_string="NoObject",
        primitive_ref="-1",
        point_x_token=f"{point[0] / _UNITS_PER_MIL}mil",
        point_y_token=f"{point[1] / _UNITS_PER_MIL}mil",
    )


def _normalized_degrees(angle: float) -> float:
    """The angle brought into [0, 360]."""

    if abs(angle) > 720.0:
        angle = math.fmod(angle, 360.0)
    while angle > 360.0:
        angle -= 360.0
    while angle < 0.0:
        angle += 360.0
    return angle


def _degrees_about(point: tuple[float, float], center: Point) -> float:
    """The direction of ``point`` from ``center`` in degrees."""

    dx, dy = point[0] - center[0], point[1] - center[1]
    if dx == 0:
        return 90.0 if dy > 0 else 270.0
    base = math.degrees(math.atan(abs(dy / dx)))
    if dx >= 0:
        return 360.0 - base if dy < 0 else base
    return 180.0 - base if dy >= 0 else 180.0 + base


_EXACT_DIRECTIONS = {
    0.0: (1, 0),
    90.0: (0, 1),
    180.0: (-1, 0),
    270.0: (0, -1),
    360.0: (1, 0),
}


def _on_circle(center: Point, degrees: float, radius: float) -> Point:
    """The point at ``degrees`` on a circle, rounded."""

    degrees = _normalized_degrees(degrees)
    exact = _EXACT_DIRECTIONS.get(degrees)
    if exact is not None:
        cos, sin = exact
    else:
        radians = math.radians(degrees)
        cos, sin = math.cos(radians), math.sin(radians)
    return _round(center[0] + radius * cos), _round(center[1] + radius * sin)


def _in_range(start: float, end: float, angle: float) -> bool:
    """Whether ``angle`` lies within the sweep from ``start`` to ``end``."""

    if angle in (start, end):
        return True
    if start <= end:
        return not (angle < start - 0.001 or end + 0.001 < angle)
    return not (end + 0.001 < angle < start - 0.001)


def _closest_stepped_angle(angle: float, low: float, high: float, step: float) -> float:
    """
    The angle kept within the stepped range from ``low`` to ``high``, then
    rounded to a whole step.
    """

    if step == 0.0:
        return 0.0
    angle = _normalized_degrees(angle)
    low = _normalized_degrees(math.trunc(_normalized_degrees(low) / step) * step)
    high = _normalized_degrees(math.trunc(_normalized_degrees(high) / step) * step)
    if not _in_range(low, high, angle):
        to_low = abs(angle - low)
        to_high = abs(angle - high)
        if to_low > 180.0:
            to_low = abs(360.0 - to_low)
        if to_high > 180.0:
            to_high = abs(360.0 - to_high)
        angle = low if to_low <= to_high else high
    return _round(angle / step) * step


class _RadialPositioner(_Positioner):
    """
    Radial and radial diameter dimensions (the Dimensions6 record notes,
    "Radial and radial diameter"): an arrow at the circle and a leader
    through the
    kink point to the text end; a diameter adds the opposite arrow.
    """

    def graphics(self) -> DimensionGraphics:
        dimension = self.dimension
        settings = self.settings
        if len(dimension.references) < 2:
            raise DimensionDrawingError("A radial dimension needs two references.")
        through = (dimension.text_x, dimension.text_y)
        if through[0] is None or through[1] is None:
            raise DimensionDrawingError(
                "A radial dimension has no saved text end (TEXTX, TEXTY)."
            )
        diameter = settings.kind == _RADIAL_DIAMETER
        center = _reference_point(dimension.references[0])
        kink = _reference_point(dimension.references[1])
        text_end: Point = (through[0], through[1])
        radius, low, high = 0, 0.0, 360.0
        circle = dimension.references[0]
        if _reference_kind(circle) == _ARC_OBJECT:
            arc = _referenced(self.pcbdoc, "arcs", circle)
            if arc is not None:
                # Every anchor of a radial reference names the arc's centre:
                # Altium-saved radial records save it for anchors 1, 2, 3 and
                # 5, and a reference saved at the arc's start draws from the
                # centre in Altium's Gerber too.
                center = (arc.center_x, arc.center_y)
                radius, low, high = drawn_arc(arc)
        elif _reference_kind(circle) == _PAD_OBJECT:
            pad = _referenced(self.pcbdoc, "pads", circle)
            if pad is not None:
                radius = _round(int(pad.top_width or 0) / 2.0)
        inside = not diameter and _in_circle(center, radius, text_end)
        arrows_outside = settings.arrows_outside
        if inside:
            kink = text_end
            arrows_outside = False
        if radius == 0:
            arrows_outside = True
        if kink == center:
            kink = (kink[0] + 1, kink[1])
        kink, theta = self._align(kink, center, low, high)
        text_end, _ = self._align(text_end, kink, 0.0, 360.0)
        head = _on_circle(center, theta, radius)
        tail = kink if head != kink else (kink[0] + 1, kink[1])
        far_head = _on_circle(center, theta + 180.0, radius)
        far_tail = _on_circle(center, theta + 180.0, radius + settings.arrow_length)
        if inside:
            text_end = kink
            kink = (int((head[0] + kink[0]) / 2), int((head[1] + kink[1]) / 2))
        leader_start, leader_end = kink, text_end
        line_start, line_end = head, kink
        if not inside and not arrows_outside:
            line_start = center
            tail = center
            far_tail = center
            if _in_circle(center, radius, kink):
                line_end = head
        # The text.
        value = 2 * radius if diameter else radius
        text = self.new_text(_formatted_distance(settings, value))
        if settings.text_position == _TEXT_MANUAL:
            self.saved_text(text, 1)
        else:
            width = text.box[2] - text.box[0]
            height = text.box[3] - text.box[1]
            if settings.text_position == _TEXT_UNIDIRECTIONAL:
                if text_end[0] - leader_start[0] <= 0:
                    x = text_end[0] - (width + settings.text_gap)
                else:
                    x = settings.text_gap + text_end[0]
                text.location = (x, text_end[1] - int(height / 2))
                text.rotation_degrees = 0.0
            else:
                low_end, high_end, swapped = _ordered(leader_start, text_end)
                self.auto_position(
                    text, low_end, high_end, _TEXT_LEFT if swapped else _TEXT_RIGHT
                )
        self.emit_text(text)
        # The arrows and the lines.
        self.arrow(head, tail)
        self.track(line_start, line_end, settings.arrow_line_width)
        self.track(leader_start, leader_end, settings.arrow_line_width)
        if diameter:
            self.arrow(far_head, far_tail)
            self.track(far_head, far_tail, settings.arrow_line_width)
        return self.out

    def _align(
        self, point: Point, center: Point, low: float, high: float
    ) -> tuple[Point, float]:
        """The point turned about the centre to its closest stepped angle
        within the range."""

        angle = _closest_stepped_angle(
            _degrees_about(point, center), low, high, self.settings.angle_step
        )
        return _on_circle(center, angle, _round(_distance(point, center))), angle


def _in_circle(center: Point, radius: int, point: Point) -> bool:
    """Whether the point is in the circle: a circle of up to 100 units holds
    every point; otherwise within 100 units of the circle or inside it."""

    return radius <= 100 or _distance(center, point) <= radius + 100


class _CenterPositioner(_Positioner):
    """
    A center dimension (the Dimensions6 record notes, "Center"): a cross of two tracks
    through the reference,
    each as long as the dimension's size (HEIGHT), turned by ANGLE, of its
    line width (LINEWIDTH).
    """

    def graphics(self) -> DimensionGraphics:
        dimension = self.dimension
        if not dimension.references:
            raise DimensionDrawingError("A center dimension needs a reference.")
        center = _reference_point(dimension.references[0])
        half = int(int(dimension.height or 0) / 2)
        degrees = dimension.angle_deg or 0.0
        width = int(dimension.line_width or 0)
        self.track(
            _on_circle(center, degrees + 90.0, half),
            _on_circle(center, degrees + 270.0, half),
            width,
        )
        self.track(
            _on_circle(center, degrees + 180.0, half),
            _on_circle(center, degrees, half),
            width,
        )
        return self.out


def _line_intersection(
    a: Point, b: Point, c: Point, d: Point
) -> tuple[float, float] | None:
    """Where the line through ``a`` and ``b`` meets the line through ``c``
    and ``d``; None for parallel lines."""

    rx, ry = b[0] - a[0], b[1] - a[1]
    sx, sy = d[0] - c[0], d[1] - c[1]
    denominator = rx * sy - ry * sx
    if denominator == 0:
        return None
    t = ((c[0] - a[0]) * sy - (c[1] - a[1]) * sx) / denominator
    return a[0] + t * rx, a[1] + t * ry


def _ccw_span(start: float, end: float) -> float:
    """The counter-clockwise sweep from ``start`` to ``end`` degrees, in
    [0, 360)."""

    return (end - start) % 360.0


class _AngularPositioner(_Positioner):
    """
    An angular dimension (the Dimensions6 record notes, "Angular"): an arc
    of RADIUS about the
    point where the line through references 0 and 1 meets the line through
    references 2 and 3, in the quadrant SECTOR names, with an arrow at each
    end, an extension along each line and the angle as its text.
    """

    def graphics(self) -> DimensionGraphics:
        settings = self.settings
        dimension = self.dimension
        references = dimension.references
        if len(references) < 4:
            raise DimensionDrawingError("An angular dimension needs four references.")
        points = [_reference_point(reference) for reference in references[:4]]
        crossing = _line_intersection(points[0], points[1], points[2], points[3])
        if crossing is None:
            points[2], points[3] = points[0], points[1]
            center = points[0]
        else:
            center = (_round(crossing[0]), _round(crossing[1]))
        first = _degrees_about(points[1], points[0])
        second = _degrees_about(points[3], points[2])
        # The arm whose reference an extension starts from: reference 1 for
        # the first line, 3 for the second, swapped with the lines when the
        # second is more than a half turn on from the first.
        arm = {1: 1, 3: 3}
        if _ccw_span(first, second) > 180.0:
            first, second = second, first
            arm = {1: 3, 3: 1}
        first_back = _normalized_degrees(first + 180.0) % 360.0
        second_back = _normalized_degrees(second + 180.0) % 360.0
        sector = int(dimension.properties.get("SECTOR", "1") or 1)
        start, end, ends = {
            1: (first, second, (1, 3)),
            2: (second, first_back, (3, 1)),
            3: (first_back, second_back, (1, 3)),
            4: (second_back, first, (3, 1)),
        }.get(sector, (first, second, (1, 3)))
        radius = _mils_token(dimension.properties.get("RADIUS", "")) or 0
        start_point = _on_circle(center, start, radius)
        end_point = _on_circle(center, end, radius)
        span = _ccw_span(start, end)
        text = self.new_text(self._angle_text(span))
        position = settings.text_position
        if position == _TEXT_AUTO:
            # Auto is Center with the arrows
            # inside from a 15 degree span, else Right with them outside.
            position = _TEXT_CENTER if span >= 15.0 else _TEXT_RIGHT
            arrows_outside = position == _TEXT_RIGHT
        else:
            arrows_outside = settings.arrows_outside
        # Each arrow's tail point, the arrow length from its
        # end along the tangent, into the arc, or away from it when the
        # arrows are outside.
        turn = -90.0 if arrows_outside else 90.0
        start_tail = _on_circle(start_point, start + turn, settings.arrow_length)
        end_tail = _on_circle(end_point, end - turn, settings.arrow_length)
        if position == _TEXT_MANUAL:
            self.saved_text(text, 1)
        elif position in _CHORD_POSITIONS:
            self._chord_text(text, center, radius, start + span / 2.0, position)
        else:
            self._end_text(
                text,
                position,
                arrows_outside,
                (start_tail, start_point),
                (end_point, end_tail),
            )
        width = settings.arrow_line_width
        if span <= 0.001:
            self.arc(center, radius, start, start + 1.0, width)
            self.arc(center, radius, start, start + 1.0, width)
        elif arrows_outside:
            # Only the arc beyond each arrow, out to
            # its tail's direction.
            self.arc(center, radius, _degrees_about(start_tail, center), start, width)
            self.arc(center, radius, end, _degrees_about(end_tail, center), width)
        else:
            near, far = self._arc_gap(text, center, radius, start, end, span)
            self.arc(center, radius, start, near, width)
            self.arc(center, radius, far, end, width)
        # Each arrow opens towards its tail.
        self.arrow(start_point, start_tail)
        self.arrow(end_point, end_tail)
        self.extension(start_point, references[arm[ends[0]]])
        self.extension(end_point, references[arm[ends[1]]])
        self.emit_text(text)
        return self.out

    def _chord_text(
        self, text: _Text, center: Point, radius: int, middle: float, position: int
    ) -> None:
        """
        The text for Center, Top, Bottom and UniDirectional: the text's line
        is the chord across the arc's middle at the radius, half the text's
        width and twice the gap to either side, its ends ordered left to
        right (which turns Top into Bottom and back when it swaps them); the
        text is then placed on it.
        """

        x1, _, x2, _ = text.box
        half = int((x2 - x1) / 2) + 2 * self.settings.text_gap
        angle = math.radians(middle)
        first = _add(center, _rotate((radius, half), angle))
        second = _add(center, _rotate((radius, -half), angle))
        low, high, swapped = _ordered(first, second)
        if swapped:
            position = {_TEXT_TOP: _TEXT_BOTTOM, _TEXT_BOTTOM: _TEXT_TOP}.get(
                position, position
            )
        self.auto_position(text, low, high, position)

    def _end_text(
        self,
        text: _Text,
        position: int,
        arrows_outside: bool,
        start_side: tuple[Point, Point],
        end_side: tuple[Point, Point],
    ) -> None:
        """
        The text for Right, Left, Inside Right and Inside Left: the text's
        line runs from the start arrow's tail to the start
        (Right and Inside Right) or from the end to the end arrow's tail (Left
        and Inside Left). With the arrows outside, Right and Left run the
        other way and Inside Right and Inside Left become Right and Left. The
        line's ends are ordered left to right (which turns Right into Left and
        Inside Right into Inside Left, and back, when it swaps them); the text
        is then placed on it.
        """

        first, second = (
            start_side if position in (_TEXT_RIGHT, _TEXT_INSIDE_RIGHT) else end_side
        )
        if arrows_outside:
            if position in (_TEXT_RIGHT, _TEXT_LEFT):
                first, second = second, first
            else:
                position = _TEXT_RIGHT if position == _TEXT_INSIDE_RIGHT else _TEXT_LEFT
        low, high, swapped = _ordered(first, second)
        if swapped:
            position = _SWAPPED_SIDES[position]
        self.auto_position(text, low, high, position)

    def _angle_text(self, degrees: float) -> str:
        """The text of an angle in degrees: TEXTFORMAT "10" draws whole
        degrees, "10*10*" degrees and minutes, "10*10*10**" degrees, minutes
        and seconds to TEXTPRECISION, any other format (Altium saves "%d" and the degree sign, U+00B0)
        whole degrees and the degree sign; then the prefix and suffix, and for
        stroke text the two byte replacements (``_stroke_symbol_bytes``)."""

        settings = self.settings
        if settings.text_unit != "degrees":
            raise DimensionDrawingError(
                f"Angular unit {settings.text_unit!r} is not drawn yet."
            )
        whole = math.trunc(degrees)
        minutes_value = (degrees - whole) * 60.0
        minutes = math.trunc(minutes_value)
        seconds = (minutes_value - minutes) * 60.0
        text_format = settings.text_format
        if not text_format:
            body = ""
        elif text_format == "10":
            body = f"{whole}"
        elif text_format == "10*10*":
            body = f"{whole}\xb0{minutes:02d}'"
        elif text_format == "10*10*10**":
            precision = max(0, settings.text_precision)
            body = f"{whole}\xb0{minutes:02d}'{_fixed(seconds, precision)}\""
        else:
            body = f"{whole}\xb0"
        text = f"{settings.text_prefix}{body}{settings.text_suffix}"
        if not settings.use_truetype:
            text = _stroke_symbol_bytes(text)
        return text

    def _arc_gap(
        self,
        text: _Text,
        center: Point,
        radius: int,
        start: float,
        end: float,
        span: float,
    ) -> tuple[float, float]:
        """
        Where the arc enters and leaves the text's rectangle
        grown by the text gap. An arc that misses the text is split at its
        middle; an end inside the text keeps a one-degree stub.
        """

        gap = self.settings.text_gap
        start_in = self._in_text(text, _on_circle(center, start, radius), gap)
        end_in = self._in_text(text, _on_circle(center, end, radius), gap)
        if start_in and end_in:
            return start + 1.0, end - 1.0
        corners = self._text_corners(text, gap)
        offsets: list[float] = []
        for index in range(4):
            for hit in _circle_crossings(
                center, radius, corners[index], corners[(index + 1) % 4]
            ):
                offset = _ccw_span(start, _degrees_about(hit, center))
                if offset <= span:
                    offsets.append(offset)
        near, far = span, 0.0
        if offsets:
            near, far = min(offsets), max(offsets)
        if start_in:
            near = 1.0
        elif end_in:
            far = span - 1.0
        if not offsets and not start_in and not end_in:
            near = far = span / 2.0
        return start + near, start + far


def _circle_crossings(
    center: Point, radius: int, a: tuple[float, float], b: tuple[float, float]
) -> list[tuple[float, float]]:
    """The points where the segment from ``a`` to ``b`` crosses a circle."""

    dx, dy = b[0] - a[0], b[1] - a[1]
    fx, fy = a[0] - center[0], a[1] - center[1]
    qa = dx * dx + dy * dy
    qb = 2 * (fx * dx + fy * dy)
    qc = fx * fx + fy * fy - radius * radius
    discriminant = qb * qb - 4 * qa * qc
    if qa == 0 or discriminant < 0:
        return []
    root = math.sqrt(discriminant)
    hits = []
    for t in ((-qb - root) / (2 * qa), (-qb + root) / (2 * qa)):
        if 0.0 <= t <= 1.0:
            hits.append((a[0] + t * dx, a[1] + t * dy))
    return hits


class _OriginalPositioner(_Positioner):
    """
    The dimension Protel saved before the positioners (kind 8; the
    Dimensions6 record notes, "Original"), built in a frame
    along its line from (X1, Y1) to (X2, Y2): the line in two parts either
    side of its text, an arrow at each end as long as the text is high and a
    third of that to each side, and a tick across each end HEIGHT to each
    side, all LINEWIDTH wide. The text is the length.
    """

    # 10 mil: the gap either side of the text.
    _GAP = 10 * _UNITS_PER_MIL
    # 40 mil: less room than this puts the text
    # beside the line and the arrows outside.
    _ROOM = 40 * _UNITS_PER_MIL
    # Each line part when the text does not fit.
    _NO_ROOM = -1_000_000

    def graphics(self) -> DimensionGraphics:
        dimension = self.dimension
        start = _saved_point(dimension, "X1", "Y1")
        end = _saved_point(dimension, "X2", "Y2")
        length = _round(_distance(start, end))
        text = self.new_text(self._length_text(length))
        x1, y1, x2, y2 = text.box
        width, height = x2 - x1, y2 - y1
        room = int((length - (2 * self._GAP + width)) / 2)
        if room < 0 or room < self._ROOM:
            room = self._NO_ROOM
        if room > 0:
            text_at = (room + self._GAP, -int(height / 2))
        else:
            text_at = (int((length - width) / 2), -2 * height)
        size = _units(dimension.text_height)
        third = int(size / 3)
        arrow = -size if room < 0 else size
        tick = _units(dimension.height)
        angle = _point_angle(start, end)

        def at(point: Point) -> Point:
            return _add(start, _rotate(point, angle))

        line_width = _units(dimension.line_width)
        for head, tail in (
            (start, at((room, 0))),
            (end, at((length - room, 0))),
            (start, at((arrow, third))),
            (start, at((arrow, -third))),
            (end, at((length - arrow, third))),
            (end, at((length - arrow, -third))),
            (at((0, tick)), at((0, -tick))),
            (at((length, tick)), at((length, -tick))),
        ):
            self.track(head, tail, line_width)
        text.location = at(text_at)
        text.rotation_degrees = math.degrees(angle)
        self.emit_text(text)
        return self.out

    def _length_text(self, length: int) -> str:
        """
        The length in the board's unit (DISPLAYUNIT: 0 metric, 1 imperial) as
        Altium's
        coordinate text spells it, without its unit for STYLE None, with it
        for Normal, and in brackets after a space for Brackets.
        """

        board = getattr(self.pcbdoc, "board", None)
        imperial = int(getattr(board, "display_unit", 1)) == 1
        if imperial:
            value = Decimal(length) / Decimal(_UNITS_PER_MIL)
            number = _trimmed(value.quantize(Decimal("0.001"), rounding=ROUND_HALF_UP))
            word = "mil"
        else:
            value = Decimal(length) * Decimal("0.00000254")
            number = _trimmed(value.quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP))
            word = "mm"
        style = self.dimension.style.strip().lower()
        if style == "none":
            return number
        if style == "normal":
            return number + word
        if style == "brackets":
            return f"{number} ({word})"
        return ""


def _trimmed(value: Decimal) -> str:
    text = f"{value:f}"
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text
