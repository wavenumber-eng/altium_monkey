"""Semantic validation and exact accounting for schematic Paint IR a0."""

from __future__ import annotations

import json
import re
import struct
from dataclasses import dataclass
from hashlib import sha256
from functools import lru_cache
from typing import cast

import msgspec
from msgspec import inspect as type_info

from altium_monkey.altium_schematic_contract import (
    SchematicContractError,
    pointer_child,
)

from .generated import models as dto


_SYNTHETIC_NAMESPACE = re.compile(r"^[a-z][a-z0-9_]*$")
_STORAGE_PER_MIL = 6.399999838322401
_DIRECT2D_SIZE_TOLERANCE_MIL = 0.01 / _STORAGE_PER_MIL
_FLOAT32_UNIT_ROUNDOFF = 2.0**-24
_NAMED_DASHES: dict[str, list[float]] = {
    "solid": [],
    "dash": [2.0, 2.0],
    "dot": [0.0, 2.0],
    "dash_dot": [2.0, 2.0, 0.0, 2.0],
    "dash_dot_dot": [2.0, 2.0, 0.0, 2.0, 0.0, 2.0],
}


@dataclass(slots=True)
class _Counts:
    points: int = 0
    styles: int = 0


def validate_semantics(document: dto.SchPaintDocumentA0) -> set[str]:
    """Validate command values, source links, and cumulative semantic limits."""
    _validate_rect(document.viewport_mil, "/viewport_mil", nondegenerate=True)
    _validate_rect(document.geometry_bounds_mil, "/geometry_bounds_mil")
    _validate_root_bounds_shape(document)
    counts = _Counts()
    counts.points += _rect_points(document.viewport_mil)
    counts.points += _rect_points(document.geometry_bounds_mil)
    links: list[tuple[dto.SourceLink, str]] = []
    resources = {resource.id: resource for resource in document.resources}
    for index, command in enumerate(document.commands):
        _validate_command(
            command, pointer_child("/commands", index), counts, links, resources
        )
    return _validate_source_links(links)


def _validate_root_bounds_shape(document: dto.SchPaintDocumentA0) -> None:
    first = document.commands[0] if document.commands else None
    if not isinstance(first, dto.BeginGroup):
        return
    if not _rects_close(first.bounds_mil, document.geometry_bounds_mil):
        _error("/commands/0/bounds_mil", "root bounds differ from document bounds")


def _validate_command(
    command: dto.Command,
    path: str,
    counts: _Counts,
    links: list[tuple[dto.SourceLink, str]],
    resources: dict[str, dto.Resource],
) -> None:
    if isinstance(command, dto.BeginGroup):
        _validate_rect(command.bounds_mil, f"{path}/bounds_mil")
        counts.points += _rect_points(command.bounds_mil)
        _append_link(command.source, f"{path}/source", links)
    elif isinstance(command, dto.PushClip):
        _validate_rect(command.rect_mil, f"{path}/rect_mil")
        counts.points += 4
    elif isinstance(command, dto.DrawLines):
        counts.points += len(command.points_mil)
        counts.styles += _validate_stroke(command.stroke, f"{path}/stroke")
        _append_link(command.source, f"{path}/source", links)
    elif isinstance(command, (dto.DrawArc, dto.DrawEllipse)):
        _validate_ellipse(command.width_mil, command.height_mil, path)
        counts.points += 1
        counts.styles += _validate_ellipse_paint(command, path)
        if isinstance(command, dto.DrawEllipse):
            counts.points += _paint_points(command.paint)
        _append_link(command.source, f"{path}/source", links)
    elif isinstance(command, dto.DrawPolygons):
        counts.points += _validate_polygons(command.figures_mil, f"{path}/figures_mil")
        counts.styles += _validate_paint(command.paint, f"{path}/paint")
        counts.points += _paint_points(command.paint)
        _append_link(command.source, f"{path}/source", links)
    elif isinstance(command, dto.DrawRoundedRectangle):
        _validate_rounded_rectangle(command, path)
        counts.points += 4
        counts.styles += _validate_paint(command.paint, f"{path}/paint")
        counts.points += _paint_points(command.paint)
        _append_link(command.source, f"{path}/source", links)
    elif isinstance(command, dto.DrawText):
        counts.points += 1
        counts.styles += _validate_font(command.font, f"{path}/font")
        counts.styles += _validate_brush(command.brush, f"{path}/brush")
        counts.points += _brush_points(command.brush)
        _append_link(command.source, f"{path}/source", links)
    elif isinstance(command, dto.DrawImage):
        _validate_rect(command.destination_mil, f"{path}/destination_mil", True)
        _validate_pixel_rect(command.source_pixel, f"{path}/source_pixel")
        _validate_image_crop(command, path, resources)
        _validate_opacity(command.opacity, f"{path}/opacity")
        counts.points += 8
        _append_link(command.source, f"{path}/source", links)


