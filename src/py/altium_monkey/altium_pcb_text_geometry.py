"""Source-owned PCB text realization, independent of manufacturing writers.

The bounded cursor/textbox policy preserves the established fresh-import text
geometry. Returned results are the existing stroke/polygon result types and
retain the renderer's actual font-byte identity.
"""

from __future__ import annotations

import copy
import math
import re
from collections.abc import Callable, Mapping
from typing import Any, TypeAlias

from .altium_record_types import PCB_UNLINKED_INDEX
from .altium_arithmetic import round_half_away
from .altium_api_markers import public_api
from .altium_embedded_font_helpers import (
    _EmbeddedFontResolver,
    _embedded_font_resolver_for_pcbdoc,
)
from .altium_pcb_enums import PcbLayer
from .altium_pcbdoc import AltiumPcbDoc
from .altium_record_pcb__text import AltiumPcbText
from .altium_pcb_special_strings import (
    normalize_project_parameters,
    substitute_pcb_special_strings,
)
from .altium_text_to_polygon import (
    BarcodeRenderer,
    StrokeTextRenderer,
    StrokeTextResult,
    TextPolygonResult,
    TrueTypeTextRenderer,
    _COPPER_SANS_SERIF_STROKE_ADVANCE_ADJUSTMENTS,
    canonicalize_stroke_font_type,
    render_pcb_text,
)

_UNITS_PER_MIL = 10000.0
_MIL_TO_MM = 0.0254
_COPPER_LAYER_IDS = frozenset(range(1, 33)) | {PcbLayer.MULTI_LAYER.value}


# Renders a Text record as its caller draws it: its fonts, GDI layout and
# stroke advances.
PcbTextRender: TypeAlias = Callable[
    [AltiumPcbText], "StrokeTextResult | TextPolygonResult | None"
]

# The point each rectangle justification (1 to 9, left-top to right-bottom)
# names on a box, in half widths across and half heights up.
_JUSTIFICATION_HALVES: Mapping[int, tuple[int, int]] = {
    1: (0, 2),
    2: (0, 1),
    3: (0, 0),
    4: (1, 2),
    5: (1, 1),
    6: (1, 0),
    7: (2, 2),
    8: (2, 1),
    9: (2, 0),
}
_UNITS_PER_MM = 10000.0 / 0.0254
# A record with no snap point stores INT32_MIN.
_SNAP_UNSET = -2147483648


def pcb_single_line_text_box_units(
    text_record: AltiumPcbText, render: PcbTextRender
) -> tuple[float, float, float, float] | None:
    """
    Altium's text box of a single-line Text, in internal units.

        Returns (left, bottom, width, height) relative to X/Y, unrotated and
        unmirrored: the ink of the Text as ``render`` draws it at the origin,
        each space spanning its advance (a stroke space measured as "E"),
        grown by the whole stroke width about the centrelines for stroke
        Text, then by the margin on every side unless the Text is inverted
        (an inverted Text's knockout already holds its margin or its own
        rectangle). The Rust
        `altium_monkey_text::pcb_text::pcb_single_line_text_box` measures the
        same box. None when the Text draws no ink.
    """
    local = copy.copy(text_record)
    local.x = 0
    local.y = 0
    local.rotation = 0.0
    local.is_mirrored = False
    if local.font_type == 0:
        # Altium's measure draws each space as "E"'s strokes into the box
        # without inking them.
        local.text_content = (local.text_content or "").replace(" ", "E")
    elif local.font_type == 1 and not local.is_inverted:
        # TextBoundingRectangle spans each space from its pen to its pen plus
        # its advance, leading and trailing spaces included,
        # as an inverted Text's knockout with no margin does.
        local.is_inverted = True
        local.margin_border_width = 0
        local.use_inverted_rectangle = False
    if not local.use_inverted_rectangle:
        local.textbox_rect_width = 0
        local.textbox_rect_height = 0
    rendered = render(local)
    if rendered is None:
        return None
    xs: list[float] = []
    ys: list[float] = []
    grow_mm = 0.0
    if isinstance(rendered, StrokeTextResult):
        for x1, y1, x2, y2 in rendered.lines:
            xs.extend((x1, x2))
            ys.extend((y1, y2))
        grow_mm = (
            rendered.stroke_width_mm + text_record.stroke_width / _UNITS_PER_MM
        ) / 2.0
    else:
        for glyph in rendered.characters:
            for polygon in glyph:
                xs.extend(x for x, _ in polygon.outline)
                ys.extend(y for _, y in polygon.outline)
    if not xs:
        return None
    margin = 0.0 if text_record.is_inverted else float(text_record.margin_border_width)
    left = (min(xs) - grow_mm) * _UNITS_PER_MM - margin
    bottom = (min(ys) - grow_mm) * _UNITS_PER_MM - margin
    width = (max(xs) - min(xs) + 2.0 * grow_mm) * _UNITS_PER_MM + 2.0 * margin
    height = (max(ys) - min(ys) + 2.0 * grow_mm) * _UNITS_PER_MM + 2.0 * margin
    return left, bottom, width, height


