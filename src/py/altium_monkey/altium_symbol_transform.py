"""
Coordinate transforms between schematic-space and symbol-space objects.
"""

from __future__ import annotations

import random
import string
from collections.abc import Callable
from copy import deepcopy
from typing import Protocol, TypeGuard, TypeVar, cast

from .altium_record_types import CoordPoint, SchRecordType

T = TypeVar("T")


class _HasValue(Protocol):
    @property
    def value(self) -> int:
        raise NotImplementedError("enum-like value")


class _TransformComponent(Protocol):
    @property
    def location(self) -> CoordPoint:
        raise NotImplementedError("component location")

    @property
    def orientation(self) -> int | _HasValue:
        raise NotImplementedError("component orientation")

    @property
    def is_mirrored(self) -> bool:
        raise NotImplementedError("component mirror state")


class _HasMutableValue(Protocol):
    value: int


class _HasLocation(Protocol):
    location: CoordPoint


class _HasCorner(Protocol):
    corner: CoordPoint


class _HasRectangle(Protocol):
    location: CoordPoint
    corner: CoordPoint


class _HasVertices(Protocol):
    vertices: list[object]


class _HasPoints(Protocol):
    points: list[object]


class _HasOrientation(Protocol):
    orientation: int | _HasMutableValue


class _HasPinConglomerate(Protocol):
    pin_conglomerate: int


class _HasRawRecord(Protocol):
    _raw_record: object | None


class _HasUniqueId(Protocol):
    unique_id: str


def _has_location(obj: object) -> TypeGuard[_HasLocation]:
    location_obj = cast(_HasLocation, obj)
    return hasattr(obj, "location") and isinstance(location_obj.location, CoordPoint)


def _has_corner(obj: object) -> TypeGuard[_HasCorner]:
    corner_obj = cast(_HasCorner, obj)
    return hasattr(obj, "corner") and isinstance(corner_obj.corner, CoordPoint)


def _has_rectangle(obj: object) -> TypeGuard[_HasRectangle]:
    rectangle_obj = cast(_HasRectangle, obj)
    return (
        hasattr(obj, "location")
        and hasattr(obj, "corner")
        and isinstance(rectangle_obj.location, CoordPoint)
        and isinstance(rectangle_obj.corner, CoordPoint)
    )


def _has_vertices(obj: object) -> TypeGuard[_HasVertices]:
    return hasattr(obj, "vertices")


def _has_points(obj: object) -> TypeGuard[_HasPoints]:
    return hasattr(obj, "points")


def _has_orientation(obj: object) -> TypeGuard[_HasOrientation]:
    return hasattr(obj, "orientation")


def _has_pin_conglomerate(obj: object) -> TypeGuard[_HasPinConglomerate]:
    return hasattr(obj, "pin_conglomerate")


def _has_raw_record(obj: object) -> TypeGuard[_HasRawRecord]:
    return hasattr(obj, "_raw_record")


def _has_unique_id(obj: object) -> TypeGuard[_HasUniqueId]:
    return hasattr(obj, "unique_id")


def _orientation_to_int(orientation: int | _HasValue) -> int:
    if isinstance(orientation, int):
        return int(orientation)
    return int(orientation.value)


def _component_transform(
    component: _TransformComponent,
) -> tuple[float, float, int, bool]:
    return (
        component.location.x_mils,
        component.location.y_mils,
        _orientation_to_int(component.orientation),
        component.is_mirrored,
    )


def _transform_coord_point(
    point: CoordPoint,
    point_transform: Callable[
        [float, float, float, float, int, bool], tuple[float, float]
    ],
    comp_x: float,
    comp_y: float,
    orient: int,
    mirror: bool,
) -> CoordPoint:
    x, y = point_transform(point.x_mils, point.y_mils, comp_x, comp_y, orient, mirror)
    return CoordPoint.from_mils(x, y)


def _transform_coord_list(
    values: list[object],
    point_transform: Callable[
        [float, float, float, float, int, bool], tuple[float, float]
    ],
    comp_x: float,
    comp_y: float,
    orient: int,
    mirror: bool,
) -> list[object]:
    transformed: list[object] = []
    for value in values:
        if isinstance(value, CoordPoint):
            transformed.append(
                _transform_coord_point(
                    value, point_transform, comp_x, comp_y, orient, mirror
                )
            )
        else:
            transformed.append(value)
    return transformed


def _is_pin_like(obj: object) -> bool:
    from .altium_record_sch__pin import AltiumSchPin

    return isinstance(obj, AltiumSchPin) or _has_pin_conglomerate(obj)


