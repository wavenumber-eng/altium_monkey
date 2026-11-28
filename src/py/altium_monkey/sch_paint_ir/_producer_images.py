"""Direct embedded-image realization within one source-sheet request."""

from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
from importlib.resources import files
from pathlib import Path, PureWindowsPath

from altium_monkey._sch_paint_source_context import _is_managed_horizontal_font
from altium_monkey.altium_font_manager import FontIDManager
from altium_monkey.altium_record_sch__image import AltiumSchImage
from altium_monkey.altium_record_types import CoordPoint, LineStyle
from altium_monkey.altium_sch_image_payload import (
    SchEmbeddedImageFormat,
    decode_sch_embedded_image_payload,
)

from . import generated as dto
from ._diagnostics import SchPaintDiagnostic
from ._errors import SchPaintError, SchPaintRenderError
from ._producer import SceneBuilder
from ._producer_label import LabelPainter
from ._producer_shape_native import _native, _realize, _stroke
from ._producer_sheet import (
    Rect,
    SheetLayout,
    _NATIVE_ORIGIN_Y,
    _NATIVE_ZOOM,
    _f32,
    _project_rectangle,
)
from ._resources import (
    InspectedImage,
    PreparedRaster,
    _resource_limit,
    inspect_embedded_image,
    prepare_direct_image,
)
from ._producer_textframe import emit_image_error_text
from ._wire import _MAX_IMAGE_OCCURRENCES


@dataclass(frozen=True, slots=True)
class ImageErrorText:
    """What Altium's image drawing needs when its bitmap drawing draws nothing."""

    labels: LabelPainter
    # Altium's default horizontal system font id: the table's
    # Times New Roman 10 horizontal font.
    font_id: int
    # The SchDoc's folder, against which Altium's image full path resolves a name.
    document_dir: Path | None


def document_image_error_text(
    labels: LabelPainter, fonts: FontIDManager | None, filepath: Path | None
) -> ImageErrorText:
    """The error-text inputs for one loaded SchDoc."""
    font_id = 0
    if fonts is not None:
        # Altium's font id lookup adds Times New Roman 10 when the table lacks it;
        # without that entry this draws in the sheet's system font (identifier 0).
        font_id = next(
            (
                identifier
                for identifier in range(1, fonts.font_count + 1)
                if (font := fonts.get_font_info(identifier)) is not None
                and _is_managed_horizontal_font(font)
            ),
            0,
        )
    return ImageErrorText(labels, font_id, filepath.parent if filepath else None)


@dataclass(frozen=True, slots=True)
class ImageRequestContext:
    """Natural sheet bounds in source mils, independent of output cropping."""

    sheet_bounds_mil: Rect
    error_text: ImageErrorText | None = None

    @classmethod
    def from_layout(
        cls, layout: SheetLayout, error_text: ImageErrorText | None = None
    ) -> ImageRequestContext:
        return cls(layout.sheet_rect, error_text)


@dataclass(frozen=True, slots=True)
class _OwnedImage:
    resource_id: dto.ResourceId
    source_size_px: tuple[int, int]


type _ImageKey = tuple[bytes, str | None, SchEmbeddedImageFormat | None]


