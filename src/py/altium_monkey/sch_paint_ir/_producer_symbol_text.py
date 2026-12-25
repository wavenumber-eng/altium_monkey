"""Direct library-editor parameter text and request-local font continuity."""

from __future__ import annotations

from dataclasses import dataclass, field

from altium_monkey._sch_managed_defaults import TEXT_COLOR
from altium_monkey.altium_record_sch__parameter import AltiumSchParameter
from altium_monkey.altium_record_sch__label import AltiumSchLabel
from altium_monkey.altium_record_sch__pin import AltiumSchPin, PinTextSettings
from altium_monkey.altium_sch_enums import PinItemMode
from altium_monkey._sch_paint_source_context import _PaintSourceContext
from altium_monkey.altium_text_semantics import altium_name_key

from ._errors import SchPaintRenderError
from ._producer import SceneBuilder
from ._producer_connections import NativePoint, native_point
from ._producer_label import (
    LabelPainter,
    _extent,
    _justified_corner,
    _quarter_turn,
    _readable_orientation,
    _rotate,
)
from ._producer_pin import PinPainter, _require_plain_pin


type _FontKey = tuple[str, int, int, bool, bool, bool, bool]
type _Transform = tuple[float, float]

_AMBIENT_PARAMETER_NAMES = frozenset(
    {
        "CURRENTTIME",
        "CURRENTDATE",
        "DOCUMENTNAME",
        "DOCUMENTFULLPATHANDNAME",
        "MODIFIEDDATE",
        "PROJECTNAME",
        "VERSIONCONTROL_REVNUMBER",
        "APPLICATION_BUILDNUMBER",
    }
)


@dataclass(frozen=True, slots=True)
class PreparedSymbolText:
    source: AltiumSchParameter | AltiumSchLabel
    text: str
    font_id: int
    color: int
    location: NativePoint
    turn: int
    justification: int


def prepare_symbol_text(
    source: AltiumSchParameter,
    context: _PaintSourceContext,
    *,
    copied_designator: bool = False,
) -> PreparedSymbolText | None:
    """Resolve an admitted editor field without measurement or source mutation."""
    if copied_designator:
        # Altium's library-to-editor primitive transfer forgets the
        # component owner and disables ShowName on its copied designator.
        text = source.text
    else:
        # SchParameter resolves these RT_Workspace.Consts names before its
        # ordinary value/formula. Their live document providers are absent.
        if altium_name_key(source.name) in _AMBIENT_PARAMETER_NAMES:
            raise SchPaintRenderError(
                "render", "unavailable_direct_symbol_system_parameter"
            )
        # The edited image Comment is a plain SchComponentComment, not an
        # ImageParameter painter. Use the base display member deliberately.
        text = AltiumSchParameter._display_text(source, context)
    if not text or text == "<no parameter>":
        return None
    color = TEXT_COLOR if source.color is None else source.color
    if text.startswith("="):
        # Altium's default preferences and parameter drawing.
        color = 8421504
    return PreparedSymbolText(
        source,
        text,
        source.font_id,
        color,
        native_point(source.location),
        int(source.orientation),
        int(source.justification),
    )


def prepare_symbol_label(source: AltiumSchLabel) -> PreparedSymbolText | None:
    """Prepare literal library graphics text without parameter-role resolution."""
    text = source.text
    if text.startswith("="):
        raise SchPaintRenderError("render", "unsupported_direct_label_display")
    if not text:
        return None
    return PreparedSymbolText(
        source,
        text,
        source.font_id,
        TEXT_COLOR if source.color is None else source.color,
        native_point(source.location),
        int(source.orientation),
        int(source.justification),
    )


