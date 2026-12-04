"""Typed Dimensions6 authoring matching Altium's saved record layout."""

from __future__ import annotations

import math
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from enum import IntEnum

from .altium_api_markers import public_api
from .altium_pcb_layer_ref import PcbLayerLike
from .altium_pcb_pad_authoring import mil_to_internal_units
from .altium_pcb_region_outline import (
    format_region_angle_token,
    format_region_mil_token,
)
from .altium_pcb_text_codec import encode_pcb_code_unit_list, encode_pcb_record
from .altium_record_types import PcbLayer

__all__ = [
    "PcbDimensionKind",
    "PcbDimensionReferenceSpec",
    "PcbDimensionSpec",
    "encode_authored_dimension",
]

_DIMENSION_OBJECT_ID = 13
_PLAIN_COPY_SPACE = "\u00ff"

_TEXT_POSITION_TOKENS = {
    "auto": "Auto",
    "center": "Center",
    "top": "Top",
    "bottom": "Bottom",
    "right": "Right",
    "left": "Left",
    "insideright": "InsideRight",
    "insideleft": "InsideLeft",
    "unidirectional": "UniDirectional",
    "manual": "Manual",
}

_UNIT_TOKENS = {
    "mils": "Mils",
    "inches": "Inches",
    "millimeters": "Millimeters",
    "centimeters": "Centimeters",
    "degrees": "Degrees",
    "radians": "Radians",
    "automatic": "AutomaticUnit",
    "automaticunit": "AutomaticUnit",
}

_ARROW_POSITION_TOKENS = {
    "inside": "Inside",
    "outside": "Outside",
}


@public_api
class PcbDimensionKind(IntEnum):
    """Altium Dimensions6 kind values."""

    LINEAR = 1
    ANGULAR = 2
    RADIAL = 3
    LEADER = 4
    DATUM = 5
    BASELINE = 6
    CENTER = 7
    LINEAR_DIAMETER = 9
    RADIAL_DIAMETER = 10


_KIND_ALIASES = {
    "linear": PcbDimensionKind.LINEAR,
    "angular": PcbDimensionKind.ANGULAR,
    "radial": PcbDimensionKind.RADIAL,
    "leader": PcbDimensionKind.LEADER,
    "datum": PcbDimensionKind.DATUM,
    "baseline": PcbDimensionKind.BASELINE,
    "center": PcbDimensionKind.CENTER,
    "linear_diameter": PcbDimensionKind.LINEAR_DIAMETER,
    "linear-diameter": PcbDimensionKind.LINEAR_DIAMETER,
    "radial_diameter": PcbDimensionKind.RADIAL_DIAMETER,
    "radial-diameter": PcbDimensionKind.RADIAL_DIAMETER,
}


@public_api
@dataclass(frozen=True)
class PcbDimensionReferenceSpec:
    """One `REFERENCE{N}*` entry on an authored dimension."""

    point_mils: tuple[float, float]
    anchor: int = -1
    target: object | None = None
    object_id: int | None = None
    object_string: str | None = None
    primitive_index: int | None = None


@public_api
@dataclass(frozen=True)
class PcbDimensionSpec:
    """Typed dimension specification for `PcbDocBuilder.add_dimension`."""

    kind: PcbDimensionKind | int | str
    layer: PcbLayerLike = PcbLayer.TOP
    start_mils: tuple[float, float] | None = None
    end_mils: tuple[float, float] | None = None
    angle_degrees: float | None = None
    text_position_mils: tuple[float, float] | None = None
    text_angle_degrees: float = 0.0
    text_mirrored: bool = False
    height_mils: float | None = None
    line_width_mils: float | None = None
    text_height_mils: float | None = None
    text_width_mils: float | None = None
    text_line_width_mils: float | None = None
    text_gap_mils: float | None = None
    arrow_size_mils: float | None = None
    arrow_line_width_mils: float | None = None
    arrow_length_mils: float | None = None
    extension_offset_mils: float | None = None
    extension_line_width_mils: float | None = None
    extension_pick_gap_mils: float | None = None
    unit_style: str | None = None
    text_position_mode: str | None = None
    text_format: str | None = None
    unit: str | None = None
    text_precision: int | None = None
    prefix: str = ""
    suffix: str = ""
    text_value: float | None = None
    arrow_position: str | None = None
    references: Sequence[PcbDimensionReferenceSpec] = ()
    use_true_type: bool | None = None
    bold: bool | None = None
    italic: bool | None = None
    font_name: str | None = None

    def with_target(self, reference: int, target: object) -> PcbDimensionSpec:
        """Bind reference `reference` to a live board record or `'board_outline'`."""
        refs = list(self.references)
        idx = int(reference)
        if not 0 <= idx < len(refs):
            raise ValueError(f"the dimension has no reference {idx}")
        refs[idx] = replace(
            refs[idx],
            target=target,
            object_id=None,
            object_string=None,
            primitive_index=None,
        )
        return replace(self, references=tuple(refs))


