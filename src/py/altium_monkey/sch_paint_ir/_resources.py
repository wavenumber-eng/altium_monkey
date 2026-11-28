"""Bounded source-image preparation without scene or geometry ownership."""

from __future__ import annotations

import io
import math
import re
import struct
import xml.etree.ElementTree as ET
import xml.parsers.expat as expat
from dataclasses import dataclass

from altium_monkey.altium_sch_image_payload import (
    SchEmbeddedImageFormat,
    decode_bmp_rgba,
    decode_sch_embedded_image_payload,
    detect_image_format,
    image_size_px_from_data,
    parse_bmp_info,
)

from ._errors import SchPaintLimitError, SchPaintRenderError
from ._png import semantic_resource_id
from ._wire import _MAX_DECODED_RESOURCE_BYTES, _MAX_ENCODED_RESOURCE_BYTES


@dataclass(frozen=True, slots=True)
class PreparedRaster:
    """Owned encoded pixels and their source-derived dimensions and identity."""

    encoded_png: bytes
    width_px: int
    height_px: int
    decoded_rgba_bytes: int
    resource_id: str


def prepare_rgba(
    rgba: bytes,
    width: int,
    height: int,
    *,
    decoded_limit: int = _MAX_DECODED_RESOURCE_BYTES,
) -> PreparedRaster:
    """Prepare one bounded RGBA image without decoding its final encoding."""
    from altium_monkey.altium_record_sch__image import _encode_rgba_png_pillow_style

    if not (0 < width <= 16_384 and 0 < height <= 16_384):
        raise ValueError("image dimensions exceed the Paint IR resource profile")
    decoded = width * height * 4
    _resource_limit(decoded, decoded_limit, "decoded_resource_limit")
    if len(rgba) != decoded:
        raise ValueError("image RGBA byte count does not match dimensions")
    resource_id = semantic_resource_id(width, height, rgba)
    encoded = _encode_rgba_png_pillow_style(rgba, width, height)
    _resource_limit(len(encoded), _MAX_ENCODED_RESOURCE_BYTES, "encoded_resource_limit")
    return PreparedRaster(encoded, width, height, decoded, resource_id)


def prepare_source_raster(
    source: bytes, *, decoded_limit: int = _MAX_DECODED_RESOURCE_BYTES
) -> PreparedRaster:
    """Decode a source raster once and retain only its prepared PNG."""
    return prepare_rgba(
        *_decode_source_rgba(source, decoded_limit=decoded_limit),
        decoded_limit=decoded_limit,
    )


def _normalize_rgba_png(
    source: bytes, *, decoded_limit: int = _MAX_DECODED_RESOURCE_BYTES
) -> tuple[bytes, int, int]:
    prepared = prepare_source_raster(source, decoded_limit=decoded_limit)
    return prepared.encoded_png, prepared.width_px, prepared.height_px


def _decode_source_rgba(
    source: bytes, *, decoded_limit: int = _MAX_DECODED_RESOURCE_BYTES
) -> tuple[bytes, int, int]:
    from PIL import Image

    if source.lstrip().startswith((b"<?xml", b"<svg")):
        rgba, width, height = _rasterize_svg_resource(
            source, decoded_limit=decoded_limit
        )
        return rgba, width, height
    try:
        with Image.open(io.BytesIO(source)) as image:
            width, height = image.size
            if not (0 < width <= 16_384 and 0 < height <= 16_384):
                raise ValueError(
                    "image dimensions exceed the Paint IR resource profile"
                )
            _resource_limit(
                width * height * 4,
                decoded_limit,
                "decoded_resource_limit",
            )
            rgba = image.convert("RGBA").tobytes()
    except Image.DecompressionBombError as error:
        raise SchPaintLimitError(
            "limit",
            "decoded_resource_limit",
            path="/resources",
            detail="image dimensions exceed the Paint IR resource profile",
        ) from error
    return rgba, width, height


