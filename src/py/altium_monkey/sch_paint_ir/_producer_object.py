"""Direct context-independent schematic object preparation."""

from __future__ import annotations

from altium_monkey.altium_record_sch__line import AltiumSchLine

from ._errors import SchPaintRenderError
from ._model import SchPaintIR
from ._producer import SceneBuilder
from ._producer_line_native import emit_line


def produce_detached_line(source: AltiumSchLine) -> SchPaintIR:
    """Realize an ordinary native line without owner or portable identity."""
    if type(source) is not AltiumSchLine:
        raise SchPaintRenderError("render", "missing_source_context")
    builder = SceneBuilder._for_owned_producer(
        _source_kind="object", _viewport_mil=None
    )
    builder.begin("root")
    builder.begin("source")
    emit_line(builder, source)
    builder.end()
    builder.end()
    return builder._finish_owned_producer()