def _coerce_kind(kind: PcbDimensionKind | int | str) -> int:
    if isinstance(kind, str):
        key = kind.strip().lower().replace(" ", "_")
        if key in _KIND_ALIASES:
            return int(_KIND_ALIASES[key])
        try:
            value = int(key)
        except ValueError as exc:
            raise ValueError(f"unknown dimension kind {kind!r}") from exc
    else:
        value = int(kind)
    if not 1 <= value <= 255:
        raise ValueError("a dimension record names a kind from 1 to 255")
    return value


def _flag(value: bool) -> str:
    return "TRUE" if value else "FALSE"


def _finite_token(value: float, label: str) -> str:
    numeric = float(value)
    if not math.isfinite(numeric):
        raise ValueError(f"a dimension {label} must be finite")
    return format_region_angle_token(numeric)


def _mil_token(value_mils: float) -> str:
    return format_region_mil_token(mil_to_internal_units(value_mils))


def _normalize_token(value: str, table: dict[str, str], label: str) -> str:
    key = value.strip().lower().replace("_", "").replace("-", "").replace(" ", "")
    resolved = table.get(key)
    if resolved is None:
        raise ValueError(f"unknown dimension {label} {value!r}")
    return resolved


def _append_mils(
    fields: list[tuple[str, str]],
    pairs: Sequence[tuple[str, float | None]],
) -> None:
    for key, value in pairs:
        if value is not None:
            fields.append((key, _mil_token(value)))


def _append_header(
    fields: list[tuple[str, str]], *, layer_token: str, kind: int, index: int
) -> None:
    fields.extend(
        (
            ("SELECTION", "FALSE"),
            ("LAYER", layer_token),
            ("LOCKED", "FALSE"),
            ("POLYGONOUTLINE", "FALSE"),
            ("USERROUTED", "TRUE"),
            ("KEEPOUT", "FALSE"),
            ("UNIONINDEX", "0"),
            ("PRIMITIVELOCK", "TRUE"),
            ("DIMENSIONLAYER", layer_token),
            ("DIMENSIONLOCKED", "FALSE"),
            ("OBJECTID", str(_DIMENSION_OBJECT_ID)),
            ("DIMENSIONKIND", str(kind)),
            ("DRCERROR", "FALSE"),
            ("VINDEXFORSAVE", str(int(index))),
        )
    )


def _append_measure_fields(
    fields: list[tuple[str, str]], spec: PcbDimensionSpec
) -> None:
    for keys, point in ((("X1", "Y1"), spec.start_mils), (("X2", "Y2"), spec.end_mils)):
        if point is not None:
            fields.append((keys[0], _mil_token(point[0])))
            fields.append((keys[1], _mil_token(point[1])))
    _append_mils(
        fields,
        (
            ("HEIGHT", spec.height_mils),
            ("LINEWIDTH", spec.line_width_mils),
            ("TEXTHEIGHT", spec.text_height_mils),
            ("TEXTWIDTH", spec.text_width_mils),
        ),
    )
    if spec.unit_style is not None:
        fields.append(("STYLE", str(spec.unit_style)))
    _append_mils(fields, (("TEXTLINEWIDTH", spec.text_line_width_mils),))
    if spec.text_position_mode is not None:
        token = _normalize_token(
            spec.text_position_mode, _TEXT_POSITION_TOKENS, "text position"
        )
        fields.append(("TEXTPOSITION", token))
    _append_mils(fields, (("TEXTGAP", spec.text_gap_mils),))
    if spec.text_format is not None:
        fields.append(("TEXTFORMAT", str(spec.text_format)))
    if spec.unit is not None:
        token = _normalize_token(spec.unit, _UNIT_TOKENS, "unit")
        fields.append(("TEXTDIMENSIONUNIT", token))
    if spec.text_precision is not None:
        fields.append(("TEXTPRECISION", str(int(spec.text_precision))))