def pcb_text_justification_offset_units(
    box: tuple[float, float, float, float], text_record: AltiumPcbText
) -> tuple[int, int]:
    """
    The offset from X/Y to the point the Text's justification names on `box`.

        Mirrored and turned with the Text and rounded to internal units; half
        sizes are truncated, as Altium stores a centred frame's snap point
        (Rust `PcbTextBox::justification_offset`).
    """
    left, bottom, width, height = box
    across, up = _JUSTIFICATION_HALVES.get(
        int(text_record.textbox_rect_justification), (0, 0)
    )
    x = left + math.floor(width * across / 2.0)
    y = bottom + math.floor(height * up / 2.0)
    if text_record.is_mirrored:
        x = -x
    rotation = float(text_record.rotation or 0.0)
    if rotation % 360.0 > 0.001:
        sin = math.sin(math.radians(rotation))
        cos = math.cos(math.radians(rotation))
        x, y = x * cos - y * sin, x * sin + y * cos
    return round_half_away(x), round_half_away(y)


def pcb_text_position_from_snap_point(
    text_record: AltiumPcbText, render: PcbTextRender
) -> tuple[int, int] | None:
    """
    The X/Y Altium draws a justified Text at, in internal units.

        Altium draws a Text whose justification is marked valid from its snap point and
        ignores its saved X/Y: the X/Y is the snap point less the justification's offset
        on the Text's box. A frame's box is its saved rectangle; a single-line Text's is
        the box of its ink as ``render`` draws it. None when the Text is not justified,
        saves no snap point, or draws no ink: it is drawn at its saved X/Y.
    """
    if not text_record.is_justification_valid:
        return None
    if _SNAP_UNSET in (text_record.snap_point_x, text_record.snap_point_y):
        return None
    if text_record.is_frame:
        box: tuple[float, float, float, float] | None = (
            0.0,
            0.0,
            float(text_record.textbox_rect_width),
            float(text_record.textbox_rect_height),
        )
    else:
        box = pcb_single_line_text_box_units(text_record, render)
    if box is None:
        return None
    dx, dy = pcb_text_justification_offset_units(box, text_record)
    return text_record.snap_point_x - dx, text_record.snap_point_y - dy


@public_api
def resolve_pcb_text_content(
    pcbdoc: AltiumPcbDoc,
    text: AltiumPcbText,
    *,
    project_parameters: dict[str, str] | None = None,
) -> str:
    """Resolve fresh Source text against exact project/component parameters.

    Component comment precedence is Comment, Value, authored comment, then
    the established imported description policy. Source records stay unchanged.
    """
    raw = str(getattr(text, "text_content", "") or "")
    if not raw or "." not in raw:
        return raw
    parameters = normalize_project_parameters(project_parameters or {})
    component = _text_component(pcbdoc, text)
    if component is not None:
        designator = str(getattr(component, "designator", "") or "").strip()
        if designator:
            parameters.setdefault("designator", designator)
        parameters["comment"] = _component_comment(component)
    return substitute_pcb_special_strings(
        raw, parameters, multiline=bool(getattr(text, "is_frame", False))
    )


def _text_component(pcbdoc: AltiumPcbDoc, text: Any) -> Any | None:
    index = getattr(text, "component_index", None)
    if not isinstance(index, int):
        return None
    components = getattr(pcbdoc, "components", []) or []
    if index in (-1, PCB_UNLINKED_INDEX):
        return None
    return components[index] if 0 <= index < len(components) else None


def _component_comment(component: Any) -> str:
    parameters = normalize_project_parameters(
        getattr(component, "parameters", {}) or {}
    )
    for key in ("comment", "value"):
        value = parameters.get(key, "").strip()
        if value:
            return value
    comment = str(getattr(component, "comment", "") or "").strip()
    return comment or _derive_component_comment_from_description(
        getattr(component, "description", None)
    )