def _transform_pin_like_orientation(
    obj: object,
    comp_orient: int,
    mirror: bool,
    orientation_transform: Callable[[int, int, bool], int],
) -> None:
    from .altium_sch_enums import Rotation90
    from .altium_record_sch__pin import AltiumSchPin

    if not _is_pin_like(obj) or not _has_orientation(obj):
        return

    new_orient = orientation_transform(
        _orientation_to_int(obj.orientation), comp_orient, mirror
    )
    if isinstance(obj, AltiumSchPin):
        obj.orientation = Rotation90(new_orient)
    else:
        obj.orientation = new_orient

    if _has_pin_conglomerate(obj):
        obj.pin_conglomerate = (obj.pin_conglomerate & ~0x03) | new_orient


def generate_unique_id() -> str:
    """
    Generate an 8-character alphanumeric unique ID.

    Altium uses unique IDs to identify objects. When cloning objects
    (e.g., from library to schematic), always regenerate IDs.

    Returns:
        8-character string of uppercase letters and digits
    """
    return "".join(random.choices(string.ascii_uppercase + string.digits, k=8))


def transform_point_to_symbol_space(
    x_mils: float,
    y_mils: float,
    comp_x_mils: float,
    comp_y_mils: float,
    orientation: int,
    is_mirrored: bool,
) -> tuple[float, float]:
    """
    Transform a point from schematic-space to symbol-space.

    Args:
        x_mils: Point X coordinate in mils (schematic space)
        y_mils: Point Y coordinate in mils (schematic space)
        comp_x_mils: Component location X in mils
        comp_y_mils: Component location Y in mils
        orientation: Component rotation (0=0deg, 1=90deg, 2=180deg, 3=270deg CCW)
        is_mirrored: Component is horizontally mirrored (Y-axis flip)

    Returns:
        Tuple (x, y) in symbol-space mils

    Note:
        Altium applies transformations in order: Rotate -> Mirror
        To reverse: Translate -> Un-mirror -> Un-rotate
    """
    x = x_mils - comp_x_mils
    y = y_mils - comp_y_mils

    if is_mirrored:
        x = -x

    if orientation == 1:
        x, y = y, -x
    elif orientation == 2:
        x, y = -x, -y
    elif orientation == 3:
        x, y = -y, x

    return x, y


def transform_point_to_schematic_space(
    x_mils: float,
    y_mils: float,
    comp_x_mils: float,
    comp_y_mils: float,
    orientation: int,
    is_mirrored: bool,
) -> tuple[float, float]:
    """
    Transform a point from symbol-space to schematic-space.

    This is the inverse of transform_point_to_symbol_space().

    Args:
        x_mils: Point X coordinate in mils (symbol space)
        y_mils: Point Y coordinate in mils (symbol space)
        comp_x_mils: Component location X in mils
        comp_y_mils: Component location Y in mils
        orientation: Component rotation (0=0deg, 1=90deg, 2=180deg, 3=270deg CCW)
        is_mirrored: Component is horizontally mirrored (Y-axis flip)

    Returns:
        Tuple (x, y) in schematic-space mils

    Note:
        Altium applies transformations in order: Rotate -> Mirror -> Translate
        We apply: Rotate -> Mirror -> Translate
    """
    x, y = x_mils, y_mils

    if orientation == 1:
        x, y = -y, x
    elif orientation == 2:
        x, y = -x, -y
    elif orientation == 3:
        x, y = y, -x

    if is_mirrored:
        x = -x

    x += comp_x_mils
    y += comp_y_mils
    return x, y


def _normalize_arc_angle(angle: float) -> float:
    """Altium's normalize angle: into [0, 360], keeping exactly 360."""
    while angle > 360.0:
        angle -= 360.0
    while angle < 0.0:
        angle += 360.0
    return angle


def _mirror_arc_angles(start: float, end: float) -> tuple[float, float]:
    """Altium's mirror angle: reflect both angles across the y axis and swap
    them, so the arc keeps its counter-clockwise traversal."""

    def reflect(angle: float) -> float:
        return 180.0 - angle if angle <= 180.0 else 540.0 - angle

    return reflect(end), reflect(start)


def _is_full_arc(start: float, end: float) -> bool:
    return start == end or abs(end - start) == 360.0