def _validate_image_crop(
    command: dto.DrawImage, path: str, resources: dict[str, dto.Resource]
) -> None:
    resource = resources.get(command.resource_id)
    if resource is None:
        return
    _left, _top, right, bottom = command.source_pixel
    if right > resource.width_px or bottom > resource.height_px:
        _error(f"{path}/source_pixel", "image crop exceeds its resource")


def _validate_ellipse_paint(command: dto.DrawArc | dto.DrawEllipse, path: str) -> int:
    if isinstance(command, dto.DrawArc):
        if not 0.0 <= command.start_degree < 360.0:
            _error(f"{path}/start_degree", "arc start must be normalized")
        if not -360.0 <= command.sweep_degree <= 360.0:
            _error(f"{path}/sweep_degree", "arc sweep is outside [-360, 360]")
        return _validate_stroke(command.stroke, f"{path}/stroke")
    return _validate_paint(command.paint, f"{path}/paint")


def _validate_ellipse(width: float, height: float, path: str) -> None:
    if width <= 0.0 or height <= 0.0:
        _error(path, "ellipse dimensions must be positive")


def _validate_rounded_rectangle(command: dto.DrawRoundedRectangle, path: str) -> None:
    _validate_rect(command.rect_mil, f"{path}/rect_mil")
    left, bottom, right, top = command.rect_mil
    if not _valid_rounded_radius(command.radius_x_mil, left, right):
        _error(f"{path}/radius_x_mil", "rounded-rectangle x radius is invalid")
    if not _valid_rounded_radius(command.radius_y_mil, bottom, top):
        _error(f"{path}/radius_y_mil", "rounded-rectangle y radius is invalid")


def _valid_rounded_radius(radius: float, lower: float, upper: float) -> bool:
    half_extent = (upper - lower) / 2.0
    if 0.0 <= radius <= half_extent:
        return True
    # Each float32-staged endpoint has relative roundoff at most 2**-24.
    # Their errors add when reconstructing a diameter at large coordinates.
    # Retain the existing small-coordinate allowance until validation policy
    # is reviewed; Direct2D's size comparison selects antialiasing, not admission.
    tolerance = max(
        _DIRECT2D_SIZE_TOLERANCE_MIL,
        _FLOAT32_UNIT_ROUNDOFF * abs(lower) + _FLOAT32_UNIT_ROUNDOFF * abs(upper),
    )
    return radius >= 0.0 and 2.0 * (radius - half_extent) <= tolerance


def _validate_polygons(figures: list[list[dto.PointMil]], path: str) -> int:
    point_count = 0
    for index, figure in enumerate(figures):
        figure_path = pointer_child(path, index)
        if len(figure) < 3:
            _error(figure_path, "polygon figure requires three points")
        if figure[0] == figure[-1] and len({tuple(point) for point in figure}) >= 3:
            _error(figure_path, "polygon figure must not repeat its first point")
        point_count += len(figure)
    return point_count


def _validate_paint(paint: dto.ShapePaint | dto.PolygonPaint, path: str) -> int:
    if isinstance(paint, dto.StrokePaint):
        return _validate_stroke(paint.stroke, f"{path}/stroke")
    return _validate_brush(paint.brush, f"{path}/brush")


def _paint_points(paint: dto.ShapePaint | dto.PolygonPaint) -> int:
    return 0 if isinstance(paint, dto.StrokePaint) else _brush_points(paint.brush)


def _brush_points(brush: dto.Brush) -> int:
    if isinstance(brush, dto.LinearGradientBrush):
        return 2
    if isinstance(brush, dto.PatternBrush):
        return 6
    return 0


def _validate_stroke(stroke: dto.Stroke, path: str) -> int:
    if stroke.transformed_width_mil < 0.0 or stroke.realized_width_mil < 0.0:
        _error(path, "stroke widths must be nonnegative")
    if stroke.device_pixels_per_mil <= 0.0:
        _error(f"{path}/device_pixels_per_mil", "device scale must be positive")
    if (
        stroke.minimum_device_width_px is not None
        and stroke.minimum_device_width_px <= 0
    ):
        _error(f"{path}/minimum_device_width_px", "minimum width must be positive")
    if stroke.miter_limit != 1000.0:
        _error(f"{path}/miter_limit", "A0 miter limit must be 1000.0")
    _validate_realized_stroke(stroke, path)
    _validate_dash(stroke, path)
    return _style_elements(stroke)


