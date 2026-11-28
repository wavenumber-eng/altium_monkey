"""SVG text helpers shared by SVG writers.

Gfx paint and appearance styles, element ids, data attributes and document
metadata. Holds no scene model.
"""

from __future__ import annotations

from altium_monkey.gfx.generated import GfxAppearance
from altium_monkey.gfx.generated import GfxFillSolid
from altium_monkey.gfx.generated import GfxPaintArgb
from altium_monkey.gfx.generated import GfxPaintLayerMaterial
from altium_monkey.gfx.generated import GfxStrokeOutline
from collections.abc import Mapping
from msgspec import UNSET
from altium_monkey.geom import _svg as _geom_svg
import html
import json
import math
import re


DEFAULT_LAYER_COLOR = "#B87333"


def _fmt(value: float, *, precision: int = 6) -> str:
    return _geom_svg.format_number(value, precision=precision)


def _mm(value: float) -> float:
    return _geom_svg.mm(value)


def _argb(value: str) -> tuple[str, float]:
    alpha = int(value[1:3], 16) / 255.0
    return f"#{value[3:]}", alpha


def _paint(
    paint: object,
    *,
    layer_key: str,
    layer_materials: Mapping[str, str],
) -> tuple[str, float]:
    if isinstance(paint, GfxPaintArgb):
        return _argb(paint.color)
    if isinstance(paint, GfxPaintLayerMaterial):
        color = layer_materials.get(layer_key, DEFAULT_LAYER_COLOR)
        return _argb(color) if len(color) == 9 else (color, 1.0)
    raise ValueError(f"IR 2D SVG does not support paint {type(paint).__name__}")


def _appearance_style(
    appearance: GfxAppearance,
    *,
    layer_key: str,
    layer_materials: Mapping[str, str],
    precision: int = 6,
    opacity_override: float | None = None,
) -> str:
    parts: list[str] = []
    if isinstance(appearance.fill, GfxFillSolid):
        color, opacity = _paint(
            appearance.fill.paint, layer_key=layer_key, layer_materials=layer_materials
        )
        parts.extend(
            (
                f'fill="{html.escape(color)}"',
                f'fill-opacity="{_fmt(opacity if opacity_override is None else opacity_override, precision=precision)}"',
            )
        )
        if appearance.fill.composite != "source_over":
            parts.append(f'data-gfx-composite="{appearance.fill.composite}"')
    else:
        parts.append('fill="none"')
    if isinstance(appearance.stroke, GfxStrokeOutline):
        stroke = appearance.stroke
        color, opacity = _paint(
            stroke.paint, layer_key=layer_key, layer_materials=layer_materials
        )
        parts.extend(
            (
                f'stroke="{html.escape(color)}"',
                f'stroke-opacity="{_fmt(opacity if opacity_override is None else opacity_override, precision=precision)}"',
                f'stroke-width="{_fmt(_mm(stroke.width_nm), precision=precision)}"',
                f'stroke-linecap="{stroke.cap}"',
                f'stroke-linejoin="{stroke.join}"',
            )
        )
        if stroke.miter_limit is not UNSET:
            parts.append(
                f'stroke-miterlimit="{_fmt(float(stroke.miter_limit), precision=precision)}"'
            )
        dash = {
            "dashed": (4.0, 2.0),
            "dotted": (1.0, 2.0),
            "dash_dot": (4.0, 2.0, 1.0, 2.0),
        }.get(stroke.pattern)
        if dash:
            width = _mm(stroke.width_nm)
            parts.append(
                'stroke-dasharray="'
                + " ".join((_fmt(item * width, precision=precision) for item in dash))
                + '"'
            )
        if stroke.composite != "source_over":
            parts.append(f'data-gfx-stroke-composite="{stroke.composite}"')
        if stroke.placement != "center":
            parts.append(f'data-gfx-stroke-placement="{stroke.placement}"')
    else:
        parts.append('stroke="none"')
    return " ".join(parts)


def _dom_node_id(key: str, instance_path: tuple[str, ...]) -> str:
    if not instance_path:
        return key
    # Fixed-width code points and a nonhex separator preserve occurrence boundaries.
    return "ir2d-instance-" + "-".join(
        "".join(format(ord(character), "06x") for character in segment)
        for segment in (*instance_path, key)
    )


def _record_id(value: str, used_ids: set[str] | None) -> str:
    if used_ids is not None:
        if value in used_ids:
            raise ValueError(f"IR 2D SVG presentation ID collision: {value!r}")
        used_ids.add(value)
    return value


_DATA_ATTRIBUTE_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_.-]*")


def _extra_attributes(
    values: Mapping[str, str] | None,
    *,
    reserved: set[str] | None = None,
    allow_version: bool = False,
) -> list[str]:
    parts: list[str] = []
    for key, value in (values or {}).items():
        allowed = (allow_version and key == "version") or (
            key.startswith("data-")
            and len(key) > 5
            and _DATA_ATTRIBUTE_NAME.fullmatch(key) is not None
        )
        if not allowed or (reserved is not None and key in reserved):
            raise ValueError(f"IR 2D SVG cannot override attribute {key!r}")
        parts.append(f'{key}="{html.escape(value, quote=True)}"')
    return parts


def _svg_size_attributes(
    width: float,
    height: float,
    *,
    display_scale: float,
    size_unit: str,
    precision: int,
    include_view_box: bool,
) -> list[str]:
    parts = [
        'xmlns="http://www.w3.org/2000/svg"',
        f'width="{_fmt(width * display_scale, precision=precision)}{html.escape(size_unit)}"',
        f'height="{_fmt(height * display_scale, precision=precision)}{html.escape(size_unit)}"',
    ]
    if include_view_box:
        parts.append(
            f'viewBox="0 0 {_fmt(width, precision=precision)} {_fmt(height, precision=precision)}"'
        )
    return parts


def _document_metadata(
    payload: Mapping[str, object] | None,
    metadata_id: str | None,
    attributes: Mapping[str, str] | None,
    *,
    include_metadata: bool,
    used_ids: set[str] | None,
) -> str:
    if not include_metadata or payload is None:
        return ""
    if metadata_id is None:
        raise ValueError("metadata_payload requires metadata_id")
    parts = [f'id="{html.escape(_record_id(metadata_id, used_ids))}"']
    parts.extend(_extra_attributes(attributes, reserved={"data-element-key"}))
    text = json.dumps(dict(payload), sort_keys=True, separators=(",", ":"))
    return (
        "<metadata "
        + " ".join(parts)
        + ">"
        + html.escape(text, quote=False)
        + "</metadata>"
    )


def _annotation_scalar(value: str | float, *, precision: int) -> str:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError("annotation numeric presentation requires a scalar")
    if not math.isfinite(value) or value < 0:
        raise ValueError("annotation size must be finite and nonnegative")
    return _fmt(value, precision=precision)


def _annotation_text(value: str | float) -> str:
    if not isinstance(value, str):
        raise TypeError("annotation text presentation requires text")
    return value


def _annotation_metadata(key: str, value: str | float) -> str:
    text = _annotation_text(value)
    _extra_attributes(
        {key: text},
        reserved={
            "data-object-ref",
            "data-object-type",
            "data-ir-object-links",
            "data-element-key",
            "data-gfx-composite",
            "data-gfx-stroke-composite",
            "data-gfx-stroke-placement",
            "data-gfx-font-kind",
        },
    )
    return text
