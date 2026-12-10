"""
Write embedded board array records as Altium saves them.

`encode_embedded_board_array` builds one `EmbeddedBoards6/Data` record from a
`PcbEmbeddedBoardArraySpec` in Altium's key order and spelling;
`embedded_board_array_extent` gives the X1..Y2 rectangle Altium caches for
it. `AltiumPcbDoc.add_embedded_board_array` is the document-level entry.
"""

from __future__ import annotations

import struct
from collections.abc import Iterator, Sequence
from dataclasses import dataclass

from .altium_board import AltiumBoard, BoardOutlineVertex
from .altium_pcb_embedded_board import PcbEmbeddedBoardOriginMode
from .altium_pcb_layer_ref import PcbLayerFamily, PcbLayerLike, coerce_pcb_layer_ref
from .altium_pcb_text_codec import encode_pcb_record
from .altium_record_types import PcbLayer

_UNITS_PER_MIL = 10_000
_NUL = b"\x00"
# The header Altium saves before a layer hash's entries.
_LAYER_HASH_PREFIX = "SerializeLayerHash.Version=2,ClassName=TLayerToBoolean"


@dataclass(frozen=True, slots=True)
class PcbEmbeddedBoardArraySpec:
    """
    What one authored embedded board array record stores.

    Lengths are Altium internal units (1e-4 mil). `layer_token` is the
    record's LAYER text and `layer_v7_token` its LAYER_V7 text, saved only
    for a layer with no legacy number (Mechanical 17 and up).
    `untransmitted_layers` are V7 layer ids of child layers left out of the
    panel. A transmit flag is written only when False, as Altium saves it.
    """

    document_path: str
    x: int
    y: int
    rotation_degrees: float = 0.0
    mirror: bool = False
    rows: int = 1
    columns: int = 1
    row_pitch: int = 0
    column_pitch: int = 0
    origin_mode: int = PcbEmbeddedBoardOriginMode.BOTTOM_LEFT
    layer_token: str = "TOP"
    layer_v7_token: str | None = None
    untransmitted_layers: tuple[int, ...] = ()
    untransmitted_parameters: tuple[str, ...] = ()
    transmit_drill_table: bool = True
    transmit_board_shape: bool = True
    transmit_dimensions: bool = True
    transmit_layer_stack_table: bool = True
    title_font_name: str = "Arial Narrow"


def format_mil_length(units: int) -> str:
    """
    A length in internal units as Altium saves it: decimal mils, up to four
    decimals with trailing zeros dropped, then ``mil`` (``1133.8583mil``,
    ``1500mil``, ``0mil``).
    """
    whole, fraction = divmod(abs(int(units)), _UNITS_PER_MIL)
    text = f"{whole}.{fraction:04d}".rstrip("0").rstrip(".")
    return f"{'-' if units < 0 and text != '0' else ''}{text}mil"


def format_rotation_text(degrees: float) -> str:
    """
    A rotation as Altium saves it: a sign place (a space when positive), 15
    significant digits and a four-digit exponent
    (`` 2.70000000000000E+0002``).
    """
    value = float(degrees)
    mantissa, exponent = f"{abs(value):.14E}".split("E")
    power = int(exponent)
    sign = "-" if value < 0 else " "
    return f"{sign}{mantissa}E{'-' if power < 0 else '+'}{abs(power):04d}"


def format_transmit_layers(untransmitted_layers: Sequence[int]) -> str:
    """The TRANSMITLAYERS layer hash: each listed V7 layer id maps to 0."""
    entries = "".join(f",{int(layer)}=0" for layer in untransmitted_layers)
    return _LAYER_HASH_PREFIX + entries


from .altium_pcb_stream_helpers import format_bool_text as _bool_text


def embedded_board_array_extent(
    spec: PcbEmbeddedBoardArraySpec,
    child_points: Sequence[tuple[int, int]],
    anchor: tuple[int, int],
) -> tuple[int, int, int, int]:
    """
    The X1, Y1, X2, Y2 rectangle Altium caches for an array, internal units.

    It is the unrotated array: each copy's child outline points, less the
    anchor, plus the copy's step, reflected in X when mirrored, about X, Y.
    Altium's saved extents fit this on records whose child origin is not its
    outline lower-left.
    """
    xs: list[int] = []
    ys: list[int] = []
    for step_x, step_y in _array_steps(spec):
        for point_x, point_y in child_points:
            local_x = point_x - anchor[0] + step_x
            xs.append(spec.x + (-local_x if spec.mirror else local_x))
            ys.append(spec.y + point_y - anchor[1] + step_y)
    if not xs:
        return (spec.x, spec.y, spec.x, spec.y)
    return (min(xs), min(ys), max(xs), max(ys))


