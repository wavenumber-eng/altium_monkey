"""Gerber writers: a Fab view's answers lowered to Gerber.

``write_gerber`` and ``write_gerber_profile`` lower one layer key and the
profile film of a Fab view (``FabView``, or one read back from its dump),
with the writer's keywords of ``GerberOptions``. ``Fab.to_gerbers`` writes
a board's whole Gerber set.
"""

from ._lowering import GerberLayerImage, write_gerber
from ._profile import write_gerber_profile

__all__ = (
    "GerberLayerImage",
    "write_gerber",
    "write_gerber_profile",
)