class ImagePainter:
    """Keep only source-size facts and builder-owned IDs between occurrences."""

    def __init__(self, context: ImageRequestContext) -> None:
        self._context = context
        self._cache: dict[_ImageKey, _OwnedImage] = {}
        self._occurrences = 0
        # Warnings for images drawn by an approximate rule, reported by the
        # document producer beside the Paint IR.
        self.notes: list[SchPaintDiagnostic] = []

    def image(
        self,
        builder: SceneBuilder,
        source: AltiumSchImage,
        *,
        effective_border_color: int | None = None,
    ) -> None:
        paint = _border_paint(source, effective_color=effective_border_color)
        if not source.embed_image and self._context.error_text is not None:
            color = (
                int(source.color or 0)
                if effective_border_color is None
                else effective_border_color
            )
            self._error_frame(builder, source, self._context.error_text, paint, color)
            return
        builder.check_image(border_paint=paint)
        _resource_limit(
            self._occurrences + 1, _MAX_IMAGE_OCCURRENCES, "image_occurrence_limit"
        )
        raw = _embedded_bytes(source)
        inspected = _inspect_embedded_image(raw)
        if inspected.native_class == "TMetafile":
            preview = _metafile_preview(raw)
            if preview is None:
                # No readable picture: Altium's image drawing's error frame (ErrorText
                # is empty for an embedded image) and the border.
                self._border_only(builder, source, paint)
                self.notes.append(
                    SchPaintDiagnostic(
                        "warning", "emf_preview_unreadable", _source_object=source
                    )
                )
                return
            raw, inspected = preview
            self.notes.append(
                SchPaintDiagnostic(
                    "warning", "emf_drawn_from_preview", _source_object=source
                )
            )
        key = (sha256(raw).digest(), inspected.native_class, inspected.format)
        owned = self._cache.get(key)
        size = owned.source_size_px if owned is not None else inspected.source_size_px
        start, end = source._drawn_box(size)
        destination = _image_rectangle(start, end)
        resource: PreparedRaster | dto.ResourceId
        if owned is None:
            _resource_limit(
                len(self._cache) + 1, _MAX_IMAGE_OCCURRENCES, "image_cache_limit"
            )
            resource = _prepare_direct_image(inspected)
        else:
            resource = owned.resource_id
        border = (_border_rectangle(start, end), paint) if paint is not None else None
        identity = builder.image(
            resource,
            destination_mil=destination,
            source_pixel=(0.0, 0.0, float(size[0]), float(size[1])),
            opacity=1.0,
            border=border,
        )
        # No candidate bytes or cache ownership survive a rejected atomic append.
        self._cache[key] = _OwnedImage(identity, size)
        self._occurrences += 1

    def recycle(
        self, builder: SceneBuilder, destination_mil: Rect, *, opacity: float
    ) -> None:
        """Append the native recycle bitmap within the current source group."""
        builder.check_image(artwork_kind="device_sheet_symbol_icon")
        _resource_limit(
            self._occurrences + 1, _MAX_IMAGE_OCCURRENCES, "image_occurrence_limit"
        )
        raw = files(__package__).joinpath("artwork/native_recycle.png").read_bytes()
        inspected = inspect_embedded_image(raw)
        if inspected.source_size_px != (500, 500):
            raise SchPaintRenderError("render", "invalid_direct_recycle_image_size")
        key = (sha256(raw).digest(), inspected.native_class, inspected.format)
        owned = self._cache.get(key)
        resource: PreparedRaster | dto.ResourceId
        if owned is None:
            _resource_limit(
                len(self._cache) + 1, _MAX_IMAGE_OCCURRENCES, "image_cache_limit"
            )
            resource = prepare_direct_image(inspected)
        else:
            resource = owned.resource_id
        identity = builder.image(
            resource,
            destination_mil=destination_mil,
            source_pixel=(0.0, 0.0, 500.0, 500.0),
            opacity=opacity,
            artwork_kind="device_sheet_symbol_icon",
        )
        self._cache[key] = _OwnedImage(identity, (500, 500))
        self._occurrences += 1

    def _error_frame(
        self,
        builder: SceneBuilder,
        source: AltiumSchImage,
        context: ImageErrorText,
        paint: dto.StrokePaint | None,
        color: int,
    ) -> None:
        """
        Altium's image load after import loads a linked image from its file; when that
        fails, Altium's image drawing draws the ErrorText frame, then the border.
        """
        text = linked_image_error_text(source.filename or "", context.document_dir)
        emit_image_error_text(
            builder,
            context.labels,
            context.font_id,
            text,
            (source.location, source.corner),
            color,
        )
        if paint is not None:
            builder.rectangle(_border_rectangle(source.location, source.corner), paint)

    def _border_only(
        self,
        builder: SceneBuilder,
        source: AltiumSchImage,
        paint: dto.StrokePaint | None,
    ) -> None:
        if paint is not None:
            builder.rectangle(_border_rectangle(source.location, source.corner), paint)

    def _preflight_source(self, source: AltiumSchImage) -> None:
        context = self._context.error_text
        if not source.embed_image and context is not None:
            linked_image_error_text(source.filename or "", context.document_dir)
            _border_paint(source)
            return
        raw = _embedded_bytes(source)
        inspected = _inspect_embedded_image(raw)
        if inspected.native_class == "TMetafile":
            preview = _metafile_preview(raw)
            if preview is None:
                _border_paint(source)
                return
            inspected = preview[1]
        source._drawn_box(inspected.source_size_px)
        _border_paint(source)


