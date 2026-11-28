"""Identify editor-only Paint IR marks for output adapters."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import cast

from ._model import SchPaintSourceLink


type _Rect = tuple[float, float, float, float]
type _Point = tuple[float, float]


def is_editor_hotspot(
    source_kind: str,
    group_roles: Sequence[str],
    kind: str,
    fields: Mapping[str, object],
    source: SchPaintSourceLink | None,
) -> bool:
    if (
        source_kind not in {"schdoc", "schlib_symbol", "schlib_part", "physical_page"}
        or kind != "draw_rounded_rectangle"
        or "source" not in group_roles
        or (
            source is not None
            and source.record_kind
            not in {"pin", "no_erc", "net_label", "power_port", "bus_entry", "port"}
        )
    ):
        return False
    paint = cast(Mapping[str, object], fields["paint"])
    if paint["kind"] != "fill":
        return False
    brush = cast(Mapping[str, object], paint["brush"])
    if brush["kind"] != "solid" or brush["color"] != "#e8eff6ff":
        return False
    return _is_hotspot_square(fields)


def _is_hotspot_square(fields: Mapping[str, object]) -> bool:
    left, bottom, right, top = cast(_Rect, fields["rect_mil"])
    return (
        fields["radius_x_mil"] == 0.0
        and fields["radius_y_mil"] == 0.0
        and abs((right - left) - 0.3125) < 0.0001
        and abs((top - bottom) - 0.3125) < 0.0001
    )


def is_sheet_editor_grid(
    source_kind: str,
    group_roles: Sequence[str],
    kind: str,
    fields: Mapping[str, object],
    source: SchPaintSourceLink | None,
) -> bool:
    if (
        source_kind not in {"schdoc", "physical_page"}
        or tuple(group_roles) != ("root", "document", "source")
        or kind != "draw_lines"
    ):
        return False
    if source is not None and source.record_kind != "sheet":
        return False
    points = cast(tuple[_Point, ...], fields["points_mil"])
    if len(points) != 2 or (
        points[0][0] != points[1][0] and points[0][1] != points[1][1]
    ):
        return False
    return _has_editor_grid_pen(cast(Mapping[str, object], fields["stroke"]))


def _has_editor_grid_pen(stroke: Mapping[str, object]) -> bool:
    if (
        stroke["transformed_width_mil"] != 0.0
        or stroke["minimum_device_width_px"] != 1.0
        or stroke["dash_offset"] != 10.0
    ):
        return False
    # Managed captures lack source links; this reserved palette distinguishes
    # editor grid strokes from ordinary schematic geometry.
    style = (stroke["color"], stroke["dash_style"], stroke["dash_values"])
    return style in {
        ("#f0f0ebff", "dash", (2.0, 2.0)),
        ("#dcdcd7ff", "solid", ()),
    }