def _rasterize_svg_resource(
    source: bytes, *, decoded_limit: int = _MAX_DECODED_RESOURCE_BYTES
) -> tuple[bytes, int, int]:
    from PIL import Image
    import skia

    if len(source) > 2_000_000:
        raise ValueError("SVG image resource exceeds the XML size limit")
    if b"<!DOCTYPE" in source.upper() or b"<!ENTITY" in source.upper():
        raise ValueError("SVG image resource cannot contain DTD or entity declarations")
    root = ET.fromstring(source)
    if root.tag.split("}")[-1] != "svg":
        raise ValueError("image resource XML root must be SVG")
    _validate_svg_resource_tree(root)
    source = _inline_svg_class_styles(root, source)
    width, height = _svg_resource_dimensions(root)
    if not (0 < width <= 16_384 and 0 < height <= 16_384):
        raise ValueError("SVG image dimensions exceed the Paint IR resource profile")
    _resource_limit(width * height * 4, decoded_limit, "decoded_resource_limit")
    dom = skia.SVGDOM.MakeFromStream(skia.MemoryStream(source))
    if dom is None:
        raise ValueError("SVG image resource cannot be decoded")
    dom.setContainerSize(skia.Size.Make(width, height))
    surface = skia.Surface(width, height)
    surface.getCanvas().clear(skia.ColorTRANSPARENT)
    dom.render(surface.getCanvas())
    data = surface.makeImageSnapshot().encodeToData()
    if data is None:
        raise ValueError("SVG image resource cannot be rasterized")
    with Image.open(io.BytesIO(bytes(data))) as image:
        return image.convert("RGBA").tobytes(), width, height


def _inline_svg_class_styles(root: ET.Element, source: bytes) -> bytes:
    """Resolve simple class presentation styles unsupported by Skia SVGDOM."""
    rules: list[tuple[str, dict[str, str]]] = []
    for node in root.iter():
        if node.tag.split("}")[-1] != "style" or not node.text:
            continue
        stylesheet = re.sub(r"/\*.*?\*/", "", node.text, flags=re.DOTALL)
        rule_pattern = r"\s*\.([A-Za-z_][\w-]*)\s*\{([^{}]*)\}"
        consumed = 0
        for match in re.finditer(rule_pattern, stylesheet):
            if stylesheet[consumed : match.start()].strip():
                raise ValueError("SVG image resource has unsupported class styles")
            declarations: dict[str, str] = {}
            for declaration in match.group(2).split(";"):
                if not declaration.strip():
                    continue
                if ":" not in declaration:
                    raise ValueError("SVG image resource has invalid class styles")
                property_name, value = declaration.split(":", 1)
                property_name = property_name.strip()
                if "!important" in value.lower():
                    raise ValueError("SVG image resource has unsupported class styles")
                if property_name not in {
                    "fill",
                    "fill-opacity",
                    "opacity",
                    "stroke",
                    "stroke-width",
                    "stroke-opacity",
                    "stroke-linecap",
                    "stroke-linejoin",
                }:
                    raise ValueError("SVG image resource has unsupported class styles")
                declarations[property_name] = value.strip()
            rules.append((match.group(1), declarations))
            consumed = match.end()
        if stylesheet[consumed:].strip():
            raise ValueError("SVG image resource has unsupported class styles")
    if not rules:
        return source
    for node in root.iter():
        class_names = set(node.get("class", "").split())
        for class_name, declarations in rules:
            if class_name in class_names:
                for property_name, value in declarations.items():
                    node.set(property_name, value)
    ET.register_namespace("", "http://www.w3.org/2000/svg")
    return ET.tostring(root, encoding="utf-8")


def _validate_svg_resource_tree(root: ET.Element) -> None:
    stack = [(root, 0)]
    count = 0
    while stack:
        node, depth = stack.pop()
        count += 1
        if count > 10_000:
            raise ValueError("SVG image resource exceeds the element limit")
        if depth > 256:
            raise ValueError("SVG image resource exceeds the nesting limit")
        # A small XML tree can expand without bound through nested <use> links.
        if node.tag.split("}")[-1] in {"script", "foreignObject", "use"}:
            raise ValueError("SVG image resource contains unsupported active content")
        values = [*node.attrib.values(), node.text or ""]
        if any(_svg_external_reference(value) for value in values):
            raise ValueError("SVG image resource cannot load external references")
        if any(
            key.split("}")[-1] == "href" and not value.startswith("#")
            for key, value in node.attrib.items()
        ):
            raise ValueError("SVG image resource cannot load external references")
        stack.extend((child, depth + 1) for child in reversed(node))


def _svg_external_reference(value: str) -> bool:
    if "@import" in value.lower():
        return True
    urls = re.findall(r"url\s*\(([^)]*)\)", value, flags=re.IGNORECASE)
    return bool(re.search(r"url\s*\(", value, flags=re.IGNORECASE)) and (
        not urls or any(not url.strip().strip("\"'").startswith("#") for url in urls)
    )


