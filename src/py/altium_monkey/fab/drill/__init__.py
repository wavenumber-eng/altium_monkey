"""NC drill writers: the closed set's holes lowered to Excellon, in Altium's
file set.

``write_nc_drill`` lowers a Fab view (``FabView``, or one read back from
its dump): its holes as their ``drill`` states, its counterholes and its
board-edge rout. ``Fab.to_nc_drill`` writes a board's set.
"""

from ._lowering import (
    DrillHole,
    DrillOptions,
    DrillRout,
    HoleKind,
    NcDrillFile,
    NcDrillSet,
    write_nc_drill,
)

__all__ = (
    "DrillHole",
    "DrillOptions",
    "DrillRout",
    "HoleKind",
    "NcDrillFile",
    "NcDrillSet",
    "write_nc_drill",
)
