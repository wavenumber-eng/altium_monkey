"""Public schematic Paint IR model and adapters."""

from ._errors import (
    SchPaintDecodeError,
    SchPaintError,
    SchPaintLimitError,
    SchPaintRenderError,
    SchPaintValidationError,
    SchPaintVersionError,
)
from ._context import SchPaintContext
from ._diagnostics import SchPaintDiagnostic, SchPaintReport
from ._model import (
    SchPaintCommand,
    SchPaintGroup,
    SchPaintIR,
    SchPaintPlacement,
    SchPaintResource,
    SchPaintSourceLink,
)
from ._svg import SchPaintSvgOptions, SchPaintSvgRenderer
from ._raster import SchPaintPngOptions, SchPaintPngRenderer
from ._view import SchJunctionColors, SchPaintView

__all__ = (
    "SchPaintCommand",
    "SchPaintContext",
    "SchPaintDecodeError",
    "SchPaintDiagnostic",
    "SchPaintError",
    "SchPaintGroup",
    "SchPaintIR",
    "SchPaintLimitError",
    "SchPaintPlacement",
    "SchPaintPngOptions",
    "SchPaintPngRenderer",
    "SchPaintRenderError",
    "SchPaintReport",
    "SchPaintResource",
    "SchPaintSourceLink",
    "SchPaintSvgOptions",
    "SchPaintSvgRenderer",
    "SchPaintValidationError",
    "SchPaintVersionError",
    "SchJunctionColors",
    "SchPaintView",
)