@public_api
def select_pcb_text_embedded_font_index(
    pcbdoc: AltiumPcbDoc, text: object, *, source_text_index: int
) -> int | None:
    """Select one actual native face/style occurrence without rendering glyphs.

    This is a fresh Source resource join, not a font-family shaping policy,
    system-font fallback or compatibility certificate. Missing or ambiguous
    native identity is returned for an owner-local downstream resource finding.
    """
    if (
        type(source_text_index) is not int
        or not 0 <= source_text_index < len(pcbdoc.texts)
        or pcbdoc.texts[source_text_index] is not text
    ):
        raise ValueError("font selection text is not owned by this Source board")
    if int(getattr(text, "font_type", 0) or 0) != 1:
        return None
    family = str(getattr(text, "font_name", "") or "").strip()
    bold = bool(getattr(text, "is_bold", False))
    italic = bool(getattr(text, "is_italic", False))
    matches = [
        index
        for index, font in enumerate(pcbdoc.embedded_fonts)
        if font.face_name is not None
        and font.face_name.encode("utf-8").lower() == family.encode("utf-8").lower()
        and font.native_bold is bold
        and font.native_italic is italic
    ]
    return matches[0] if len(matches) == 1 else None


@public_api
class PcbTextGeometrySession:
    """Realize one loaded Source board's text with per-acquisition resources.

    Positions and dimensions come from the Source records in Altium internal
    units; existing result geometry is in millimeters. Actual font-byte evidence
    remains in TextPolygonResult.font_sources. Never reuse this session for a
    different board or a copied variant board with different component parameters.
    """

    def __init__(self, pcbdoc: AltiumPcbDoc) -> None:
        self._pcbdoc = pcbdoc
        self._font_cache: dict[str, _EmbeddedFontResolver | None] = {}
        self._font_resolver: _EmbeddedFontResolver | None = None
        self._font_ready = False
        self._truetype_renderer = TrueTypeTextRenderer()
        self._stroke_renderer = StrokeTextRenderer()
        self._barcode_renderer = BarcodeRenderer()

    def resolve_text(
        self, text: AltiumPcbText, *, project_parameters: dict[str, str] | None = None
    ) -> str:
        """Resolve current text without mutating its owner or Source board."""
        return resolve_pcb_text_content(
            self._pcbdoc, text, project_parameters=project_parameters
        )

    @staticmethod
    def is_copper_text(text: AltiumPcbText) -> bool:
        """Classify native signal/plane/multilayer text, excluding document aliases."""
        try:
            layer = int(getattr(text, "layer", 0) or 0)
        except (TypeError, ValueError):
            return False
        return _is_copper_or_plane_layer_id(layer)

    def render_text(
        self,
        text: AltiumPcbText,
        *,
        text_override: str | None = None,
        layer_function: str | None = None,
    ) -> StrokeTextResult | TextPolygonResult | None:
        """Return existing numeric text products with the qualified import policy.

        Font resources resolve for TrueType text and barcode captions. Stroke cursor/textbox
        adjustments retain the previous successful import behavior on all layers.
        This operation neither writes canonical objects nor refreshes saved caches.
        """
        # TrueType text and barcode captions read the board's embedded fonts
        # through its resolver, chosen by Altium's font rule.
        if int(getattr(text, "font_type", 0) or 0) != 0 and not self._font_ready:
            self._font_resolver = _embedded_font_resolver_for_pcbdoc(
                self._pcbdoc, cache=self._font_cache
            )
            self._font_ready = True
        copper = self.is_copper_text(text)
        advances = _stroke_advance_adjustments_for_text_prim(
            text,
            is_copper_text=copper,
            layer_function=layer_function,
            pcbdoc=self._pcbdoc,
        )
        target = _stroke_target_ink_width_for_text_prim(
            text, is_copper_text=copper, layer_function=layer_function
        )
        if target is None and _should_fit_imported_component_comment_to_textbox(
            text, pcbdoc=self._pcbdoc
        ):
            target = (
                (
                    int(getattr(text, "textbox_rect_width", 0) or 0)
                    - 2 * int(getattr(text, "stroke_width", 0) or 0)
                )
                / _UNITS_PER_MIL
                * _MIL_TO_MM
            )
        return render_pcb_text(
            text,
            truetype_renderer=self._truetype_renderer,
            stroke_renderer=self._stroke_renderer,
            barcode_renderer=self._barcode_renderer,
            font_resolver=self._font_resolver,
            text_override=text_override,
            stroke_advance_adjustments=advances,
            stroke_target_ink_width_mm=target,
        )