def _array_steps(spec: PcbEmbeddedBoardArraySpec) -> Iterator[tuple[int, int]]:
    for row in range(spec.rows):
        for column in range(spec.columns):
            yield (spec.column_pitch * column, spec.row_pitch * row)


def child_outline_points(board: AltiumBoard) -> tuple[tuple[int, int], ...]:
    """
    The child board outline's extreme points in internal units: every vertex
    and, on an arc segment, each axis point the arc passes through.
    """
    outline = board.outline
    if outline is None:
        return ()
    points: list[tuple[int, int]] = []
    for vertex in outline.vertices:
        points.append((_units(vertex.x_mils), _units(vertex.y_mils)))
        if vertex.is_arc:
            points.extend(_arc_axis_points(vertex))
    return tuple(points)


def _units(mils: float) -> int:
    return round(mils * _UNITS_PER_MIL)


def _arc_axis_points(vertex: BoardOutlineVertex) -> Iterator[tuple[int, int]]:
    # An outline arc runs counterclockwise from its start angle to its end
    # angle, as Board6 stores it (SAn, EAn); equal angles are a full circle.
    if vertex.start_angle_deg is None or vertex.end_angle_deg is None:
        return
    begin = vertex.start_angle_deg
    span = (vertex.end_angle_deg - begin) % 360.0 or 360.0
    center_x, center_y = _units(vertex.center_x_mils), _units(vertex.center_y_mils)
    radius = _units(abs(vertex.radius_mils))
    for quadrant, (dx, dy) in enumerate(((1, 0), (0, 1), (-1, 0), (0, -1))):
        if (90.0 * quadrant - begin) % 360.0 <= span:
            yield (center_x + dx * radius, center_y + dy * radius)


def child_anchor(
    board: AltiumBoard, origin_mode: int, points: Sequence[tuple[int, int]]
) -> tuple[int, int]:
    """
    The child point that lands on X, Y: the Board6 origin for mode 0, else the
    lower-left of the outline's bounding rectangle (Altium's board repeat offset).
    """
    if origin_mode == PcbEmbeddedBoardOriginMode.BOARD_ORIGIN or not points:
        return (
            round(board.origin_x * _UNITS_PER_MIL),
            round(board.origin_y * _UNITS_PER_MIL),
        )
    return (min(x for x, _ in points), min(y for _, y in points))


def embedded_board_array_fields(
    spec: PcbEmbeddedBoardArraySpec,
    cached_extent: tuple[int, int, int, int],
) -> dict[str, str]:
    """The record's fields in the order Altium saves them."""
    fields = {
        "SELECTION": "FALSE",
        "LAYER": spec.layer_token,
        "LOCKED": "FALSE",
        "POLYGONOUTLINE": "FALSE",
        "USERROUTED": "TRUE",
        "KEEPOUT": "FALSE",
        "UNIONINDEX": "0",
    }
    if spec.layer_v7_token is not None:
        fields["LAYER_V7"] = spec.layer_v7_token
    for key, value in zip(("X1", "Y1", "X2", "Y2"), cached_extent):
        fields[key] = format_mil_length(value)
    fields["ROTATION"] = format_rotation_text(spec.rotation_degrees)
    fields.update(_viewport_fields(spec))
    fields.update(_transmit_fields(spec))
    fields.update(_placement_fields(spec))
    return fields


def _viewport_fields(spec: PcbEmbeddedBoardArraySpec) -> dict[str, str]:
    # The viewport properties every saved record carries, with an array's
    # values (the vendor-saved WiFi panel record).
    return {
        "ISVIEWPORT": "FALSE",
        "VIEWPORTX1": "0mil",
        "VIEWPORTY1": "0mil",
        "VIEWPORTX2": "1000mil",
        "VIEWPORTY2": "1000mil",
        "VIEWPORTSCALE": "1.000",
        "VIEWPORTVISIBLE": "TRUE",
        "VIEWPORTTITLE": "Title",
        "FONTNAME": spec.title_font_name,
        "FONTSIZE": "500000",
        "FONTCOLOR": "16777215",
        "VISIBLELAYERS": (
            "Signal.All~0_Mechanical.All~0_Internal.All~0_Standard.All~0_Dielectric.All~0"
        ),
    }


