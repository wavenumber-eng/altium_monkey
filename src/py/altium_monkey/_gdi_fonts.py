"""Windows' installed TrueType faces through GDI's documented font calls (Rust
``altium_monkey_winfonts``).

The faces are those ``EnumFontFamiliesExW`` lists for ``DEFAULT_CHARSET``:
TrueType outlines only (``TRUETYPE_FONTTYPE``, not ``NTM_PS_OPENTYPE``), the
vertical ``@`` families left out, each family and full name once. A
family's OpenType PostScript (CFF) faces, which Altium does not count, are
listed apart (``family_cff_faces``): the faces it enumerates that are neither
TrueType nor raster whose font data has a ``CFF `` table and no ``glyf``
table. A face's
font data is what ``GetFontData`` gives for it, selected by
``CreateFontIndirectW`` into a memory device context: the whole collection
for a face of a collection (the ``ttcf`` table), else the face's file. The
two font folders are the shell's known folders (``SHGetKnownFolderPath``,
``FOLDERID_Fonts`` and ``FOLDERID_LocalAppData``'s ``Microsoft\\Windows\\Fonts``,
freed with ``CoTaskMemFree``). No other Windows call is made and no
environment variable is read; no file path of a face is asked of Windows: a
face is known by its names and its data. On Linux and macOS there are no
faces and no folders.
"""

from __future__ import annotations

import ctypes
import struct
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

LF_FACESIZE = 32
LF_FULLFACESIZE = 64
DEFAULT_CHARSET = 1
RASTER_FONTTYPE = 0x1
TRUETYPE_FONTTYPE = 0x4
NTM_PS_OPENTYPE = 0x00020000
GDI_ERROR = 0xFFFFFFFF
GGO_NATIVE = 2
# GetFontData's table tag of a collection's header, as GDI takes a tag: its
# four bytes in reading order, little-endian ('ttcf').
_TTCF = int.from_bytes(b"ttcf", "little")
# The tags of a face's PostScript and TrueType outline tables.
_CFF = int.from_bytes(b"CFF ", "little")
_GLYF = int.from_bytes(b"glyf", "little")


@dataclass(frozen=True)
class GdiFace:
    """One installed TrueType face as GDI enumerates it (Rust ``GdiFace``):
    its family (``lfFaceName``, up to 31 characters), full name
    (``elfFullName``), weight, italic, units per em (``ntmSizeEM``) and cell
    height in font units, its Windows ascent plus descent
    (``ntmCellHeight``)."""

    family: str
    full_name: str
    weight: int
    italic: bool
    units_per_em: int
    cell_height: int


@dataclass(frozen=True)
class GdiCffFace:
    """One installed OpenType PostScript (CFF) face as GDI enumerates it,
    kept apart from the TrueType faces (Rust ``GdiCffFace``): its family
    (``lfFaceName``, up to 31 characters), full name (``elfFullName``),
    weight and italic."""

    family: str
    full_name: str
    weight: int
    italic: bool


@dataclass(frozen=True)
class FaceData:
    """A face's font data as ``GetFontData`` gives it (Rust ``FaceData``): a
    whole collection (``collection``, in which the face is found by its full
    name), or the face's file."""

    data: bytes
    collection: bool


@dataclass(frozen=True)
class GdiGlyphWidth:
    """Horizontal extent and advance of one GDI-hinted glyph outline in whole
    GDI pixels (``GetGlyphOutlineW`` with ``GGO_NATIVE``, Rust
    ``GdiGlyphWidth``), truncated toward zero per Altium's ``POINTFX``
    conversion."""

    min_x: int | None
    max_x: int | None
    advance_x: int