def transform_arc_angles_to_symbol_space(
    start: float, end: float, orientation: int, is_mirrored: bool
) -> tuple[float, float]:
    """Undo a component placement on an arc's start and end angles.

    Altium places a child arc by Altium's arc quarter turn (Altium's rotate angle
    on both angles) and then Altium's arc mirror (Altium's mirror angle); this
    undoes the mirror, then the rotation, as transform_point_to_symbol_space
    does for points. A full circle is left as stored.
    """
    if _is_full_arc(start, end):
        return start, end
    if is_mirrored:
        start, end = _mirror_arc_angles(start, end)
    turn = 90.0 * orientation
    return _normalize_arc_angle(start - turn), _normalize_arc_angle(end - turn)


def transform_arc_angles_to_schematic_space(
    start: float, end: float, orientation: int, is_mirrored: bool
) -> tuple[float, float]:
    """Place an arc's start and end angles as Altium places a child arc: Altium's arc
    quarter turn, then Altium's arc mirror. A full circle is left as stored."""
    if _is_full_arc(start, end):
        return start, end
    turn = 90.0 * orientation
    start, end = _normalize_arc_angle(start + turn), _normalize_arc_angle(end + turn)
    if is_mirrored:
        start, end = _mirror_arc_angles(start, end)
    return start, end


def transform_arc_like_geometry(
    obj: object,
    orientation: int,
    is_mirrored: bool,
    *,
    to_symbol: bool,
) -> None:
    """Place or unplace an arc, pie, elliptical arc or ellipse in place.

    The angles follow transform_arc_angles_*; an elliptical arc's or ellipse's
    radii swap at 90 and 270 degrees (Altium's elliptical arc quarter turn,
    Altium's ellipse quarter turn).
    """
    if hasattr(obj, "start_angle") and hasattr(obj, "end_angle"):
        transform = (
            transform_arc_angles_to_symbol_space
            if to_symbol
            else transform_arc_angles_to_schematic_space
        )
        start, end = transform(
            float(getattr(obj, "start_angle")),
            float(getattr(obj, "end_angle")),
            orientation,
            is_mirrored,
        )
        setattr(obj, "start_angle", start)
        setattr(obj, "end_angle", end)
    if orientation % 2 == 1 and hasattr(obj, "secondary_radius"):
        _swap_attributes(obj, "radius", "secondary_radius")
        _swap_attributes(obj, "radius_frac", "secondary_radius_frac")


def _swap_attributes(obj: object, first: str, second: str) -> None:
    if hasattr(obj, first) and hasattr(obj, second):
        value = getattr(obj, first)
        setattr(obj, first, getattr(obj, second))
        setattr(obj, second, value)


# The horizontal anchors (None, Both, Left, Right) and the vertical ones
# (None, Both, Top, Bottom) share their values: Left/Top <-> Right/Bottom,
# None and Both kept.
_ANCHOR_FLIP = {0: 0, 1: 1, 2: 3, 3: 2}


def mirror_text_justification(justification: int, orientation: int) -> int:
    """A text's justification mirrored at `orientation`, as Altium mirrors it.

    Left and right swap at 0 and 180 degrees, top and bottom at 90 and 270;
    a value outside the nine justifications is kept, as Altium keeps it.
    """
    if not 0 <= justification <= 8:
        return justification
    row, column = divmod(justification, 3)
    if orientation % 2 == 0:
        column = 2 - column
    else:
        row = 2 - row
    return row * 3 + column


def rotate_text_anchors(
    horizontal: int, vertical: int, rotate_by: int
) -> tuple[int, int]:
    """A parameter's text anchors turned by quarter turns, as Altium turns them.

    An anchor value Altium does not name leaves the other anchor as it was.
    """
    turn = rotate_by % 4
    if turn == 1:
        return (
            vertical if vertical in _ANCHOR_FLIP else horizontal,
            _ANCHOR_FLIP.get(horizontal, vertical),
        )
    if turn == 2:
        return (
            _ANCHOR_FLIP.get(horizontal, horizontal),
            _ANCHOR_FLIP.get(vertical, vertical),
        )
    if turn == 3:
        return (
            _ANCHOR_FLIP.get(vertical, horizontal),
            horizontal if horizontal in _ANCHOR_FLIP else vertical,
        )
    return horizontal, vertical


def _turns_with_component(obj: object) -> bool:
    """A label or parameter turns with its component, except an autopositioned parameter
    (Altium's component should param be moved), which Altium lays out again."""
    from .altium_record_sch__label import AltiumSchLabel
    from .altium_record_sch__parameter import AltiumSchParameter

    if isinstance(obj, AltiumSchParameter):
        return not obj.auto_position
    return isinstance(obj, AltiumSchLabel)