_ARIAL_SANS_SERIF_ARTWORK_STROKE_ADVANCE_ADJUSTMENTS: dict[int, float] = {
    ord(" "): 0.122397,
    ord("1"): 0.289153,
    ord("2"): 0.017788,
    ord("4"): 0.027349,
    ord("5"): 0.074928,
    ord("A"): 0.027327,
    ord("C"): 0.074928,
    ord("D"): 0.017784,
    ord("E"): -0.03935,
    ord("F"): -0.034548,
    ord("I"): 0.003479,
    ord("K"): 0.074899,
    ord("L"): -0.096488,
    ord("M"): 0.079704,
    ord("N"): 0.070148,
    ord("O"): 0.027315,
    ord("P"): 0.017784,
    ord("R"): 0.017762,
    ord("S"): 0.017775,
    ord("T"): -0.086932,
    ord("Y"): -0.02023,
}


_COPPER_ARTWORK_STROKE_ADVANCE_ADJUSTMENTS: dict[int, float] = {
    ord("A"): 0.027317,
    ord("B"): 0.017722,
    ord("D"): 0.017782,
    ord("F"): -0.091718,
    ord("G"): 0.022552,
    ord("I"): 0.003479,
    ord("K"): 0.017704,
    ord("L"): -0.096485,
    ord("M"): 0.079691,
    ord("N"): 0.070144,
    ord("O"): 0.027319,
    ord("P"): 0.017783,
    ord("T"): -0.086919,
    ord("U"): 0.070163,
    ord("W"): -0.006073,
    ord("X"): 0.017779,
    ord("Y"): -0.077386,
}


_DESCRIPTION_COMMENT_PACKAGE_HEAD_RE = re.compile(
    r"^(?:\d{3,5}|[RCL]\d{3,5}|SOT\d.*|QFN\d.*|DFN\d.*|LGA\d.*|QFP\d.*|"
    r"SOIC\d.*|TSSOP\d.*|XQFN\d.*|WLCSP\d.*|HLSON\d.*)$",
    re.IGNORECASE,
)


_DESCRIPTION_COMMENT_VALUE_TOKEN_RE = re.compile(
    r"^(?:"
    r"\d+(?:\.\d+)?(?:[KMR])"
    r"|"
    r"\d+(?:\.\d+)?(?:[PUNM]?)(?:F|H|V|A|W)"
    r"|"
    r"\d+(?:\.\d+)?OHM"
    r"|"
    r"\d+(?:\.\d+)?HZ"
    r")$",
    re.IGNORECASE,
)


_IMPORTED_COMPONENT_COMMENT_TEXTBOX_FONTS = frozenset({"arial", "trebuchet ms"})


def _normalize_font_alias(name: str) -> str:
    """
    Normalize font alias for resilient embedded-font matching.
    """
    return " ".join(name.replace("-", " ").replace("_", " ").lower().split())


def _derive_component_comment_from_description(description: str | None) -> str:
    """
    Approximate native imported-PCB comment derivation from source description.
    """
    desc = str(description or "").strip()
    if not desc:
        return ""
    if desc.lower().startswith("pcb graphic symbol"):
        return ""

    parts = [part.strip() for part in desc.split(",") if part.strip()]
    if len(parts) >= 3:
        compact_head = parts[0].replace(" ", "")
        if _DESCRIPTION_COMMENT_VALUE_TOKEN_RE.match(compact_head):
            return parts[0]
        if _DESCRIPTION_COMMENT_PACKAGE_HEAD_RE.match(parts[0]):
            return parts[1]
        return ",".join(parts[1:])
    return desc


def _is_board_owned_arial_sans_artwork_text(
    text_prim: Any,
    *,
    is_copper_text: bool,
    layer_function: str | None,
) -> bool:
    """
    Detect imported board-art Sans Serif stroke text on manufacturable layers.
    """
    if getattr(text_prim, "font_type", None) != 0:
        return False

    stroke_font_type = canonicalize_stroke_font_type(
        getattr(text_prim, "stroke_font_type", None)
    )
    if stroke_font_type != 2:
        return False

    if _normalize_font_alias(getattr(text_prim, "font_name", "") or "") != "arial":
        return False

    component_index = getattr(text_prim, "component_index", None)
    if component_index not in (None, PCB_UNLINKED_INDEX, -1):
        return False

    if bool(getattr(text_prim, "is_frame", False)):
        return False

    if int(getattr(text_prim, "effective_justification", 3) or 3) != 3:
        return False

    if not is_copper_text and layer_function not in {
        "PASTEMASK",
        "SOLDERMASK",
        "LEGEND",
        "SILKSCREEN",
    }:
        return False

    if int(getattr(text_prim, "textbox_rect_width", 0) or 0) <= 0:
        return False

    if int(getattr(text_prim, "stroke_width", 0) or 0) <= 0:
        return False

    text_content = str(getattr(text_prim, "text_content", "") or "").upper()
    if (
        "ARTWORK" not in text_content
        and "PASTEMASK" not in text_content
        and "SOLDERMASK" not in text_content
        and "SILKSCREEN" not in text_content
        and "GROUND PLANE" not in text_content
        and "POWER PLANE" not in text_content
        and re.search(r"\b\d+\s*OF\s*16\b", text_content) is None
    ):
        return False

    return True