def _image_value_error_reason(error: ValueError) -> str:
    text = str(error)
    if "DTD" in text or "entity" in text or "external" in text:
        return "unsupported_direct_image_svg_dtd"
    if "dimensions" in text:
        return "unsupported_direct_image_dimensions"
    return "unsupported_direct_image_resource"


def _inspect_embedded_image(raw: bytes) -> InspectedImage:
    try:
        return inspect_embedded_image(raw)
    except SchPaintError:
        raise
    except ValueError as error:
        raise SchPaintRenderError(
            "render", _image_value_error_reason(error), detail=str(error)
        ) from error


def _prepare_direct_image(inspected: InspectedImage) -> PreparedRaster:
    try:
        return prepare_direct_image(inspected)
    except SchPaintError:
        raise
    except ValueError as error:
        raise SchPaintRenderError(
            "render", _image_value_error_reason(error), detail=str(error)
        ) from error


def linked_image_error_text(file_name: str, document_dir: Path | None) -> str:
    """
    Altium's image load message for the path Altium's image full path
    returns when no candidate exists: the stored name, one leading backslash
    removed. Monkey does not read linked files, so a name that does resolve
    (absolute, or beside the SchDoc) is left out and reported instead.
    """
    name = file_name[1:] if file_name.startswith("\\") else file_name
    if _linked_image_file_exists(file_name, name, document_dir):
        raise SchPaintRenderError("render", "linked_image_not_read")
    return f"Cannot open file {name}. File does not exist."


def _linked_image_file_exists(
    stored: str, name: str, document_dir: Path | None
) -> bool:
    # FullPath tries the stored name first. Path.Combine keeps a rooted second
    # argument, so a drive or UNC name is checked as is; anything else is
    # joined to the document's folder.
    candidates = [stored] if PureWindowsPath(stored).drive else []
    if PureWindowsPath(name).drive:
        candidates.append(name)
    elif name and document_dir is not None:
        candidates.append(str(document_dir / name))
    return any(Path(candidate).is_file() for candidate in candidates)


def _metafile_preview(raw: bytes) -> tuple[bytes, InspectedImage] | None:
    """
    A metafile image's BMP preview, the picture saved with it.

    Python has no portable EMF playback, so it draws this preview in the
    image box (Rust does so where its replay does not cover the program).
    """
    preview = decode_sch_embedded_image_payload(raw).preview_data
    if not preview:
        return None
    try:
        return preview, inspect_embedded_image(preview)
    except (SchPaintError, ValueError):
        return None


def _embedded_bytes(source: AltiumSchImage) -> bytes:
    if not source.embed_image or not source.image_data:
        raise SchPaintRenderError("render", "unsupported_direct_image_picture")
    return source.image_data


def _border_paint(
    source: AltiumSchImage, *, effective_color: int | None = None
) -> dto.StrokePaint | None:
    if not source.is_solid:
        return None
    # Altium's image drawing uses its pen's Round default; it does not
    # execute Altium's rectangle drawing's explicit Miter assignment.
    return dto.StrokePaint(
        stroke=_stroke(
            source.line_width,
            int(source.color or 0) if effective_color is None else effective_color,
            LineStyle.SOLID,
            "round",
        )
    )


def _image_rectangle(start: CoordPoint, end: CoordPoint) -> Rect:
    first = _image_storage_point(start)
    second = _image_storage_point(end)
    # Altium's image geometry transforms double corners, takes min/max, then
    # narrows each destination axis independently to the managed float frame.
    return _project_rectangle(
        (
            _f32(min(first[0], second[0])),
            _f32(min(first[1], second[1])),
            _f32(max(first[0], second[0])),
            _f32(max(first[1], second[1])),
        )
    )


def _image_storage_point(point: CoordPoint) -> tuple[float, float]:
    x, y = _native(point)
    return x * _NATIVE_ZOOM, (_NATIVE_ORIGIN_Y - y) * _NATIVE_ZOOM


def _border_rectangle(start: CoordPoint, end: CoordPoint) -> Rect:
    first, second = _native(start), _native(end)
    center = ((first[0] + second[0]) / 2.0, (first[1] + second[1]) / 2.0)
    extent = (abs(first[0] - second[0]) / 2.0, abs(first[1] - second[1]) / 2.0)
    rectangle, _ = _realize(center, extent, (0.0, 0.0))
    return rectangle