def _validate_realized_stroke(stroke: dto.Stroke, path: str) -> None:
    try:
        transformed = _f32(stroke.transformed_width_mil * _STORAGE_PER_MIL)
        zoom = _f32(stroke.device_pixels_per_mil / _STORAGE_PER_MIL)
        minimum = (
            0.0
            if stroke.minimum_device_width_px is None
            else _f32(stroke.minimum_device_width_px)
        )
        if stroke.transformed_width_mil != transformed / _STORAGE_PER_MIL:
            _error(
                f"{path}/transformed_width_mil", "stroke width is not float32-realized"
            )
        if stroke.device_pixels_per_mil != zoom * _STORAGE_PER_MIL or zoom <= 0.0:
            _error(
                f"{path}/device_pixels_per_mil", "device scale is not float32-realized"
            )
        if (
            stroke.minimum_device_width_px is not None
            and stroke.minimum_device_width_px != minimum
        ):
            _error(
                f"{path}/minimum_device_width_px",
                "minimum width is not float32-realized",
            )
        expected = _realized_width(stroke, transformed, zoom, minimum)
    except OverflowError as error:
        raise SchematicContractError(
            "invariant", path, "stroke float32 overflow"
        ) from error
    if stroke.realized_width_mil != expected:
        _error(f"{path}/realized_width_mil", "realized stroke width is inconsistent")
    _validate_effective_stroke_fields(stroke, zoom, path)


def _validate_effective_stroke_fields(
    stroke: dto.Stroke, zoom: float, path: str
) -> None:
    if stroke.antialias or stroke.dash_style not in {"dot", "dash_dot", "dash_dot_dot"}:
        return
    zoomed = _f32(stroke.realized_width_mil * _STORAGE_PER_MIL)
    if _f32(zoomed * zoom) > 1.0:
        return
    if (
        stroke.start_cap != "square"
        or stroke.end_cap != "square"
        or stroke.dash_cap != "square"
        or stroke.line_join != "round"
    ):
        _error(path, "non-antialias thin dotted stroke overrides are not effective")


def _realized_width(
    stroke: dto.Stroke, transformed: float, zoom: float, minimum: float
) -> float:
    base = max(_f32(minimum / zoom), transformed)
    thickening = _f32(2.0 / zoom)
    if stroke.antialias:
        realized = _f32(base + thickening) if stroke.thickened else base
    else:
        widened = float(base) + (float(thickening) if stroke.thickened else 0.0)
        device_width = _f32(round(float(zoom) * widened))
        if device_width <= 0.0:
            device_width = 1.0
        realized = _f32(device_width / zoom)
    return float(realized) / _STORAGE_PER_MIL


from .._sch_managed_numeric import managed_f32 as _f32


def _validate_dash(stroke: dto.Stroke, path: str) -> None:
    named = _NAMED_DASHES.get(stroke.dash_style)
    if named is not None:
        if stroke.dash_values != named:
            _error(f"{path}/dash_values", "named dash array is not canonical")
        return
    _validate_custom_dash(stroke.dash_values, f"{path}/dash_values")


def _validate_custom_dash(values: list[float], path: str) -> None:
    pairs = zip(values[0::2], values[1::2], strict=True)
    if not values or len(values) % 2 or any(value < 0.0 for value in values):
        _error(path, "custom dash array shape is invalid")
    if sum(values) <= 0.0 or any(on == 0.0 and off == 0.0 for on, off in pairs):
        _error(path, "custom dash array has a zero cycle")


def _validate_brush(brush: dto.Brush, path: str) -> int:
    if isinstance(brush, dto.LinearGradientBrush):
        if brush.start_mil == brush.end_mil:
            _error(path, "linear-gradient axis must be nondegenerate")
        return _style_elements(brush)
    if isinstance(brush, dto.PatternBrush):
        if any(
            value <= 0.0 for value in (*brush.export_size_mil, *brush.source_size_mil)
        ):
            _error(path, "pattern size coordinates must be positive")
        _validate_opacity(brush.opacity, f"{path}/opacity")
    return _style_elements(brush)