if sys.platform == "win32":
    from ctypes import wintypes

    _BYTE = ctypes.c_ubyte

    class _LOGFONTW(ctypes.Structure):
        _fields_ = [
            ("lfHeight", wintypes.LONG),
            ("lfWidth", wintypes.LONG),
            ("lfEscapement", wintypes.LONG),
            ("lfOrientation", wintypes.LONG),
            ("lfWeight", wintypes.LONG),
            ("lfItalic", _BYTE),
            ("lfUnderline", _BYTE),
            ("lfStrikeOut", _BYTE),
            ("lfCharSet", _BYTE),
            ("lfOutPrecision", _BYTE),
            ("lfClipPrecision", _BYTE),
            ("lfQuality", _BYTE),
            ("lfPitchAndFamily", _BYTE),
            ("lfFaceName", wintypes.WCHAR * LF_FACESIZE),
        ]

    class _ENUMLOGFONTEXW(ctypes.Structure):
        _fields_ = [
            ("elfLogFont", _LOGFONTW),
            ("elfFullName", wintypes.WCHAR * LF_FULLFACESIZE),
            ("elfStyle", wintypes.WCHAR * LF_FACESIZE),
            ("elfScript", wintypes.WCHAR * LF_FACESIZE),
        ]

    class _NEWTEXTMETRICW(ctypes.Structure):
        _fields_ = [
            ("tmHeight", wintypes.LONG),
            ("tmAscent", wintypes.LONG),
            ("tmDescent", wintypes.LONG),
            ("tmInternalLeading", wintypes.LONG),
            ("tmExternalLeading", wintypes.LONG),
            ("tmAveCharWidth", wintypes.LONG),
            ("tmMaxCharWidth", wintypes.LONG),
            ("tmWeight", wintypes.LONG),
            ("tmOverhang", wintypes.LONG),
            ("tmDigitizedAspectX", wintypes.LONG),
            ("tmDigitizedAspectY", wintypes.LONG),
            ("tmFirstChar", wintypes.WCHAR),
            ("tmLastChar", wintypes.WCHAR),
            ("tmDefaultChar", wintypes.WCHAR),
            ("tmBreakChar", wintypes.WCHAR),
            ("tmItalic", _BYTE),
            ("tmUnderlined", _BYTE),
            ("tmStruckOut", _BYTE),
            ("tmPitchAndFamily", _BYTE),
            ("tmCharSet", _BYTE),
            ("ntmFlags", wintypes.DWORD),
            ("ntmSizeEM", wintypes.UINT),
            ("ntmCellHeight", wintypes.UINT),
            ("ntmAvgWidth", wintypes.UINT),
        ]

    _PROC = ctypes.WINFUNCTYPE(
        ctypes.c_int,
        ctypes.POINTER(_ENUMLOGFONTEXW),
        ctypes.c_void_p,
        wintypes.DWORD,
        wintypes.LPARAM,
    )

    class _POINT(ctypes.Structure):
        _fields_ = [("x", wintypes.LONG), ("y", wintypes.LONG)]

    class _GLYPHMETRICS(ctypes.Structure):
        _fields_ = [
            ("gmBlackBoxX", wintypes.UINT),
            ("gmBlackBoxY", wintypes.UINT),
            ("gmptGlyphOrigin", _POINT),
            ("gmCellIncX", ctypes.c_short),
            ("gmCellIncY", ctypes.c_short),
        ]

    class _FIXED(ctypes.Structure):
        _fields_ = [("fract", wintypes.WORD), ("value", ctypes.c_short)]

    class _MAT2(ctypes.Structure):
        _fields_ = [
            ("eM11", _FIXED),
            ("eM12", _FIXED),
            ("eM21", _FIXED),
            ("eM22", _FIXED),
        ]

    _IDENTITY_MAT2 = _MAT2(_FIXED(0, 1), _FIXED(0, 0), _FIXED(0, 0), _FIXED(0, 1))

    def _gdi32() -> ctypes.WinDLL:
        gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
        gdi32.CreateCompatibleDC.argtypes = [wintypes.HDC]
        gdi32.CreateCompatibleDC.restype = wintypes.HDC
        gdi32.DeleteDC.argtypes = [wintypes.HDC]
        gdi32.DeleteDC.restype = wintypes.BOOL
        gdi32.EnumFontFamiliesExW.argtypes = [
            wintypes.HDC,
            ctypes.POINTER(_LOGFONTW),
            _PROC,
            wintypes.LPARAM,
            wintypes.DWORD,
        ]
        gdi32.EnumFontFamiliesExW.restype = ctypes.c_int
        gdi32.CreateFontIndirectW.argtypes = [ctypes.POINTER(_LOGFONTW)]
        gdi32.CreateFontIndirectW.restype = wintypes.HFONT
        gdi32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
        gdi32.SelectObject.restype = wintypes.HGDIOBJ
        gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
        gdi32.DeleteObject.restype = wintypes.BOOL
        gdi32.GetFontData.argtypes = [
            wintypes.HDC,
            wintypes.DWORD,
            wintypes.DWORD,
            ctypes.c_void_p,
            wintypes.DWORD,
        ]
        gdi32.GetFontData.restype = wintypes.DWORD
        gdi32.GetGlyphOutlineW.argtypes = [
            wintypes.HDC,
            wintypes.UINT,
            wintypes.UINT,
            ctypes.POINTER(_GLYPHMETRICS),
            wintypes.DWORD,
            ctypes.c_void_p,
            ctypes.POINTER(_MAT2),
        ]
        gdi32.GetGlyphOutlineW.restype = wintypes.DWORD
        return gdi32

    _GDI32 = _gdi32()

    class _GUID(ctypes.Structure):
        _fields_ = [
            ("Data1", wintypes.DWORD),
            ("Data2", wintypes.WORD),
            ("Data3", wintypes.WORD),
            ("Data4", _BYTE * 8),
        ]

    def _guid(text: str) -> _GUID:
        """A GUID from its 8-4-4-4-12 hex text."""
        parts = text.split("-")
        tail = bytes.fromhex(parts[3] + parts[4])
        return _GUID(
            int(parts[0], 16),
            int(parts[1], 16),
            int(parts[2], 16),
            (_BYTE * 8)(*tail),
        )

    # The shell's known folder IDs (KnownFolders.h).
    _FOLDERID_FONTS = _guid("FD228CB7-AE11-4AE3-864C-16F3910AB8FE")
    _FOLDERID_LOCAL_APP_DATA = _guid("F1B32785-6FBA-4FCF-9D55-7B8E7F157091")

    def _known_folder(folder: _GUID) -> Path | None:
        """A known folder's path (SHGetKnownFolderPath, the path freed with
        CoTaskMemFree), where Windows gives it."""
        shell32 = ctypes.WinDLL("shell32")
        ole32 = ctypes.WinDLL("ole32")
        shell32.SHGetKnownFolderPath.argtypes = [
            ctypes.POINTER(_GUID),
            wintypes.DWORD,
            wintypes.HANDLE,
            ctypes.POINTER(ctypes.c_wchar_p),
        ]
        shell32.SHGetKnownFolderPath.restype = ctypes.c_long
        ole32.CoTaskMemFree.argtypes = [ctypes.c_void_p]
        path = ctypes.c_wchar_p()
        result = shell32.SHGetKnownFolderPath(
            ctypes.byref(folder), 0, None, ctypes.byref(path)
        )
        try:
            return Path(path.value) if result == 0 and path.value else None
        finally:
            ole32.CoTaskMemFree(path)

    def _font_folders() -> tuple[Path, ...]:
        folders = [] if (fonts := _known_folder(_FOLDERID_FONTS)) is None else [fonts]
        local = _known_folder(_FOLDERID_LOCAL_APP_DATA)
        if local is not None:
            folders.append(local / "Microsoft" / "Windows" / "Fonts")
        return tuple(folders)

    def _logfont(family: str) -> _LOGFONTW:
        """A LOGFONTW asking for a family (cut to 31 characters) in every
        charset."""
        font = _LOGFONTW()
        font.lfCharSet = DEFAULT_CHARSET
        font.lfFaceName = family[:31]
        return font

    def _enumerate(
        dc: int, family: str
    ) -> list[tuple[str, str, int, bool, int, tuple[int, int, int] | None]]:
        """Every entry EnumFontFamiliesExW gives for a family ("" for one
        entry of each family): family, full name, weight, italic, font type
        and, for a TrueType font, its flags, units per em and cell height."""
        found: list[tuple[str, str, int, bool, int, tuple[int, int, int] | None]] = []

        def collect(
            entry_p: ctypes._Pointer[_ENUMLOGFONTEXW],
            metric_p: int | None,
            font_type: int,
            _lparam: int,
        ) -> int:
            entry = entry_p.contents
            metric = None
            if font_type & TRUETYPE_FONTTYPE and metric_p is not None:
                tm = ctypes.cast(metric_p, ctypes.POINTER(_NEWTEXTMETRICW)).contents
                metric = (int(tm.ntmFlags), int(tm.ntmSizeEM), int(tm.ntmCellHeight))
            logfont = entry.elfLogFont
            found.append(
                (
                    logfont.lfFaceName,
                    entry.elfFullName,
                    int(logfont.lfWeight),
                    bool(logfont.lfItalic),
                    int(font_type),
                    metric,
                )
            )
            return 1

        request = _logfont(family)
        _GDI32.EnumFontFamiliesExW(dc, ctypes.byref(request), _PROC(collect), 0, 0)
        return found

    def _faces(family: str | None) -> list[GdiFace]:
        dc = _GDI32.CreateCompatibleDC(None)
        if not dc:
            return []
        try:
            if family is None:
                families: list[str] = []
                for name, *_ in _enumerate(dc, ""):
                    if not name.startswith("@") and name not in families:
                        families.append(name)
            else:
                families = [family]
            seen: set[tuple[str, str]] = set()
            faces: list[GdiFace] = []
            for name in families:
                for found, full, weight, italic, _type, metric in _enumerate(dc, name):
                    if (
                        metric is None
                        or metric[0] & NTM_PS_OPENTYPE
                        or found.startswith("@")
                    ):
                        continue
                    if (found, full) in seen:
                        continue
                    seen.add((found, full))
                    faces.append(
                        GdiFace(found, full, weight, italic, metric[1], metric[2])
                    )
            return faces
        finally:
            _GDI32.DeleteDC(dc)

    def _cff_faces(family: str) -> list[GdiCffFace]:
        dc = _GDI32.CreateCompatibleDC(None)
        if not dc:
            return []
        try:
            entries = _enumerate(dc, family)
        finally:
            _GDI32.DeleteDC(dc)
        seen: set[tuple[str, str]] = set()
        faces: list[GdiCffFace] = []
        for found, full, weight, italic, font_type, metric in entries:
            truetype = metric is not None and not metric[0] & NTM_PS_OPENTYPE
            if truetype or font_type & RASTER_FONTTYPE or found.startswith("@"):
                continue
            if (found, full) in seen:
                continue
            seen.add((found, full))
            face = GdiCffFace(found, full, weight, italic)
            if _selected(face.family, weight, italic, _has_cff_outlines):
                faces.append(face)
        return faces

    def _has_table(dc: int, tag: int) -> bool:
        """Whether the font selected in ``dc`` has the table ``tag``."""
        return _GDI32.GetFontData(dc, tag, 0, None, 0) not in (0, GDI_ERROR)

    def _has_cff_outlines(dc: int) -> bool:
        return _has_table(dc, _CFF) and not _has_table(dc, _GLYF)

    def _selected_at_height[T](
        family: str,
        height: int,
        weight: int,
        italic: bool,
        read: Callable[[int], T | None],
    ) -> T | None:
        """``read`` of a memory device context with the font of ``family``,
        ``height``, ``weight`` and ``italic`` selected (CreateFontIndirectW),
        deleted after."""
        dc = _GDI32.CreateCompatibleDC(None)
        if not dc:
            return None
        request = _logfont(family)
        request.lfHeight = height
        request.lfWeight = weight
        request.lfItalic = int(italic)
        font = _GDI32.CreateFontIndirectW(ctypes.byref(request))
        if not font:
            _GDI32.DeleteDC(dc)
            return None
        earlier = _GDI32.SelectObject(dc, font)
        try:
            return read(dc)
        finally:
            _GDI32.SelectObject(dc, earlier)
            _GDI32.DeleteObject(font)
            _GDI32.DeleteDC(dc)

    def _selected[T](
        family: str, weight: int, italic: bool, read: Callable[[int], T | None]
    ) -> T | None:
        return _selected_at_height(family, 0, weight, italic, read)

    def _font_data(dc: int, table: int) -> bytes | None:
        """The font data of ``table`` (0 for the face's file) of the font
        selected in ``dc``, where GDI gives it."""
        size = _GDI32.GetFontData(dc, table, 0, None, 0)
        if size in (0, GDI_ERROR):
            return None
        buffer = ctypes.create_string_buffer(size)
        read = _GDI32.GetFontData(dc, table, 0, buffer, size)
        return buffer.raw if read == size else None

    def _face_data(face: GdiFace) -> FaceData | None:
        return _selected(face.family, face.weight, face.italic, _data_of)

    def _data_of(dc: int) -> FaceData | None:
        collection = _font_data(dc, _TTCF)
        if collection is not None:
            return FaceData(collection, True)
        whole = _font_data(dc, 0)
        return None if whole is None else FaceData(whole, False)

    def _polygon_xs(raw: bytes, pos: int, end: int) -> list[int]:
        """Truncated ``POINTFX.x`` values of one ``TTPOLYGONHEADER`` record."""
        xs = [int(struct.unpack_from("<i", raw, pos + 8)[0] / 65536.0)]
        cpos = pos + 16
        while cpos + 4 <= end:
            count = struct.unpack_from("<H", raw, cpos + 2)[0]
            cpos += 4
            curve_bytes = count * 8
            if cpos + curve_bytes > end:
                break
            xs.extend(
                int(struct.unpack_from("<i", raw, cpos + idx * 8)[0] / 65536.0)
                for idx in range(count)
            )
            cpos += curve_bytes
        return xs

    def _native_outline_x_bounds(raw: bytes) -> tuple[int, int] | None:
        """Minimum and maximum truncated ``POINTFX.x`` across a ``GGO_NATIVE``
        polygon buffer (``TTPOLYGONHEADER`` + ``TTPOLYCURVE``)."""
        xs: list[int] = []
        pos = 0
        total = len(raw)
        while pos + 16 <= total:
            cb = struct.unpack_from("<I", raw, pos)[0]
            if cb < 16 or pos + cb > total:
                break
            xs.extend(_polygon_xs(raw, pos, pos + cb))
            pos += cb
        return (min(xs), max(xs)) if xs else None

    def _single_glyph_width(dc: int, code_unit: int) -> GdiGlyphWidth:
        gm = _GLYPHMETRICS()
        size = _GDI32.GetGlyphOutlineW(
            dc,
            code_unit,
            GGO_NATIVE,
            ctypes.byref(gm),
            0,
            None,
            ctypes.byref(_IDENTITY_MAT2),
        )
        if size == GDI_ERROR:
            return GdiGlyphWidth(None, None, 0)
        if size == 0:
            return GdiGlyphWidth(None, None, int(gm.gmCellIncX))
        buf = ctypes.create_string_buffer(size)
        read = _GDI32.GetGlyphOutlineW(
            dc,
            code_unit,
            GGO_NATIVE,
            ctypes.byref(gm),
            size,
            buf,
            ctypes.byref(_IDENTITY_MAT2),
        )
        if read == GDI_ERROR:
            return GdiGlyphWidth(None, None, 0)
        bounds = _native_outline_x_bounds(buf.raw[:read])
        if bounds is None:
            return GdiGlyphWidth(None, None, int(gm.gmCellIncX))
        return GdiGlyphWidth(bounds[0], bounds[1], int(gm.gmCellIncX))

    def _glyph_widths(
        family: str,
        pixel_height: int,
        weight: int,
        italic: bool,
        chars: str,
    ) -> dict[str, GdiGlyphWidth] | None:
        if pixel_height <= 0 or any(ord(ch) > 0xFFFF for ch in chars):
            return None

        def read(dc: int) -> dict[str, GdiGlyphWidth]:
            out: dict[str, GdiGlyphWidth] = {}
            for ch in chars:
                if ch not in out:
                    out[ch] = _single_glyph_width(dc, ord(ch))
            return out

        return _selected_at_height(family, pixel_height, weight, italic, read)