def _bounds(
    prepared: PreparedSymbolText, width: int, height: int
) -> tuple[int, int, int, int]:
    left, right = _extent(width, prepared.justification % 3)
    bottom, top = _extent(height, prepared.justification // 3)
    rotated = tuple(
        _quarter_turn(point, prepared.turn)
        for point in ((left, bottom), (right, bottom), (left, top), (right, top))
    )
    x, y = prepared.location
    return (
        x + min(point[0] for point in rotated),
        y + min(point[1] for point in rotated),
        x + max(point[0] for point in rotated),
        y + max(point[1] for point in rotated),
    )


def emit_symbol_text(
    builder: SceneBuilder, prepared: PreparedSymbolText, labels: LabelPainter
) -> None:
    """Draw the stored nine-cell justification in the native document frame."""
    display_turn = _readable_orientation(
        prepared.turn, labels.display_strings_as_rotated
    )
    angle = display_turn * 90.0
    labels.check_output(
        builder, prepared.text, prepared.font_id, prepared.color, rotation=angle
    )
    width, height = labels.measure(prepared.text, prepared.font_id)
    bounds = _bounds(prepared, round(width), round(height))
    x, y = _justified_corner(
        bounds,
        prepared.turn,
        display_strings_as_rotated=labels.display_strings_as_rotated,
    )
    anchor = _rotate((x, y + height), (x, y), angle)
    labels.draw(
        builder,
        prepared.text,
        prepared.font_id,
        anchor,
        prepared.color,
        rotation=angle,
    )


@dataclass(slots=True)
class SymbolTextPainter:
    """Share native first-use FontInfo state across editor fields and pins."""

    context: _PaintSourceContext
    labels: LabelPainter
    pins: PinPainter
    _first: dict[_FontKey, _Transform] = field(default_factory=dict, init=False)

    def _key(self, identifier: int, rotation: int | None = None) -> _FontKey | None:
        identifier = identifier or self.context._managed_horizontal_system_font_id()
        manager = self.context.font_manager
        spec = manager.get_font_info(identifier) if manager is not None else None
        if spec is None:
            return None
        # Altium's font id lookup uses OrdinalIgnoreCase; use the existing simple Altium
        # name mapping rather than Unicode casefold expansion.
        return (
            altium_name_key(spec["name"]),
            spec["size"],
            spec["rotation"] if rotation is None else rotation,
            spec["underline"],
            spec["italic"],
            spec["bold"],
            spec["strikeout"],
        )

    def text(self, builder: SceneBuilder, prepared: PreparedSymbolText) -> None:
        # Preserve the early actual-output guard before resolving font data.
        builder.check_text_input(prepared.text)
        self.labels._font(prepared.font_id)
        display_turn = _readable_orientation(
            prepared.turn, self.labels.display_strings_as_rotated
        )
        key = self._key(prepared.font_id, display_turn * 90)
        if key is None:
            raise SchPaintRenderError("render", "unsupported_direct_document_font")
        if key in self._first:
            self.labels._transforms[key] = self._first[key]
        emit_symbol_text(builder, prepared, self.labels)
        self._first.setdefault(key, self.labels._transforms[key])

    def _pin_key(self, settings: PinTextSettings) -> tuple[str, _FontKey] | None:
        identifier = (
            settings.font_id
            if settings.font_mode is PinItemMode.CUSTOM and settings.font_id is not None
            else self.context._painter_system_font_id()
        )
        cache_key = self.context._managed_font_cache_key(identifier)
        native_key = self._key(identifier)
        if cache_key is None or native_key is None:
            return None
        return cache_key, native_key

    def pin(self, builder: SceneBuilder, source: AltiumSchPin) -> None:
        if source.is_hidden:
            self.pins.emit(builder, source)
            return
        # Do not prime font state before the pin's existing capability check.
        _require_plain_pin(source)
        keys = tuple(
            key
            for settings in (source.name_settings, source.designator_settings)
            if (key := self._pin_key(settings)) is not None
        )
        for cache_key, native_key in keys:
            if native_key in self._first:
                self.pins._font_transforms[cache_key] = self._first[native_key]
        self.pins.emit(builder, source)
        for cache_key, native_key in keys:
            if cache_key in self.pins._font_transforms:
                self._first.setdefault(
                    native_key, self.pins._font_transforms[cache_key]
                )