def _validate_font(font: dto.Font, path: str) -> int:
    if not font.family.strip():
        _error(f"{path}/family", "font family must contain non-whitespace text")
    if font.localized_family is not None and not font.localized_family.strip():
        _error(f"{path}/localized_family", "localized family must be nonempty")
    # FontInfo's LineSpaceRatio is (LineSpacing - (CellAscent + CellDescent))
    # / LineSpacing, unclamped: negative for a font whose line spacing is below
    # its cell height, and always below one.
    if font.size_mil <= 0.0 or not font.line_space_ratio < 1.0:
        _error(path, "font size and line-space ratio are invalid")
    if font.fixed_device_size_px is not None and font.fixed_device_size_px <= 0.0:
        _error(f"{path}/fixed_device_size_px", "fixed device size must be positive")
    return _style_elements(font)


def _validate_rect(
    rect: dto.RectMil | None, path: str, nondegenerate: bool = False
) -> None:
    if rect is None:
        return
    left, bottom, right, top = rect
    valid = (
        left < right and bottom < top
        if nondegenerate
        else left <= right and bottom <= top
    )
    if not valid:
        _error(path, "rectangle ordering is invalid")


def _validate_pixel_rect(rect: dto.PixelRect, path: str) -> None:
    left, top, right, bottom = rect
    if left < 0.0 or top < 0.0:
        _error(path, "pixel rectangle must not be negative")
    if left >= right or top >= bottom:
        _error(path, "pixel rectangle must be nondegenerate")


def _validate_opacity(value: float, path: str) -> None:
    if not 0.0 <= value <= 1.0:
        _error(path, "opacity must be in [0, 1]")


def _rect_points(rect: dto.RectMil | None) -> int:
    return 0 if rect is None else 4


def _rects_close(left: dto.RectMil | None, right: dto.RectMil | None) -> bool:
    if left is None or right is None:
        return left is right
    return all(abs(a - b) <= 5e-8 for a, b in zip(left, right, strict=True))


def _append_link(
    link: dto.SourceLink | None,
    path: str,
    links: list[tuple[dto.SourceLink, str]],
) -> None:
    if link is not None:
        links.append((link, path))


def _validate_source_links(links: list[tuple[dto.SourceLink, str]]) -> set[str]:
    by_key: dict[str, dto.SourceLink] = {}
    owners: dict[str, str] = {}
    for link, path in links:
        _validate_source_link(link, path)
        previous = by_key.setdefault(link.source_key, link)
        if _stable_link(previous) != _stable_link(link):
            _error(path, "one source key has conflicting locator semantics")
        owner = _owner_key(link.locator)
        if owner is not None:
            owners[link.source_key] = owner
    for source_key, owner in owners.items():
        if owner not in by_key:
            _error("", f"owner source key {owner!r} does not resolve")
        _validate_owner_chain(source_key, owners)
    return set(by_key)


def _validate_source_link(link: dto.SourceLink, path: str) -> None:
    locator = link.locator
    if link.unique_id is not None and not link.unique_id:
        _error(f"{path}/unique_id", "source-link unique ID must be nonempty")
    if locator.record_kind != link.record_kind:
        _error(path, "locator and link record kinds differ")
    _validate_locator_strings(locator, path)
    _validate_locator_link_identity(locator, link.unique_id, path)
    expected = "source:sha256:" + sha256(_canonical_locator(locator)).hexdigest()
    if link.source_key != expected:
        _error(f"{path}/source_key", "source key does not match canonical locator")


def _validate_locator_link_identity(
    locator: dto.SourceLocator, unique_id: str | None, path: str
) -> None:
    if isinstance(locator, dto.PersistedUidLocator):
        if not locator.unique_id or locator.unique_id != unique_id:
            _error(path, "persisted UID locator does not match link")
    elif isinstance(locator, dto.SourceOrdinalLocator):
        if unique_id is not None:
            _error(path, "source-ordinal link unique ID must be null")
    elif isinstance(locator, (dto.TemplateOrdinalLocator, dto.SyntheticLocator)):
        if unique_id is not None:
            _error(path, "generated locator link unique ID must be null")
    elif locator.unique_id != unique_id:
        _error(path, "lineage locator unique ID does not match link")


def _validate_locator_strings(locator: dto.SourceLocator, path: str) -> None:
    if isinstance(locator, dto.TemplateOrdinalLocator) and not locator.template_kind:
        _error(path, "template kind must be nonempty")
    if isinstance(locator, dto.SyntheticLocator) and not _SYNTHETIC_NAMESPACE.fullmatch(
        locator.namespace
    ):
        _error(path, "synthetic namespace is invalid")
    if isinstance(locator, dto.PlacementLocator) and not locator.instance_id:
        _error(path, "placement instance ID must be nonempty")
    if isinstance(locator, (dto.PlacementLocator, dto.ExtractionLocator)):
        if locator.unique_id is not None and not locator.unique_id:
            _error(path, "locator unique ID must be nonempty")