def _transmit_fields(spec: PcbEmbeddedBoardArraySpec) -> dict[str, str]:
    # Altium saves each FALSE flag, in this order, after VISIBLELAYERS and
    # before TRANSMITLAYERS, and drops TRUE ones (an authored record opened and
    # saved again by Altium Designer).
    fields: dict[str, str] = {}
    flags = (
        ("TRANSMITDRILLTABLE", spec.transmit_drill_table),
        ("TRANSMITLAYERSTACKTABLE", spec.transmit_layer_stack_table),
        ("TRANSMITDIMENSIONS", spec.transmit_dimensions),
        ("TRANSMITBOARDSHAPE", spec.transmit_board_shape),
    )
    for key, value in flags:
        if not value:
            fields[key] = _bool_text(value)
    if spec.untransmitted_layers:
        fields["TRANSMITLAYERS"] = format_transmit_layers(spec.untransmitted_layers)
    untransmitted_parameters = tuple(
        cleaned
        for raw in spec.untransmitted_parameters
        if (cleaned := str(raw).strip(" \t\r\n").lstrip("."))
    )
    if untransmitted_parameters:
        fields["TRANSMITPARAMETERS"] = ",".join(untransmitted_parameters)
    return fields


def _placement_fields(spec: PcbEmbeddedBoardArraySpec) -> dict[str, str]:
    return {
        "DOCUMENTPATH": spec.document_path,
        "X": format_mil_length(spec.x),
        "Y": format_mil_length(spec.y),
        "ROWSPACING": format_mil_length(spec.row_pitch),
        "COLSPACING": format_mil_length(spec.column_pitch),
        "ROWCOUNT": str(int(spec.rows)),
        "COLCOUNT": str(int(spec.columns)),
        "MIRROR": _bool_text(spec.mirror),
        "ORIGINMODE": str(int(spec.origin_mode)),
    }


def encode_embedded_board_array(
    spec: PcbEmbeddedBoardArraySpec,
    cached_extent: tuple[int, int, int, int],
) -> bytes:
    """
    One record payload as Altium saves it, NUL-terminated. A path with
    characters outside CP1252 gets the UNICODE marker and sideband the PCB
    text codec writes.
    """
    return encode_pcb_record(embedded_board_array_fields(spec, cached_extent)) + _NUL


def embedded_board_array_payload(
    spec: PcbEmbeddedBoardArraySpec, child_board: AltiumBoard | None
) -> bytes:
    """
    The record payload for an array of `child_board`, its X1..Y2 cache taken
    from the child outline. Without a child board the cache is X, Y.
    """
    points = child_outline_points(child_board) if child_board is not None else ()
    anchor = (
        child_anchor(child_board, int(spec.origin_mode), points)
        if child_board is not None
        else (0, 0)
    )
    extent = embedded_board_array_extent(spec, points, anchor)
    return encode_embedded_board_array(spec, extent)


def placement_layer_tokens(layer: PcbLayerLike) -> tuple[str, str | None]:
    """
    LAYER and LAYER_V7 text for a placement layer. A layer with a legacy
    number saves its legacy name alone; Mechanical 17 and up save
    ``MECHANICAL16`` with the V7 token beside it, as Altium saves them.
    """
    ref = coerce_pcb_layer_ref(layer)
    if ref.legacy_layer is not None:
        return ref.legacy_layer.to_json_name(), None
    if ref.family == PcbLayerFamily.MECHANICAL:
        return PcbLayer.MECHANICAL_16.to_json_name(), ref.token
    raise ValueError(f"Embedded boards are placed on a legacy layer; got {ref.token}")


def v7_layer_ids(layers: Sequence[PcbLayerLike]) -> tuple[int, ...]:
    """The V7 saved layer id of each layer, as TRANSMITLAYERS lists them."""
    ids: list[int] = []
    for layer in layers:
        ref = coerce_pcb_layer_ref(layer)
        if ref.v7_saved_layer_id is None:
            raise ValueError(f"Layer {ref.token} has no V7 saved layer id")
        ids.append(ref.v7_saved_layer_id)
    return tuple(ids)


def frame_embedded_boards6(payloads: Sequence[bytes]) -> tuple[bytes, bytes]:
    """The EmbeddedBoards6 Header (record count) and Data streams."""
    data = b"".join(struct.pack("<I", len(payload)) + payload for payload in payloads)
    return struct.pack("<I", len(payloads)), data


__all__ = (
    "PcbEmbeddedBoardArraySpec",
    "child_anchor",
    "child_outline_points",
    "embedded_board_array_extent",
    "embedded_board_array_fields",
    "embedded_board_array_payload",
    "encode_embedded_board_array",
    "format_mil_length",
    "format_rotation_text",
    "format_transmit_layers",
    "frame_embedded_boards6",
    "placement_layer_tokens",
    "v7_layer_ids",
)