def _stroke_advance_adjustments_for_text_prim(
    text_prim: Any,
    *,
    is_copper_text: bool,
    layer_function: str | None = None,
    pcbdoc: Any | None = None,
) -> dict[int, float] | None:
    """
    Select narrow residual stroke-advance overrides beyond the native base.
    """
    if getattr(text_prim, "font_type", None) != 0:
        return None

    stroke_font_type = canonicalize_stroke_font_type(
        getattr(text_prim, "stroke_font_type", None)
    )
    if _is_board_owned_arial_sans_artwork_text(
        text_prim,
        is_copper_text=is_copper_text,
        layer_function=layer_function,
    ):
        if is_copper_text:
            merged = dict(_COPPER_SANS_SERIF_STROKE_ADVANCE_ADJUSTMENTS)
            merged.update(_COPPER_ARTWORK_STROKE_ADVANCE_ADJUSTMENTS)
            return merged
        return _ARIAL_SANS_SERIF_ARTWORK_STROKE_ADVANCE_ADJUSTMENTS

    if is_copper_text and stroke_font_type == 2:
        return _COPPER_SANS_SERIF_STROKE_ADVANCE_ADJUSTMENTS

    return None


def _stroke_target_ink_width_for_text_prim(
    text_prim: Any,
    *,
    is_copper_text: bool,
    layer_function: str | None,
) -> float | None:
    """
    Select narrow native-oracle ink-span targets for imported stroke text.
    """
    if not _is_board_owned_arial_sans_artwork_text(
        text_prim,
        is_copper_text=is_copper_text,
        layer_function=layer_function,
    ):
        return None

    textbox_width_iu = int(getattr(text_prim, "textbox_rect_width", 0) or 0)
    stroke_width_iu = int(getattr(text_prim, "stroke_width", 0) or 0)
    target_ink_width_iu = textbox_width_iu - 2 * stroke_width_iu
    if target_ink_width_iu <= 0:
        return None
    return target_ink_width_iu / _UNITS_PER_MIL * _MIL_TO_MM


def _should_fit_imported_component_comment_to_textbox(
    text_prim: Any,
    *,
    pcbdoc: Any | None = None,
) -> bool:
    """
    Detect imported placeholder comments that native Altium condenses to the textbox.
    """
    if str(getattr(text_prim, "text_content", "") or "").strip().lower() != ".comment":
        return False

    if getattr(text_prim, "font_type", None) != 0:
        return False

    stroke_font_type = canonicalize_stroke_font_type(
        getattr(text_prim, "stroke_font_type", None)
    )
    if stroke_font_type != 2:
        return False

    if (
        _normalize_font_alias(getattr(text_prim, "font_name", "") or "")
        not in _IMPORTED_COMPONENT_COMMENT_TEXTBOX_FONTS
    ):
        return False

    if bool(getattr(text_prim, "is_frame", False)):
        return False

    if not bool(getattr(text_prim, "is_justification_valid", False)):
        return False

    if int(getattr(text_prim, "effective_justification", 3) or 3) != 5:
        return False

    if int(getattr(text_prim, "textbox_rect_width", 0) or 0) <= 0:
        return False

    if int(getattr(text_prim, "stroke_width", 0) or 0) <= 0:
        return False

    if pcbdoc is None:
        return False

    comp_idx = getattr(text_prim, "component_index", None)
    if (
        comp_idx is None
        or comp_idx < 0
        or comp_idx >= len(getattr(pcbdoc, "components", ()))
    ):
        return False

    comp = pcbdoc.components[comp_idx]
    comp_params_ci = normalize_project_parameters(getattr(comp, "parameters", {}) or {})
    comment = comp_params_ci.get("comment", "").strip()
    if not comment:
        comment = comp_params_ci.get("value", "").strip()
    if not comment:
        comment = str(getattr(comp, "comment", "") or "").strip()
    if not comment:
        comment = _derive_component_comment_from_description(
            getattr(comp, "description", None)
        )

    return bool(comment)


def _is_copper_or_plane_layer_id(layer_id: int) -> bool:
    """
    Return True for real copper artwork layers, excluding doc/mech aliases.
    """
    if layer_id in _COPPER_LAYER_IDS:
        return True
    return (
        PcbLayer.INTERNAL_PLANE_1.value <= layer_id <= PcbLayer.INTERNAL_PLANE_16.value
    )
