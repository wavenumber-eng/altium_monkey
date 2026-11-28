"""Canonical shared analytic geometry contracts."""

# pyright: reportUnsupportedDunderAll=false

from .generated import *  # noqa: F403
from .generated import __all__ as _generated_all
from .bounds import geometry_bounds

__all__ = (*_generated_all, "geometry_bounds")
