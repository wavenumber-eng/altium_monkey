"""Natural image bounds for a detached Standalone library request."""

from __future__ import annotations

from typing import TYPE_CHECKING

from altium_monkey._sch_managed_numeric import unchecked_i32
from altium_monkey.altium_record_sch__sheet import SHEET_SIZES
from altium_monkey.altium_serializer import AltiumSerializer

from ._errors import SchPaintRenderError
from ._producer_images import ImageRequestContext

if TYPE_CHECKING:
    from altium_monkey.altium_schlib import AltiumSchLib


# Altium's library defaults use its internal schematic features in standalone
# mode, with the fresh preferences' imperial unit before any library header
# is loaded.
_STANDALONE_CUSTOM_SIZE_NATIVE = 18_000 * 100_000


def standalone_library_image_context(library: AltiumSchLib) -> ImageRequestContext:
    """Resolve the chosen fresh Standalone state and V5 loaded frame fields."""
    size_x = size_y = _STANDALONE_CUSTOM_SIZE_NATIVE
    portrait = False
    header = library.file_header
    if header is not None:
        serializer = AltiumSerializer()
        style, _ = serializer.read_byte(header, "SheetStyle")
        orientation, _ = serializer.read_byte(header, "WorkspaceOrientation")
        custom, _ = serializer.read_bool(header, "UseCustomSheet")
        if not custom:
            size = SHEET_SIZES.get(style)
            if size is None:
                raise SchPaintRenderError("render", "unsupported_direct_library_style")
            size_x, size_y = size[0] * 100_000, size[1] * 100_000
        portrait = orientation == 1
    # Altium's library import reads CustomX/Y without applying their setters.
    # Display_Unit is imported afterward and cannot change the initial sizes.
    return library_image_context((size_x, size_y), portrait=portrait)


def library_image_context(
    size_native: tuple[int, int], *, portrait: bool
) -> ImageRequestContext:
    """Center the library sheet's actual dimensions, with native integer
    staging."""
    size_x, size_y = size_native
    if portrait:
        size_x, size_y = size_y, size_x
    # Native Int32 halves are exactly representable; int truncates toward zero.
    # The unchecked negation precedes division, including at Int32.MinValue.
    left = int(unchecked_i32(-size_x) / 2) / 10_000
    bottom = int(unchecked_i32(-size_y) / 2) / 10_000
    right = int(size_x / 2) / 10_000
    top = int(size_y / 2) / 10_000
    return ImageRequestContext((left, bottom, right, top))
