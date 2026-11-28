"""
Altium BoardRegion record model for BoardRegions/Data.

BoardRegions/Data reuses the binary REGION record format, but its property payload
encodes rigid-flex board-region semantics such as substack linkage and bend lines.
"""

from __future__ import annotations

from dataclasses import dataclass
import math
import re

from .altium_pcb_bend_line_frame import (
    BendLinePoints,
    bend_line_anchor,
    bend_line_from_board,
    bend_line_to_board,
)
from .altium_pcb_property_helpers import clean_pcb_property_text as _clean_text
from .altium_pcb_property_helpers import parse_pcb_int_token
from .altium_record_pcb__region import AltiumPcbRegion

_ALTIUM_COORDS_PER_MIL = 10000.0


@dataclass
class AltiumPcbBendingLine:
    """
    Typed board-region bend-line payload from BENDINGLINE{N}=... properties.

    `x1`/`y1`/`x2`/`y2` are the saved values, relative to the owning region's
    bend-line anchor; `AltiumPcbBoardRegion.bending_line_points` gives the
    board coordinates.
    """

    angle_deg: float | None = None
    radius_raw: int | None = None
    fold_index: int | None = None
    x1: int | None = None
    y1: int | None = None
    x2: int | None = None
    y2: int | None = None
    raw_value: str = ""

    @property
    def radius_mils(self) -> float | None:
        """
        Bend radius in mils.

        `radius_raw` is the exact Altium internal coordinate value stored in
        `BENDINGLINE{N}`. Use this property for authored scripts and UI-facing
        code; keep `radius_raw` for native format diagnostics and exact
        round-trip comparisons.
        """
        if self.radius_raw is None:
            return None
        return float(self.radius_raw) / _ALTIUM_COORDS_PER_MIL

    @radius_mils.setter
    def radius_mils(self, value: float | int | None) -> None:
        if value is None:
            self.radius_raw = None
            return
        self.radius_raw = int(round(float(value) * _ALTIUM_COORDS_PER_MIL))

    @classmethod
    def from_property_value(cls, raw_value: object) -> "AltiumPcbBendingLine":
        text = _clean_text(raw_value)
        tokens = [token.strip() for token in text.split(";")]

        def _parse_float(token: str) -> float | None:
            if not token:
                return None
            try:
                parsed = float(token)
            except (TypeError, ValueError):
                return None
            return parsed if math.isfinite(parsed) else None

        def _parse_int(token: str) -> int | None:
            if not token:
                return None
            try:
                return int(float(token))
            except (TypeError, ValueError, OverflowError):
                return None

        return cls(
            angle_deg=_parse_float(tokens[0]) if len(tokens) >= 1 else None,
            radius_raw=_parse_int(tokens[1]) if len(tokens) >= 2 else None,
            fold_index=_parse_int(tokens[2]) if len(tokens) >= 3 else None,
            x1=_parse_int(tokens[3]) if len(tokens) >= 4 else None,
            y1=_parse_int(tokens[4]) if len(tokens) >= 5 else None,
            x2=_parse_int(tokens[5]) if len(tokens) >= 6 else None,
            y2=_parse_int(tokens[6]) if len(tokens) >= 7 else None,
            raw_value=text,
        )

    def to_property_value(self) -> str:
        if self.raw_value and self._matches_raw_value():
            return self.raw_value
        tokens = [
            self._format_float(self.angle_deg),
            self._format_int(self.radius_raw),
            self._format_int(self.fold_index),
            self._format_int(self.x1),
            self._format_int(self.y1),
            self._format_int(self.x2),
            self._format_int(self.y2),
        ]
        return ";".join(tokens)

    def _matches_raw_value(self) -> bool:
        reparsed = self.from_property_value(self.raw_value)
        return (
            reparsed.angle_deg == self.angle_deg
            and reparsed.radius_raw == self.radius_raw
            and reparsed.fold_index == self.fold_index
            and reparsed.x1 == self.x1
            and reparsed.y1 == self.y1
            and reparsed.x2 == self.x2
            and reparsed.y2 == self.y2
        )

    @staticmethod
    def _format_float(value: float | None) -> str:
        if value is None:
            return ""
        return format(float(value), "g")

    @staticmethod
    def _format_int(value: int | None) -> str:
        if value is None:
            return ""
        return str(int(value))