def _rotate_text(obj: object, rotate_by: int) -> None:
    """Altium's label quarter turn, and Altium's complex text quarter turn for a
    parameter."""
    from .altium_record_sch__parameter import AltiumSchParameter
    from .altium_sch_enums import TextOrientation

    if rotate_by % 4 == 0:
        return
    orientation = int(getattr(obj, "orientation"))
    setattr(obj, "orientation", TextOrientation((orientation + rotate_by) % 4))
    if isinstance(obj, AltiumSchParameter):
        obj.text_horz_anchor, obj.text_vert_anchor = rotate_text_anchors(
            obj.text_horz_anchor, obj.text_vert_anchor, rotate_by
        )


def _mirror_text(obj: object) -> None:
    """Altium's label mirror, and Altium's complex text mirror for a parameter."""
    from .altium_record_sch__parameter import AltiumSchParameter
    from .altium_sch_enums import TextJustification

    setattr(obj, "is_mirrored", not bool(getattr(obj, "is_mirrored")))
    justification = mirror_text_justification(
        int(getattr(obj, "justification")), int(getattr(obj, "orientation"))
    )
    setattr(obj, "justification", TextJustification(justification))
    if isinstance(obj, AltiumSchParameter) and obj.text_horz_anchor in (2, 3):
        obj.text_horz_anchor = _ANCHOR_FLIP[obj.text_horz_anchor]


def transform_text_like_attributes(
    obj: object,
    orientation: int,
    is_mirrored: bool,
    *,
    to_symbol: bool,
) -> None:
    """Place or unplace a component's label, parameter or designator in place.

    Altium places a part's children by RotateBy90DontMoveAutoposParams and
    then MirrorDontMoveAutoposParams, and unplaces them by mirroring first and
    then turning by 4 - orientation (Altium's part graphical elements update).
    A text turns its orientation and anchors; a mirror toggles its mirror flag
    and mirrors its justification for its orientation at that moment.
    Autopositioned parameters keep their text attributes.
    """
    if not _turns_with_component(obj):
        return
    if to_symbol:
        if is_mirrored:
            _mirror_text(obj)
        _rotate_text(obj, -orientation)
        return
    _rotate_text(obj, orientation)
    if is_mirrored:
        _mirror_text(obj)


def font_rotation_for_text_orientation(orientation: int) -> int:
    """Return the font-table rotation in degrees for a text orientation (0 or 90)."""
    return 90 if int(orientation) % 2 == 1 else 0


def update_text_font_from_orientation(
    obj: object,
    font_manager: object | None,
) -> None:
    """Refresh a turned text record's font ID to match its orientation rotation."""
    if font_manager is None or not _turns_with_component(obj):
        return
    font_id = getattr(obj, "font_id", None)
    if not isinstance(font_id, int):
        return
    get_font_info = getattr(font_manager, "get_font_info", None)
    get_or_create_font = getattr(font_manager, "get_or_create_font", None)
    if not callable(get_font_info) or not callable(get_or_create_font):
        return
    font_info = get_font_info(font_id)
    if not isinstance(font_info, dict):
        return
    target_rotation = font_rotation_for_text_orientation(
        _orientation_to_int(getattr(obj, "orientation", 0))
    )
    if int(font_info.get("rotation", 0)) == target_rotation:
        return
    new_font_id = get_or_create_font(
        font_name=str(font_info.get("name", "Times New Roman")),
        font_size=int(font_info.get("size", 10)),
        bold=bool(font_info.get("bold", False)),
        italic=bool(font_info.get("italic", False)),
        rotation=target_rotation,
        underline=bool(font_info.get("underline", False)),
        strikeout=bool(font_info.get("strikeout", False)),
    )
    setattr(obj, "font_id", int(new_font_id))


def transform_ieee_symbol_orientation(
    symbol_orient: int,
    symbol_mirrored: bool,
    comp_orient: int,
    comp_mirrored: bool,
    *,
    to_symbol: bool,
) -> tuple[int, bool]:
    """Place or unplace an IEEE symbol's quarter-turn orientation and mirror flag.

    An IEEE symbol applies its quarter-turn rotation before its horizontal mirror,
    so component rotation composes with negated sign when the symbol is mirrored.
    """
    if to_symbol:
        mirrored = symbol_mirrored ^ comp_mirrored
        delta = comp_orient if mirrored else -comp_orient
        return (symbol_orient + delta) % 4, mirrored
    delta = -comp_orient if symbol_mirrored else comp_orient
    return (symbol_orient + delta) % 4, symbol_mirrored ^ comp_mirrored


