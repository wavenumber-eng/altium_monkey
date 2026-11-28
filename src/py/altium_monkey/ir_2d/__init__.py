"""Canonical retained 2D scene contracts and SVG rendering."""

# pyright: reportUnsupportedDunderAll=false

from .generated import *  # noqa: F403
from .generated import __all__ as _generated_all
from .resources import ResolvedResource, ResourceResolver
from .svg import svg_document_from_ir_2d

__all__ = (
    *_generated_all,
    "ResolvedResource",
    "ResourceResolver",
    "svg_document_from_ir_2d",
)