else:

    def _faces(family: str | None) -> list[GdiFace]:
        return []

    def _face_data(face: GdiFace) -> FaceData | None:
        return None

    def _cff_faces(family: str) -> list[GdiCffFace]:
        return []

    def _font_folders() -> tuple[Path, ...]:
        return ()

    def _glyph_widths(
        family: str,
        pixel_height: int,
        weight: int,
        italic: bool,
        chars: str,
    ) -> dict[str, GdiGlyphWidth] | None:
        return None


def font_folders() -> tuple[Path, ...]:
    """Windows' font folders: all users' (FOLDERID_Fonts), then the current
    user's (FOLDERID_LocalAppData's Microsoft\\Windows\\Fonts), as the shell
    gives them (Rust ``font_folders``); none on Linux and macOS."""
    return _font_folders()


def installed_truetype_faces() -> tuple[GdiFace, ...]:
    """Every installed TrueType face, family by family in GDI's order (Rust
    ``installed_truetype_faces``); none on Linux and macOS."""
    return tuple(_faces(None))


def family_faces(family: str) -> tuple[GdiFace, ...]:
    """The installed TrueType faces of one family, as
    ``installed_truetype_faces`` lists them (Rust ``family_faces``)."""
    return tuple(_faces(family))


def family_cff_faces(family: str) -> tuple[GdiCffFace, ...]:
    """The installed OpenType PostScript (CFF) faces of one family (Rust
    ``family_cff_faces``): the faces EnumFontFamiliesExW gives for it that
    are neither TrueType nor raster (an OpenType PostScript face enumerates
    with neither type), or TrueType with NTM_PS_OPENTYPE, whose font data,
    the face selected by its family, weight and italic, has a ``CFF `` table
    and no ``glyf`` table; each family and full name once. None on Linux and
    macOS."""
    return tuple(_cff_faces(family))


def face_data(face: GdiFace) -> FaceData | None:
    """A face's font data (Rust ``face_data``); none where GDI gives none,
    and on Linux and macOS."""
    return _face_data(face)


def gdi_glyph_widths(
    family: str,
    pixel_height: int,
    weight: int,
    italic: bool,
    chars: str,
) -> dict[str, GdiGlyphWidth] | None:
    """Horizontal extent and advance of each unique BMP character in ``chars``
    measured by Windows GDI ``GetGlyphOutlineW(GGO_NATIVE)`` at positive cell
    height ``pixel_height``, ``weight`` and ``italic`` (Rust
    ``gdi_glyph_widths``); none on non-Windows or outside the BMP."""
    return _glyph_widths(family, pixel_height, weight, italic, chars)