def _svg_resource_dimensions(root: ET.Element) -> tuple[int, int]:
    view_box = root.get("viewBox", "").replace(",", " ").split()
    if view_box:
        if len(view_box) != 4:
            raise ValueError("SVG image resource has an invalid viewBox")
        _, _, view_width, view_height = (float(value) for value in view_box)
        if not (math.isfinite(view_width) and math.isfinite(view_height)):
            raise ValueError("SVG image resource has a nonfinite viewBox")
        if view_width <= 0 or view_height <= 0:
            raise ValueError("SVG image resource has nonpositive viewBox dimensions")
    else:
        view_width = view_height = 0.0
    intrinsic_width = _svg_pixel_length(root.get("width"))
    intrinsic_height = _svg_pixel_length(root.get("height"))
    width = intrinsic_width if intrinsic_width is not None else view_width
    height = intrinsic_height if intrinsic_height is not None else view_height
    if not (math.isfinite(width) and math.isfinite(height)):
        raise ValueError("SVG image resource has nonfinite dimensions")
    return max(1, int(width)), max(1, int(height))


def _svg_pixel_length(value: str | None) -> float | None:
    if value is None:
        return None
    match = re.fullmatch(
        r"\s*([+-]?(?:\d+(?:\.\d*)?|\.\d+))\s*(px|in|cm|mm|pt|pc)?\s*", value
    )
    if match is None:
        return None
    factors = {
        None: 1.0,
        "px": 1.0,
        "in": 96.0,
        "cm": 96.0 / 2.54,
        "mm": 96.0 / 25.4,
        "pt": 96.0 / 72.0,
        "pc": 16.0,
    }
    return float(match.group(1)) * factors[match.group(2)]


def _resource_limit(value: int, maximum: int, reason: str) -> None:
    if value > maximum:
        raise SchPaintLimitError(
            "limit",
            reason,
            path="/resources",
            detail=f"resource budget {value} exceeds {maximum}",
        )


@dataclass(frozen=True, slots=True)
class InspectedImage:
    """Transient selected source bytes and independently guarded dimensions."""

    data: bytes
    format: SchEmbeddedImageFormat | None
    native_class: str | None
    source_size_px: tuple[int, int]
    svg_root: ET.Element | None


def inspect_embedded_image(raw: bytes) -> InspectedImage:
    """Guard before the existing managed-wrapper selection or size lookup."""
    _resource_limit(len(raw), _MAX_ENCODED_RESOURCE_BYTES, "encoded_resource_limit")
    svg = _embedded_svg_candidate(raw)
    root = _inspect_svg(svg) if svg is not None else None
    payload = decode_sch_embedded_image_payload(raw)
    selected = payload.preferred_data
    selected_format = payload.preferred_format
    if selected_format == SchEmbeddedImageFormat.SVG:
        if root is None:
            raise SchPaintRenderError("render", "unsupported_direct_image_svg")
        size = _managed_svg_size(root)
    else:
        root = None
        size = image_size_px_from_data(selected)
        if size is None:
            raise SchPaintRenderError("render", "unsupported_direct_image_size")
    _check_image_dimensions(*size)
    return InspectedImage(selected, selected_format, payload.native_class, size, root)


def _embedded_svg_candidate(raw: bytes) -> bytes | None:
    if detect_image_format(raw) == SchEmbeddedImageFormat.SVG:
        return raw
    info = parse_bmp_info(raw)
    if info is None or not 0 < info.file_size < len(raw):
        return None
    start = info.file_size + 1
    end = start + raw[info.file_size]
    if end >= len(raw):
        return None
    name = raw[start:end].decode("utf-8", "replace")
    # Discover a possible native XML stream without deciding whether Altium's
    # unchanged wrapper decoder chooses it or the BMP preview.
    return raw[end:] if name == "TSVGImage" else None


class _SvgTree:
    def __init__(self) -> None:
        self.builder = ET.TreeBuilder()
        self.depth = 0
        self.count = 0

    def start(self, name: str, attributes: dict[str, str]) -> None:
        if self.depth > 256:
            raise ValueError("SVG image resource exceeds the depth limit")
        self.count += 1
        if self.count > 10_000:
            raise ValueError("SVG image resource exceeds the element limit")
        self.builder.start(
            _expanded_xml_name(name),
            {_expanded_xml_name(key): value for key, value in attributes.items()},
        )
        self.depth += 1

    def end(self, name: str) -> None:
        self.builder.end(_expanded_xml_name(name))
        self.depth -= 1


def _expanded_xml_name(name: str) -> str:
    return "{" + name if "}" in name else name


def _refuse_xml_declaration(*arguments: object) -> None:
    raise ValueError("SVG image resource cannot contain DTD or entity declarations")


def _refuse_xml_external(*arguments: object) -> int:
    raise ValueError("SVG image resource cannot load external references")