class AltiumPcbBoardRegion(AltiumPcbRegion):
    """
    Typed BoardRegion wrapper over the binary REGION record format.
    """

    def __init__(self) -> None:
        super().__init__()
        self._properties_emit_trailing_null = True
        self._properties_include_keepout_restrictions = False
        self._emit_extended_outline_tail = True
        self.object_kind: str = "BoardRegion"
        self.name: str = ""
        self.layerstack_id: str = ""
        self.bending_line_count: int = 0
        self.bending_lines: list[AltiumPcbBendingLine] = []
        self.locked_3d: bool = False
        self.cavity_height: int | str = ""
        self.v7_layer: str = ""
        self.layer_token: str = ""
        self.arc_resolution: str = ""
        self._typed_signature_at_parse: tuple | None = None

    def parse_from_binary(self, data: bytes, offset: int = 0) -> int:
        consumed = super().parse_from_binary(data, offset)
        self._load_typed_fields_from_properties()
        self._typed_signature_at_parse = self._typed_signature()
        # Parent parsing seals the provisional typed defaults. Preserve raw
        # passthrough against the fully loaded BoardRegion state instead.
        self._raw_binary_signature = self._state_signature()
        return consumed

    def _state_signature(self) -> tuple[object, ...]:
        return super()._state_signature(), self._typed_signature()

    def serialize_to_binary(self) -> bytes:
        if self._typed_signature_at_parse != self._typed_signature():
            self._sync_typed_fields_to_properties()
        return super().serialize_to_binary()

    @property
    def bending_line_anchor(self) -> tuple[int, int] | None:
        """
        The low corner of the outline's bounding rectangle, in internal units.

        Saved bend-line endpoints are relative to it; None for a region with
        no outline.
        """
        return bend_line_anchor(self._outline_points())

    def bending_line_points(self, line: AltiumPcbBendingLine) -> BendLinePoints | None:
        """
        A bend line's endpoints in board internal units.

        None when the line lacks an endpoint coordinate or the region has no
        outline.
        """
        x1, y1, x2, y2 = line.x1, line.y1, line.x2, line.y2
        anchor = self.bending_line_anchor
        if anchor is None or x1 is None or y1 is None or x2 is None or y2 is None:
            return None
        return bend_line_to_board((x1, y1, x2, y2), anchor)

    def set_bending_line_points(
        self,
        line: AltiumPcbBendingLine,
        points: BendLinePoints,
    ) -> None:
        """
        Set a bend line from board internal-unit endpoints.

        The line is fitted to the region outline and saved relative to its
        anchor, as Altium saves it. Set the outline first.
        """
        saved = bend_line_from_board(points, self._outline_points())
        if saved is None:
            raise ValueError("a bend line needs the region outline to be set first")
        line.x1, line.y1, line.x2, line.y2 = saved

    @property
    def custom_coverlays(self) -> bool:
        """
        Whether the user edited this region's coverlay outlines.

        `CUSTOMCOVERLAYS`; absent is the default, False (the Layer Stack
        Interchange notes, "Coverlay Outlines").
        """
        value = (self.properties or {}).get("CUSTOMCOVERLAYS", "")
        return _clean_text(str(value or "")).upper() == "TRUE"

    @custom_coverlays.setter
    def custom_coverlays(self, value: bool) -> None:
        """Set or clear `CUSTOMCOVERLAYS`; a cleared flag saves no key."""
        properties = dict(self.properties or {})
        properties.pop("CUSTOMCOVERLAYS", None)
        if value:
            properties["CUSTOMCOVERLAYS"] = "TRUE"
        self.properties = _with_custom_coverlays_before_layerstack(properties)

    def _outline_points(self) -> list[tuple[float, float]]:
        return [(vertex.x_raw, vertex.y_raw) for vertex in self.outline_vertices]

    def _load_typed_fields_from_properties(self) -> None:
        props = self.properties or {}
        self.object_kind = _clean_text(
            props.get("OBJECTKIND", "BoardRegion") or "BoardRegion"
        )
        self.name = _clean_text(props.get("NAME", "") or "")
        self.layerstack_id = _clean_text(props.get("LAYERSTACKID", "") or "")
        self.locked_3d = (
            _clean_text(props.get("LOCKED3D", "FALSE") or "").upper() == "TRUE"
        )
        self.cavity_height = _clean_text(props.get("CAVITYHEIGHT", "") or "")
        self.v7_layer = _clean_text(props.get("V7_LAYER", "") or "")
        self.layer_token = _clean_text(props.get("LAYER", "") or "")
        self.arc_resolution = _clean_text(props.get("ARCRESOLUTION", "") or "")

        indexed_lines: list[tuple[int, AltiumPcbBendingLine]] = []
        for key, raw_value in props.items():
            match = re.match(
                r"^BENDINGLINE(\d+)$", str(key or "").strip(), re.IGNORECASE
            )
            if match is None:
                continue
            indexed_lines.append(
                (
                    int(match.group(1)),
                    AltiumPcbBendingLine.from_property_value(raw_value),
                )
            )
        indexed_lines.sort(key=lambda item: item[0])
        self.bending_lines = [item for _, item in indexed_lines]
        # A count that is not a number reads as the lines present; no
        # evidence Altium drops the board region for it.
        count = parse_pcb_int_token(props.get("BENDINGLINECOUNT", ""))
        self.bending_line_count = len(self.bending_lines) if count is None else count

    def _sync_typed_fields_to_properties(self) -> None:
        props = {str(key): str(value) for key, value in (self.properties or {}).items()}
        props["OBJECTKIND"] = self.object_kind or "BoardRegion"
        props["NAME"] = self.name
        props["LAYERSTACKID"] = self.layerstack_id
        props["LOCKED3D"] = "TRUE" if self.locked_3d else "FALSE"
        props["CAVITYHEIGHT"] = str(self.cavity_height)
        props["V7_LAYER"] = self.v7_layer
        props["LAYER"] = self.layer_token
        if self.arc_resolution:
            props["ARCRESOLUTION"] = self.arc_resolution
        else:
            props.pop("ARCRESOLUTION", None)

        for key in list(props):
            if re.match(r"^BENDINGLINE\d+$", key, re.IGNORECASE):
                props.pop(key, None)

        bend_lines = list(self.bending_lines or [])
        props["BENDINGLINECOUNT"] = str(
            self.bending_line_count if self.bending_line_count else len(bend_lines)
        )
        for index, bend_line in enumerate(bend_lines):
            props[f"BENDINGLINE{index}"] = bend_line.to_property_value()

        self.properties = _with_custom_coverlays_before_layerstack(props)

    def _typed_signature(self) -> tuple:
        return (
            self.object_kind,
            self.name,
            self.layerstack_id,
            self.bending_line_count,
            tuple(
                (
                    line.angle_deg,
                    line.radius_raw,
                    line.fold_index,
                    line.x1,
                    line.y1,
                    line.x2,
                    line.y2,
                    line.raw_value,
                )
                for line in self.bending_lines
            ),
            self.locked_3d,
            self.cavity_height,
            self.v7_layer,
            self.layer_token,
            self.arc_resolution,
        )


def _with_custom_coverlays_before_layerstack(
    props: dict[str, str],
) -> dict[str, str]:
    if "CUSTOMCOVERLAYS" not in props or "LAYERSTACKID" not in props:
        return props
    reordered: dict[str, str] = {}
    custom_value = props["CUSTOMCOVERLAYS"]
    for key, value in props.items():
        if key == "CUSTOMCOVERLAYS":
            continue
        if key == "LAYERSTACKID":
            reordered["CUSTOMCOVERLAYS"] = custom_value
        reordered[key] = value
    return reordered