def _canonical_locator(locator: dto.SourceLocator) -> bytes:
    built = msgspec.to_builtins(locator)
    # codec: JSON text is UTF-8
    return json.dumps(
        built,
        ensure_ascii=False,
        allow_nan=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")


def _stable_link(link: dto.SourceLink) -> tuple[object, str, str | None]:
    return msgspec.to_builtins(link.locator), link.record_kind, link.unique_id


def _owner_key(locator: dto.SourceLocator) -> str | None:
    if isinstance(locator, (dto.PersistedUidLocator, dto.SourceOrdinalLocator)):
        return locator.owner_source_key
    return None


def _validate_owner_chain(source_key: str, owners: dict[str, str]) -> None:
    seen: set[str] = set()
    current = source_key
    while current in owners:
        if current in seen:
            _error("", "source owner graph contains a cycle")
        seen.add(current)
        current = owners[current]


def _count_utf16_units(document: dto.SchPaintDocumentA0) -> int:
    return _value_utf16_units(document)


def _style_elements(
    style: dto.Stroke | dto.Font | dto.Brush | dto.ShapePaint | dto.PolygonPaint,
) -> int:
    if isinstance(style, dto.Stroke):
        return 1 + len(style.dash_values)
    if isinstance(style, dto.LinearGradientBrush):
        return 3
    if isinstance(style, dto.StrokePaint):
        return _style_elements(style.stroke)
    if isinstance(style, (dto.FillPaint, dto.PolygonFillPaint)):
        return _style_elements(style.brush)
    return 1


def _command_styles(command: dto.Command) -> int:
    if isinstance(command, (dto.DrawLines, dto.DrawArc)):
        return _style_elements(command.stroke)
    if isinstance(
        command, (dto.DrawEllipse, dto.DrawPolygons, dto.DrawRoundedRectangle)
    ):
        return _style_elements(command.paint)
    if isinstance(command, dto.DrawText):
        return _style_elements(command.font) + _style_elements(command.brush)
    return 0


def _value_utf16_units(value: object, field_name: str | None = None) -> int:
    if isinstance(value, str):
        return 0 if field_name == "data_base64" else _string_utf16_units(value)
    if isinstance(value, msgspec.Struct):
        tag = value.__struct_config__.tag
        units = _string_utf16_units(tag) if isinstance(tag, str) else 0
        return units + sum(
            _value_utf16_units(getattr(value, name), encoded)
            for name, encoded in _text_fields(type(value))
        )
    if isinstance(value, dict):
        return sum(
            _value_utf16_units(child, key)
            for key, child in cast(dict[str, object], value).items()
        )
    if isinstance(value, (list, tuple)):
        return sum(_value_utf16_units(child) for child in cast(list[object], value))
    return 0


def _string_utf16_units(value: str) -> int:
    if value.isascii():
        return len(value)
    units = 0
    for index, character in enumerate(value):
        scalar = ord(character)
        if 0xD800 <= scalar <= 0xDFFF:
            raise UnicodeEncodeError(
                "utf-16-le", value, index, index + 1, "surrogates not allowed"
            )
        units += 1 + int(scalar > 0xFFFF)
    return units


@lru_cache(maxsize=None)
def _text_fields(struct: type[msgspec.Struct]) -> tuple[tuple[str, str], ...]:
    info = cast(type_info.StructType, type_info.type_info(struct))
    # Numeric DTO arrays cannot contribute string values. Skip them by their
    # generated type metadata, without walking source-sized geometry or dashes.
    return tuple(
        (field.name, field.encode_name)
        for field in info.fields
        if not _numeric_type(field.type)
    )


def _numeric_type(info: type_info.Type) -> bool:
    if isinstance(
        info,
        (
            type_info.IntType,
            type_info.FloatType,
            type_info.BoolType,
            type_info.NoneType,
        ),
    ):
        return True
    if isinstance(info, type_info.LiteralType):
        return all(isinstance(value, int) for value in info.values)
    if isinstance(info, type_info.UnionType):
        return all(_numeric_type(child) for child in info.types)
    if isinstance(info, type_info.CollectionType):
        return _numeric_type(info.item_type)
    if isinstance(info, type_info.TupleType):
        return all(_numeric_type(child) for child in info.item_types)
    return False


def _error(path: str, detail: str) -> None:
    raise SchematicContractError("invariant", path, detail)


__all__ = ("validate_semantics",)