def _inspect_svg(source: bytes) -> ET.Element | None:
    if len(source) > 2_000_000:
        raise ValueError("SVG image resource exceeds the XML size limit")
    tree = _SvgTree()
    parser = expat.ParserCreate(namespace_separator="}")
    parser.StartElementHandler = tree.start
    parser.EndElementHandler = tree.end
    parser.CharacterDataHandler = tree.builder.data
    parser.StartDoctypeDeclHandler = _refuse_xml_declaration
    parser.EntityDeclHandler = _refuse_xml_declaration
    parser.ExternalEntityRefHandler = _refuse_xml_external
    parser.SetParamEntityParsing(expat.XML_PARAM_ENTITY_PARSING_NEVER)
    try:
        parser.Parse(source, True)
    except expat.ExpatError:
        # Ordinary malformed native XML retains the existing preview decision;
        # declaration, active-content and allocation refusals never downgrade.
        return None
    root = tree.builder.close()
    if root.tag.split("}")[-1].lower() != "svg":
        return None
    _validate_svg_resource_tree(root)
    return root


def _managed_svg_size(root: ET.Element) -> tuple[int, int]:
    values = root.get("viewBox", "").replace(",", " ").split()
    if len(values) != 4:
        raise SchPaintRenderError("render", "unsupported_direct_svg_native_bounds")
    axes = [_managed_svg_axis(value) for value in values[2:]]
    return axes[0], axes[1]


def _managed_svg_axis(value: str) -> int:
    # Altium's SVG image width and height use each nonzero Svg.NET float ViewBox
    # axis.
    # The alternative native Bounds route has no qualified direct resolver.
    try:
        number = float(value)
        if not math.isfinite(number):
            raise ValueError("SVG ViewBox axis is nonfinite")
        narrowed = struct.unpack("<f", struct.pack("<f", number))[0]
    except (ValueError, OverflowError, struct.error) as error:
        raise SchPaintRenderError(
            "render", "unsupported_direct_svg_native_bounds"
        ) from error
    if narrowed == 0.0:
        raise SchPaintRenderError("render", "unsupported_direct_svg_native_bounds")
    return int(narrowed)


def _check_image_dimensions(width: int, height: int) -> None:
    if not (0 < width <= 16_384 and 0 < height <= 16_384):
        raise ValueError("image dimensions exceed the Paint IR resource profile")
    _resource_limit(
        width * height * 4, _MAX_DECODED_RESOURCE_BYTES, "decoded_resource_limit"
    )


def prepare_direct_image(source: InspectedImage) -> PreparedRaster:
    """Realize selected source pixels without a final-PNG identity decode."""
    if source.svg_root is not None:
        rgba, width, height = _render_inspected_svg(source)
    else:
        rgba, width, height = _decode_inspected_raster(source)
    return _prepare_direct_rgba(rgba, width, height)


def _decode_inspected_raster(source: InspectedImage) -> tuple[bytes, int, int]:
    if source.format == SchEmbeddedImageFormat.BMP:
        decoded = decode_bmp_rgba(source.data)
        if decoded is not None:
            width, height, rgba = decoded
            return rgba, width, height
    return _decode_source_rgba(source.data)


def _render_inspected_svg(source: InspectedImage) -> tuple[bytes, int, int]:
    from PIL import Image
    import skia

    root = source.svg_root
    if root is None:
        raise SchPaintRenderError("render", "unsupported_direct_image_svg")
    encoded_source = _inline_svg_class_styles(root, source.data)
    # Altium's image item bitmap drawing allocates the SVG image's reported size,
    # independently of intrinsic SVG lengths used by the old generic normalizer.
    width, height = source.source_size_px
    _check_image_dimensions(width, height)
    dom = skia.SVGDOM.MakeFromStream(skia.MemoryStream(encoded_source))
    if dom is None:
        raise ValueError("SVG image resource cannot be decoded")
    dom.setContainerSize(skia.Size.Make(width, height))
    surface = skia.Surface(width, height)
    surface.getCanvas().clear(skia.ColorTRANSPARENT)
    dom.render(surface.getCanvas())
    encoded = surface.makeImageSnapshot().encodeToData()
    if encoded is None:
        raise ValueError("SVG image resource cannot be rasterized")
    with Image.open(io.BytesIO(bytes(encoded))) as image:
        return image.convert("RGBA").tobytes(), width, height


def _prepare_direct_rgba(rgba: bytes, width: int, height: int) -> PreparedRaster:
    from altium_monkey.altium_record_sch__image import _encode_rgba_png

    _check_image_dimensions(width, height)
    decoded = width * height * 4
    if len(rgba) != decoded:
        raise ValueError("image RGBA byte count does not match dimensions")
    identity = semantic_resource_id(width, height, rgba)
    encoded = _encode_rgba_png(rgba, width, height)
    _resource_limit(len(encoded), _MAX_ENCODED_RESOURCE_BYTES, "encoded_resource_limit")
    return PreparedRaster(encoded, width, height, decoded, identity)