def transform_ieee_symbol_attributes(
    obj: object,
    orientation: int,
    is_mirrored: bool,
    *,
    to_symbol: bool,
) -> None:
    """Place or unplace a component child IEEE symbol in place."""
    if getattr(obj, "record_type", None) != SchRecordType.IEEE_SYMBOL:
        return
    if not _has_orientation(obj):
        return
    from .altium_sch_enums import Rotation90

    new_orient, new_mirrored = transform_ieee_symbol_orientation(
        _orientation_to_int(obj.orientation),
        bool(getattr(obj, "is_mirrored", False)),
        orientation,
        is_mirrored,
        to_symbol=to_symbol,
    )
    obj.orientation = Rotation90(new_orient)
    setattr(obj, "is_mirrored", new_mirrored)


def transform_image_orientation(
    image_orient: int,
    comp_orient: int,
    *,
    to_symbol: bool,
) -> int:
    """Place or unplace a schematic image's quarter-turn orientation.

    Horizontal component mirroring keeps the image's stored quarter-turn orientation.
    """
    delta = -comp_orient if to_symbol else comp_orient
    return (image_orient + delta) % 4


def transform_image_attributes(
    obj: object,
    orientation: int,
    *,
    to_symbol: bool,
) -> None:
    """Place or unplace a component child image's quarter-turn orientation in place."""
    if getattr(obj, "record_type", None) != SchRecordType.IMAGE:
        return
    if not _has_orientation(obj):
        return
    from .altium_sch_enums import Rotation90

    new_orient = transform_image_orientation(
        _orientation_to_int(obj.orientation),
        orientation,
        to_symbol=to_symbol,
    )
    obj.orientation = Rotation90(new_orient)


def normalize_rectangle_family_coords(obj: object) -> None:
    """positive-slope normalization for a rectangle, round rectangle, text frame or
    image, as Altium's rectangle quarter turn and rectangle mirror apply it."""
    if getattr(obj, "record_type", None) in (
        SchRecordType.RECTANGLE,
        SchRecordType.ROUND_RECTANGLE,
        SchRecordType.TEXT_FRAME,
        SchRecordType.IMAGE,
    ):
        normalize_rectangle_coords(obj)


def transform_pin_orientation(
    pin_orient: int, comp_orient: int, is_mirrored: bool
) -> int:
    """
    Transform PIN orientation from schematic-space to symbol-space.

    PIN orientations: 0=RIGHT, 1=UP, 2=LEFT, 3=DOWN

    Args:
        pin_orient: PIN orientation in schematic (0-3)
        comp_orient: Component rotation (0-3)
        is_mirrored: Component is horizontally mirrored

    Returns:
        PIN orientation in symbol-space (0-3)
    """
    if is_mirrored:
        if pin_orient == 0:
            pin_orient = 2
        elif pin_orient == 2:
            pin_orient = 0

    return (pin_orient - comp_orient) % 4


def transform_pin_orientation_to_schematic(
    pin_orient: int,
    comp_orient: int,
    is_mirrored: bool,
) -> int:
    """
    Transform PIN orientation from symbol-space to schematic-space.

    This is the inverse of transform_pin_orientation().

    PIN orientations: 0=RIGHT, 1=UP, 2=LEFT, 3=DOWN

    Args:
        pin_orient: PIN orientation in symbol (0-3)
        comp_orient: Component rotation (0-3)
        is_mirrored: Component is horizontally mirrored

    Returns:
        PIN orientation in schematic-space (0-3)
    """
    result = (pin_orient + comp_orient) % 4

    if is_mirrored:
        if result == 0:
            result = 2
        elif result == 2:
            result = 0

    return result