def _append_label_fields(fields: list[tuple[str, str]], spec: PcbDimensionSpec) -> None:
    prefix = str(spec.prefix)
    suffix = str(spec.suffix)
    fields.append(("TEXTPREFIX", prefix.replace(" ", _PLAIN_COPY_SPACE)))
    fields.append(("TEXTSUFFIX", suffix.replace(" ", _PLAIN_COPY_SPACE)))
    fields.append(("TEXTPREFIXUNIV", encode_pcb_code_unit_list(prefix)))
    fields.append(("TEXTSUFFIXUNIV", encode_pcb_code_unit_list(suffix)))
    if spec.text_value is not None:
        fields.append(("TEXTVALUE", _finite_token(spec.text_value, "text value")))
    _append_mils(
        fields,
        (
            ("ARROWSIZE", spec.arrow_size_mils),
            ("ARROWLINEWIDTH", spec.arrow_line_width_mils),
            ("ARROWLENGTH", spec.arrow_length_mils),
        ),
    )
    if spec.arrow_position is not None:
        token = _normalize_token(
            spec.arrow_position, _ARROW_POSITION_TOKENS, "arrow position"
        )
        fields.append(("ARROWPOSITION", token))
    _append_mils(
        fields,
        (
            ("EXTENSIONOFFSET", spec.extension_offset_mils),
            ("EXTENSIONLINEWIDTH", spec.extension_line_width_mils),
            ("EXTENSIONPICKGAP", spec.extension_pick_gap_mils),
        ),
    )


def _resolve_reference_identity(
    reference: PcbDimensionReferenceSpec,
    resolve_target: Callable[[object], tuple[int, str, int]],
) -> tuple[int, str, int]:
    if reference.target is not None:
        return resolve_target(reference.target)
    if (
        reference.object_id is not None
        or reference.object_string is not None
        or reference.primitive_index is not None
    ):
        return (
            -1 if reference.object_id is None else int(reference.object_id),
            "NoObject"
            if reference.object_string is None
            else str(reference.object_string),
            -1 if reference.primitive_index is None else int(reference.primitive_index),
        )
    return (-1, "NoObject", -1)


def _append_references_and_text(
    fields: list[tuple[str, str]],
    spec: PcbDimensionSpec,
    resolve_target: Callable[[object], tuple[int, str, int]],
) -> None:
    if spec.references:
        fields.append(("REFERENCES_COUNT", str(len(spec.references))))
    for ref_index, reference in enumerate(spec.references):
        object_id, object_string, prim_index = _resolve_reference_identity(
            reference, resolve_target
        )
        fields.extend(
            (
                (f"REFERENCE{ref_index}PRIM", str(prim_index)),
                (f"REFERENCE{ref_index}OBJECTID", str(object_id)),
                (f"REFERENCE{ref_index}OBJECTSTRING", object_string),
                (f"REFERENCE{ref_index}POINTX", _mil_token(reference.point_mils[0])),
                (f"REFERENCE{ref_index}POINTY", _mil_token(reference.point_mils[1])),
                (f"REFERENCE{ref_index}ANCHOR", str(int(reference.anchor))),
            )
        )
    if spec.text_position_mils is not None:
        fields.extend(
            (
                ("TEXT1X", _mil_token(spec.text_position_mils[0])),
                ("TEXT1Y", _mil_token(spec.text_position_mils[1])),
                ("TEXT1ANGLE", _finite_token(spec.text_angle_degrees, "text angle")),
                ("TEXT1MIRROR", _flag(bool(spec.text_mirrored))),
            )
        )
    for key, flag_value in (
        ("USETTFONTS", spec.use_true_type),
        ("BOLD", spec.bold),
        ("ITALIC", spec.italic),
    ):
        if flag_value is not None:
            fields.append((key, _flag(bool(flag_value))))
    if spec.font_name is not None:
        fields.append(("FONTNAME", str(spec.font_name)))
    if spec.angle_degrees is not None:
        fields.append(("ANGLE", _finite_token(spec.angle_degrees, "angle")))


def encode_authored_dimension(
    spec: PcbDimensionSpec,
    *,
    index: int,
    layer_token: str,
    resolve_target: Callable[[object], tuple[int, str, int]],
) -> tuple[int, bytes]:
    """Encode `spec` into `(record_type, nul_terminated_payload)`."""
    kind = _coerce_kind(spec.kind)
    fields: list[tuple[str, str]] = []
    _append_header(fields, layer_token=layer_token, kind=kind, index=index)
    _append_measure_fields(fields, spec)
    _append_label_fields(fields, spec)
    _append_references_and_text(fields, spec, resolve_target)
    for key, value in fields:
        if "|" in value or "\x00" in value or "|" in key or "=" in key or "\x00" in key:
            raise ValueError(f"dimension field {key} holds a record separator")
    payload = encode_pcb_record(dict(fields)) + b"\x00"
    return kind, payload
