"""pcb-svg's document shell (plan fab-view-unified, step svg V4b): the root
element, title, enrichment metadata and scene group around an output's
fragments, on its frame (``pcb_svg_frame``).

The root states the frame's size scaled for display, its view box, the
fixed stage and grouping of pcb-svg's wire contract, the enrichment schema,
whether the scene is mirrored and the board's centroid, then the caller's
``data-*`` attributes. A mirrored scene reflects about the canvas's middle.
"""

from __future__ import annotations

import html
import json
from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING

from .pcb_svg_frame import ENRICHMENT_METADATA_ID, ENRICHMENT_SCHEMA, format_number

if TYPE_CHECKING:
    from .pcb_svg_frame import SvgFrame

INCOMPLETE_MARKER = (
    "<desc>Incomplete rendering; diagnostics were reported. See source warnings.</desc>"
)
_SVG_NAMESPACE = "http://www.w3.org/2000/svg"
_INKSCAPE_NAMESPACE = "http://www.inkscape.org/namespaces/inkscape"


def svg_document(
    frame: SvgFrame,
    fragments: Sequence[str],
    *,
    title: str,
    group_id: str,
    metadata: Mapping[str, object] | None,
    root_attributes: Mapping[str, str],
    view_box_mm: tuple[float, float, float, float] | None,
) -> str:
    """One output's document: the frame's root and title, its metadata
    where the frame's options ask for it, then ``fragments`` in the scene
    group ``group_id``."""

    lines = [_opening(frame, root_attributes, view_box_mm)]
    if frame.unavailable or any(INCOMPLETE_MARKER in item for item in fragments):
        lines.append(INCOMPLETE_MARKER)
    lines.append(f"<title>{html.escape(title)}</title>")
    if frame.options.metadata and metadata is not None:
        text = json.dumps(dict(metadata), sort_keys=True, separators=(",", ":"))
        lines.append(
            f'<metadata id="{ENRICHMENT_METADATA_ID}" data-schema="{ENRICHMENT_SCHEMA}">'
            + html.escape(text, quote=False)
            + "</metadata>"
        )
    lines.append(_scene_opening(frame, group_id))
    lines.extend(fragments)
    lines.extend(("</g>", "</svg>"))
    return "\n".join(lines) + "\n"


def _opening(
    frame: SvgFrame,
    root_attributes: Mapping[str, str],
    view_box_mm: tuple[float, float, float, float] | None,
) -> str:
    scale = frame.options.scale if frame.options.scale > 0 else 1.0
    width, height = frame.width_mm, frame.height_mm
    parts = [
        f'xmlns="{_SVG_NAMESPACE}"',
        f'width="{frame.fmt(width * scale)}"',
        f'height="{frame.fmt(height * scale)}"',
    ]
    if view_box_mm is None:
        parts.append(f'viewBox="0 0 {frame.fmt(width)} {frame.fmt(height)}"')
    values = _root_values(frame) if frame.options.metadata else {"version": "1.1"}
    for key, value in (*values.items(), *root_attributes.items()):
        parts.append(f'{key}="{html.escape(value, quote=True)}"')
    if view_box_mm is not None:
        parts.append(f'viewBox="{" ".join(frame.fmt(value) for value in view_box_mm)}"')
    parts.append(f'xmlns:inkscape="{_INKSCAPE_NAMESPACE}"')
    return "<svg " + " ".join(parts) + ">"


def _root_values(frame: SvgFrame) -> dict[str, str]:
    """The root's own attributes: pcb-svg's fixed stage and grouping, the
    enrichment schema, the mirror and the board's centroid."""

    values = {
        "version": "1.1",
        "data-stage": "viz",
        "data-group-mode": "layer",
        "data-enrichment-schema": ENRICHMENT_SCHEMA,
        "data-mirror-x": "true" if frame.options.mirror else "false",
    }
    centroid = frame.board.centroid_mils
    relative = frame.board.centroid_relative_mils()
    if centroid is not None and relative is not None:
        values["data-board-centroid-x-mils"] = frame.fmt(centroid[0])
        values["data-board-centroid-y-mils"] = frame.fmt(centroid[1])
        values["data-board-centroid-origin-x-mils"] = frame.fmt(relative[0])
        values["data-board-centroid-origin-y-mils"] = frame.fmt(relative[1])
    return values


def _scene_opening(frame: SvgFrame, group_id: str) -> str:
    transform = (
        f' transform="matrix(-1 0 0 1 {format_number(frame.width_mm, frame.precision)} 0)"'
        if frame.options.mirror
        else ""
    )
    escaped = (
        html.escape(group_id, quote=True)
        .replace("\t", "&#9;")
        .replace("\n", "&#10;")
        .replace("\r", "&#13;")
    )
    return f'<g id="{escaped}"{transform}>'