def to_symbol_space(obj: T, component: _TransformComponent) -> T:
    """
    Transform an OOP object from schematic-space to symbol-space.

    Returns a deep copy with transformed coordinates. Works with any object
    that has location/corner/vertices attributes (AltiumSchPin,
    AltiumSchRectangle, AltiumSchLine, AltiumSchPolyline, etc.).

    Args:
        obj: OOP record object with coordinate attributes
        component: AltiumSchComponent with location, orientation, is_mirrored

    Returns:
        Deep copy of obj with coordinates transformed to symbol-space
    """
    result: T = deepcopy(obj)
    comp_x, comp_y, orient, mirror = _component_transform(component)

    if _has_location(result):
        result.location = _transform_coord_point(
            result.location,
            transform_point_to_symbol_space,
            comp_x,
            comp_y,
            orient,
            mirror,
        )

    if _has_corner(result):
        result.corner = _transform_coord_point(
            result.corner,
            transform_point_to_symbol_space,
            comp_x,
            comp_y,
            orient,
            mirror,
        )

    if _has_vertices(result) and result.vertices:
        result.vertices = _transform_coord_list(
            result.vertices,
            transform_point_to_symbol_space,
            comp_x,
            comp_y,
            orient,
            mirror,
        )

    _transform_pin_like_orientation(result, orient, mirror, transform_pin_orientation)
    transform_arc_like_geometry(result, orient, mirror, to_symbol=True)
    transform_text_like_attributes(result, orient, mirror, to_symbol=True)
    transform_ieee_symbol_attributes(result, orient, mirror, to_symbol=True)
    transform_image_attributes(result, orient, to_symbol=True)
    normalize_rectangle_family_coords(result)
    return cast(T, result)


def normalize_rectangle_coords(rect: object) -> None:
    """
    Normalize rectangle coordinates (positive-slope normalization convention).

    Altium convention: Location.X <= Corner.X and Location.Y <= Corner.Y
    After un-mirror transformation, coordinates may be swapped.

    Modifies rect in-place.

    Args:
        rect: Object with location and corner CoordPoint attributes
    """
    if not _has_rectangle(rect):
        return

    rectangle = cast(_HasRectangle, rect)

    loc_x = rectangle.location.x_mils
    loc_y = rectangle.location.y_mils
    corner_x = rectangle.corner.x_mils
    corner_y = rectangle.corner.y_mils

    needs_update = False
    new_loc_x, new_loc_y = loc_x, loc_y
    new_corner_x, new_corner_y = corner_x, corner_y

    if loc_x > corner_x:
        new_loc_x, new_corner_x = corner_x, loc_x
        needs_update = True

    if loc_y > corner_y:
        new_loc_y, new_corner_y = corner_y, loc_y
        needs_update = True

    if needs_update:
        rectangle.location = CoordPoint.from_mils(new_loc_x, new_loc_y)
        rectangle.corner = CoordPoint.from_mils(new_corner_x, new_corner_y)


def to_schematic_space(
    obj: T,
    component: _TransformComponent,
    regenerate_id: bool = True,
) -> T:
    """
    Transform an OOP object from symbol-space to schematic-space.

    Returns a deep copy with transformed coordinates. Works with any object
    that has location/corner/vertices attributes (AltiumSchPin,
    AltiumSchRectangle, AltiumSchLine, AltiumSchPolyline, etc.).

    This is the inverse of to_symbol_space() and is used when inserting
    library symbols into schematics.

    Args:
        obj: OOP record object with coordinate attributes
        component: AltiumSchComponent with location, orientation, is_mirrored
        regenerate_id: If True, generate a new unique_id for the clone (default True)

    Returns:
        Deep copy of obj with coordinates transformed to schematic-space
    """
    result: T = deepcopy(obj)

    if _has_raw_record(result):
        result._raw_record = None

    if regenerate_id and _has_unique_id(result):
        result.unique_id = generate_unique_id()

    comp_x, comp_y, orient, mirror = _component_transform(component)

    if _has_location(result):
        result.location = _transform_coord_point(
            result.location,
            transform_point_to_schematic_space,
            comp_x,
            comp_y,
            orient,
            mirror,
        )

    if _has_corner(result):
        result.corner = _transform_coord_point(
            result.corner,
            transform_point_to_schematic_space,
            comp_x,
            comp_y,
            orient,
            mirror,
        )

    if _has_vertices(result) and result.vertices:
        result.vertices = _transform_coord_list(
            result.vertices,
            transform_point_to_schematic_space,
            comp_x,
            comp_y,
            orient,
            mirror,
        )

    if _has_points(result) and result.points:
        result.points = _transform_coord_list(
            result.points,
            transform_point_to_schematic_space,
            comp_x,
            comp_y,
            orient,
            mirror,
        )

    _transform_pin_like_orientation(
        result, orient, mirror, transform_pin_orientation_to_schematic
    )
    transform_arc_like_geometry(result, orient, mirror, to_symbol=False)
    transform_text_like_attributes(result, orient, mirror, to_symbol=False)
    transform_ieee_symbol_attributes(result, orient, mirror, to_symbol=False)
    transform_image_attributes(result, orient, to_symbol=False)
    normalize_rectangle_family_coords(result)
    return cast(T, result)
