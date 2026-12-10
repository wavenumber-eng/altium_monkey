"""
Read the embedded board arrays and viewports a PcbDoc stores.

`parse_embedded_boards6_stream` gives the lossless `EmbeddedBoards6/Data`
records. `interpret_embedded_boards` reads each record's typed fields as a
`PcbEmbeddedBoardSource`; it never raises: a field that is absent or cannot
be read is left unset and reported as a diagnostic that names the record.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum, IntEnum
import math
import re
import struct
from collections.abc import Mapping, Sequence

from .altium_pcb_stream_helpers import altium_read_mils_to_internal_units
from .altium_pcb_text_codec import decode_pcb_ansi, decode_pcb_record, encode_pcb_ansi


@dataclass(eq=False, slots=True)
class EmbeddedBoardStreamError(ValueError):
    """Stable failure while decoding EmbeddedBoards6 source records."""

    detail: str


@dataclass(frozen=True, slots=True)
class AltiumPcbEmbeddedBoard:
    """
    One immutable EmbeddedBoards6/Data source record.

    The text fields hold the value Altium reads for each property, the first
    one when a key repeats, matched without case. `raw_fields` keeps those
    pairs in record order and `payload` the record's exact stored bytes.
    `read_payload` is the record whose values Altium reads when it is not
    this one: the previous record's for a zero-length record, Altium's
    default board for a board the Header counts and Data does not hold.
    `stored` is False for such a default board, which has no stored bytes.
    """

    document_path: str
    layer: str
    x: str
    y: str
    x1: str
    y1: str
    x2: str
    y2: str
    rotation: str
    mirror: str
    row_count: str
    column_count: str
    row_spacing: str
    column_spacing: str
    origin_mode: str
    raw_fields: tuple[tuple[str, str], ...]
    payload: bytes = b""
    read_payload: bytes | None = None
    stored: bool = True

    @classmethod
    def from_fields(
        cls,
        fields: tuple[tuple[str, str], ...],
        payload: bytes = b"",
        read_payload: bytes | None = None,
        stored: bool = True,
    ) -> AltiumPcbEmbeddedBoard:
        """Create a record view without interpreting placement semantics."""

        values = _first_values(fields)
        return cls(
            document_path=values.get("DOCUMENTPATH", ""),
            layer=values.get("LAYER", ""),
            x=values.get("X", ""),
            y=values.get("Y", ""),
            x1=values.get("X1", ""),
            y1=values.get("Y1", ""),
            x2=values.get("X2", ""),
            y2=values.get("Y2", ""),
            rotation=values.get("ROTATION", ""),
            mirror=values.get("MIRROR", ""),
            row_count=values.get("ROWCOUNT", ""),
            column_count=values.get("COLCOUNT", ""),
            row_spacing=values.get("ROWSPACING", ""),
            column_spacing=values.get("COLSPACING", ""),
            origin_mode=values.get("ORIGINMODE", ""),
            raw_fields=fields,
            payload=payload,
            read_payload=read_payload,
            stored=stored,
        )

    def _state_signature(self) -> tuple[tuple[str, str], ...]:
        return self.raw_fields


def _first_values(fields: tuple[tuple[str, str], ...]) -> dict[str, str]:
    # Altium reads a PCB property record as one list: the first value of a
    # repeated key wins, and keys match without case.
    values: dict[str, str] = {}
    for key, value in fields:
        values.setdefault(_ascii_upper(key), value)
    return values


def parse_embedded_boards6_stream(data: bytes) -> tuple[AltiumPcbEmbeddedBoard, ...]:
    """
    Frame every length-prefixed CP1252 embedded-board record in Data.

    These are the stored records, whatever the Header counts; which of them
    Altium loads is `read_embedded_boards6_section`'s. A record that is empty
    or holds no ``KEY=VALUE`` pair frames as a record with no fields, kept in
    its place.
    """
    offset = 0
    records: list[AltiumPcbEmbeddedBoard] = []
    # Fewer than 4 bytes after the last record are ignored, and a record whose
    # length runs past the stream is read from the bytes present: Altium opens
    # both with the embedded board intact.
    while offset + 4 <= len(data):
        length = struct.unpack_from("<I", data, offset)[0]
        offset += 4
        payload = data[offset : offset + length]
        offset += length
        records.append(_parse_embedded_board_record(payload))
    return tuple(records)


def _record_text(payload: bytes) -> bytes:
    # As the other PCB property readers do, the record stops at its first
    # NUL; the CR and LF some writers put before it are not part of a value.
    return payload.partition(b"\x00")[0].rstrip(b"\r\n")


def _parse_embedded_board_record(payload: bytes) -> AltiumPcbEmbeddedBoard:
    # A token without "=" or with an empty key is skipped here; a repeated
    # key keeps every pair in `raw_fields`.
    fields: list[tuple[str, str]] = []
    for token in decode_pcb_ansi(_record_text(payload)).split("|"):
        key, separator, value = token.partition("=")
        if separator and key:
            fields.append((key, value))
    return AltiumPcbEmbeddedBoard.from_fields(tuple(fields), bytes(payload))


# ------------------------------------------------------------- typed source


class PcbEmbeddedBoardKind(str, Enum):
    """
    What an EmbeddedBoards6 record is (Altium's viewport test).

    An array places copies of a child board; Altium's fabrication outputs
    skip viewports (Altium's Gerber settings list of embedded boards, the
    IPC-2581 exporter's `GeneratorModule`).
    """

    ARRAY = "array"
    VIEWPORT = "viewport"


class PcbEmbeddedBoardOriginMode(IntEnum):
    """
    Altium's embedded-board origin mode: which child point lands on X, Y.

    Altium's IPC-2581 export places the child board origin on X, Y for mode 0
    and the lower-left of the child outline's bounding rectangle for any other
    value (the EmbeddedBoards6 record notes, "Origin mode").
    """

    # The child Board6 origin.
    BOARD_ORIGIN = 0
    # The child outline's lower-left corner.
    BOTTOM_LEFT = 1


class PcbEmbeddedBoardDiagnosticCode(str, Enum):
    """Why a typed field of an embedded-board record has no value."""

    FIELD_ABSENT = "embedded_board_field_absent"
    FIELD_UNREADABLE = "embedded_board_field_unreadable"
    ORIGIN_MODE_UNCONFIRMED = "embedded_board_origin_mode_unconfirmed"
    # Section level: stored records the Header count leaves unread, and
    # boards it counts beyond the stored records (Altium's default boards).
    RECORDS_IGNORED = "embedded_board_records_ignored"
    RECORDS_BEYOND_DATA = "embedded_board_records_beyond_data"


class PcbEmbeddedBoardDiagnosticSeverity(str, Enum):
    """How much a diagnostic costs the record's placement."""

    ERROR = "error"
    WARNING = "warning"


@dataclass(frozen=True, slots=True)
class PcbEmbeddedBoardDiagnostic:
    """One field of one record that could not be read as Altium stores it."""

    code: PcbEmbeddedBoardDiagnosticCode
    severity: PcbEmbeddedBoardDiagnosticSeverity
    record_index: int
    field: str
    message: str


@dataclass(frozen=True, slots=True)
class PcbEmbeddedBoardViewport:
    """
    The viewport properties every record stores.

    Lengths are internal units (1e-4 mil). `visible_layers` is the stored
    layer-set text. Each value is None when absent or unreadable.
    """

    rect: tuple[int, int, int, int] | None
    scale: float | None
    visible: bool | None
    title: str | None
    title_font_name: str | None
    title_font_size: int | None
    title_font_color: int | None
    visible_layers: str | None


@dataclass(frozen=True, slots=True)
class PcbEmbeddedBoardSource:
    """
    The typed fields of one EmbeddedBoards6 record.

    Coordinates and pitches are Altium internal units (1e-4 mil, signed
    32-bit); the rotation is Altium's double in degrees. A field is None
    when the record does not store it or stores text Altium's reader does
    not take; `diagnostics` names each such field. `cached_extent` (X1..Y2)
    is Altium's saved array rectangle, a cache that placement never reads.
    The transmit flags are TRUE when absent, as Altium saves only FALSE ones.
    `untyped_fields` keeps every other pair, in record order.
    """

    record_index: int
    kind: PcbEmbeddedBoardKind
    is_viewport: bool | None
    document_path: str | None
    placement_layer_token: str | None
    x: int | None
    y: int | None
    rotation_degrees: float | None
    rotation_text: str | None
    mirror: bool | None
    rows: int | None
    columns: int | None
    row_pitch: int | None
    column_pitch: int | None
    origin_mode: int | None
    origin_anchor: PcbEmbeddedBoardOriginMode | None
    transmit_layers: tuple[tuple[int, bool], ...]
    transmit_drill_table: bool | None
    transmit_board_shape: bool | None
    transmit_dimensions: bool | None
    transmit_layer_stack_table: bool | None
    untransmitted_parameters: tuple[str, ...]
    cached_extent: tuple[int, int, int, int] | None
    keepout: bool | None
    viewport: PcbEmbeddedBoardViewport
    untyped_fields: tuple[tuple[str, str], ...]
    diagnostics: tuple[PcbEmbeddedBoardDiagnostic, ...]

    @property
    def reference(self) -> tuple[int, int] | None:
        """X, Y: where the origin-mode anchor of the first copy lands."""
        if self.x is None or self.y is None:
            return None
        return (self.x, self.y)

    @property
    def untransmitted_layers(self) -> tuple[int, ...]:
        """V7 layer ids of the child layers TRANSMITLAYERS leaves out."""
        return tuple(layer for layer, enabled in self.transmit_layers if not enabled)


# The board Altium makes when the Header counts one that Data does not hold,
# with its constructor defaults, as Altium Designer saves it (an
# EmbeddedBoards6 Header counting 2 with no Data, opened and saved again).
ALTIUM_DEFAULT_BOARD_PAYLOAD = (
    b"|SELECTION=FALSE|LAYER=TOP|LOCKED=FALSE|POLYGONOUTLINE=FALSE|USERROUTED=TRUE"
    b"|KEEPOUT=FALSE|UNIONINDEX=0|X1=0mil|Y1=0mil|X2=2000mil|Y2=500mil"
    b"|ROTATION= 0.00000000000000E+0000|ISVIEWPORT=FALSE|VIEWPORTX1=0mil"
    b"|VIEWPORTY1=0mil|VIEWPORTX2=1000mil|VIEWPORTY2=1000mil|VIEWPORTSCALE=1.000"
    b"|VIEWPORTVISIBLE=TRUE|VIEWPORTTITLE=Title|FONTNAME=Arial|FONTSIZE=500000"
    b"|FONTCOLOR=16777215|DOCUMENTPATH=|X=0mil|Y=0mil|ROWSPACING=2500mil"
    b"|COLSPACING=1500mil|ROWCOUNT=1|COLCOUNT=1|MIRROR=FALSE|ORIGINMODE=1\x00"
)


@dataclass(frozen=True, slots=True)
class PcbEmbeddedBoardsSection:
    """
    The boards Altium loads from an EmbeddedBoards6 Header and Data pair.

    `header_count` is the Header's signed count (None without a Header) and
    `stored_records` the records framed in Data. `diagnostics` names the
    stored records left unread and the boards made beyond the stored ones.
    """

    records: tuple[AltiumPcbEmbeddedBoard, ...]
    header_count: int | None
    stored_records: int
    diagnostics: tuple[PcbEmbeddedBoardDiagnostic, ...]


def embedded_boards6_header_count(header: bytes | None) -> int | None:
    """
    The count Altium reads from a section Header: its first four bytes as a
    signed Int32, fewer bytes as the low bytes (the EmbeddedBoards6 record
    notes, "Header count"); None when there is no Header.
    """
    if header is None:
        return None
    if len(header) >= 4:
        return struct.unpack_from("<i", header)[0]
    return int.from_bytes(header, "little")


def read_embedded_boards6_section(
    header: bytes | None, data: bytes | None
) -> PcbEmbeddedBoardsSection:
    """
    The boards Altium loads from the pair; never raises.

    Altium reads a record exactly as many times as the Header counts (0 or
    less, or no Header, is none), whatever Data holds (the same notes). Each
    read takes the next stored
    record; a zero-length record repeats the previous record's values, and a
    board beyond the stored records, or with no Data at all, is Altium's
    default board. Stored records past the count are not read. Altium's own
    open-and-save of each case shows the same boards.
    """
    count = embedded_boards6_header_count(header)
    stored = parse_embedded_boards6_stream(data) if data is not None else ()
    wanted = max(count or 0, 0)
    records: list[AltiumPcbEmbeddedBoard] = []
    previous = ALTIUM_DEFAULT_BOARD_PAYLOAD
    for record in stored[:wanted]:
        read = record.payload if record.payload else previous
        previous = read
        records.append(_loaded_record(record, read))
    default = _default_board()
    records.extend(default for _ in range(wanted - len(records)))
    return PcbEmbeddedBoardsSection(
        records=tuple(records),
        header_count=count,
        stored_records=len(stored),
        diagnostics=_section_diagnostics(count, len(stored), data is not None),
    )


def _loaded_record(
    record: AltiumPcbEmbeddedBoard, read: bytes
) -> AltiumPcbEmbeddedBoard:
    if read is record.payload:
        return record
    values = _parse_embedded_board_record(read)
    return AltiumPcbEmbeddedBoard.from_fields(
        values.raw_fields, payload=record.payload, read_payload=read
    )


def _default_board() -> AltiumPcbEmbeddedBoard:
    values = _parse_embedded_board_record(ALTIUM_DEFAULT_BOARD_PAYLOAD)
    return AltiumPcbEmbeddedBoard.from_fields(
        values.raw_fields,
        payload=b"",
        read_payload=ALTIUM_DEFAULT_BOARD_PAYLOAD,
        stored=False,
    )


def _section_diagnostics(
    count: int | None, stored: int, has_data: bool
) -> tuple[PcbEmbeddedBoardDiagnostic, ...]:
    wanted = max(count or 0, 0)
    counted = "no Header" if count is None else f"Header count {count}"
    if stored > wanted:
        return (
            _section_diagnostic(
                PcbEmbeddedBoardDiagnosticCode.RECORDS_IGNORED,
                wanted,
                "Header",
                f"{counted}: Altium does not read stored "
                f"{_record_span(wanted, stored)}",
            ),
        )
    if wanted > stored and has_data:
        return (
            _section_diagnostic(
                PcbEmbeddedBoardDiagnosticCode.RECORDS_BEYOND_DATA,
                stored,
                "Data",
                f"{counted}, {stored} stored: {_record_span(stored, wanted)} "
                "made as Altium's default board",
            ),
        )
    return ()


def _record_span(first: int, end: int) -> str:
    if end - first == 1:
        return f"record {first}"
    return f"records {first} to {end - 1}"


def _section_diagnostic(
    code: PcbEmbeddedBoardDiagnosticCode, record_index: int, field: str, detail: str
) -> PcbEmbeddedBoardDiagnostic:
    return PcbEmbeddedBoardDiagnostic(
        code=code,
        severity=PcbEmbeddedBoardDiagnosticSeverity.WARNING,
        record_index=record_index,
        field=field,
        message=f"EmbeddedBoards6 {field}: {detail}",
    )


def interpret_embedded_board(
    record: AltiumPcbEmbeddedBoard,
    record_index: int,
) -> PcbEmbeddedBoardSource:
    """Read one record's typed fields; never raises."""

    reader = _FieldReader(_record_fields(record), record_index)
    is_viewport = reader.boolean("ISVIEWPORT", required=False)
    origin_mode = reader.integer("ORIGINMODE", _INT32)
    return PcbEmbeddedBoardSource(
        record_index=record_index,
        kind=PcbEmbeddedBoardKind.VIEWPORT
        if is_viewport
        else PcbEmbeddedBoardKind.ARRAY,
        is_viewport=is_viewport,
        document_path=reader.text("DOCUMENTPATH", required=True),
        placement_layer_token=reader.placement_layer_token(),
        x=reader.length("X"),
        y=reader.length("Y"),
        rotation_degrees=reader.decimal("ROTATION", required=True),
        rotation_text=reader.text("ROTATION", required=False),
        mirror=reader.boolean("MIRROR", required=True),
        rows=reader.integer("ROWCOUNT", _INT32),
        columns=reader.integer("COLCOUNT", _INT32),
        row_pitch=reader.length("ROWSPACING"),
        column_pitch=reader.length("COLSPACING"),
        origin_mode=origin_mode,
        origin_anchor=reader.origin_anchor(origin_mode),
        transmit_layers=reader.transmit_layers(),
        transmit_drill_table=reader.transmit_flag("TRANSMITDRILLTABLE"),
        transmit_board_shape=reader.transmit_flag("TRANSMITBOARDSHAPE"),
        transmit_dimensions=reader.transmit_flag("TRANSMITDIMENSIONS"),
        transmit_layer_stack_table=reader.transmit_flag("TRANSMITLAYERSTACKTABLE"),
        untransmitted_parameters=reader.transmit_parameters(),
        cached_extent=reader.rectangle(("X1", "Y1", "X2", "Y2")),
        keepout=reader.boolean("KEEPOUT", required=False),
        viewport=_viewport(reader),
        untyped_fields=reader.untyped_fields(),
        diagnostics=tuple(reader.diagnostics),
    )


def interpret_embedded_boards(
    records: Sequence[AltiumPcbEmbeddedBoard],
) -> tuple[PcbEmbeddedBoardSource, ...]:
    """Read every record's typed fields, indexed by physical record order."""

    return tuple(
        interpret_embedded_board(record, index) for index, record in enumerate(records)
    )


def _record_fields(record: AltiumPcbEmbeddedBoard) -> tuple[tuple[str, str], ...]:
    # The PCB text codec applies Altium's load rules: the first value of a
    # repeated key, keys without case, and the UNICODE__ sideband of a field
    # (DOCUMENTPATH of a path with characters outside CP1252).
    payload = record.read_payload if record.read_payload is not None else record.payload
    if not payload and record.raw_fields:
        # A record built from fields alone: its pairs are its text.
        payload = encode_pcb_ansi(
            "|".join(f"{key}={value}" for key, value in record.raw_fields)
        )
    return tuple(decode_pcb_record(_record_text(payload)).items())


def _viewport(reader: _FieldReader) -> PcbEmbeddedBoardViewport:
    return PcbEmbeddedBoardViewport(
        rect=reader.rectangle(("VIEWPORTX1", "VIEWPORTY1", "VIEWPORTX2", "VIEWPORTY2")),
        scale=reader.decimal("VIEWPORTSCALE", required=False),
        visible=reader.boolean("VIEWPORTVISIBLE", required=False),
        title=reader.text("VIEWPORTTITLE", required=False),
        title_font_name=reader.text("FONTNAME", required=False),
        title_font_size=reader.integer("FONTSIZE", _INT32, required=False),
        title_font_color=reader.integer("FONTCOLOR", _UINT32, required=False),
        visible_layers=reader.text("VISIBLELAYERS", required=False),
    )


# Python's str.strip() default set differs; this is the ASCII whitespace set.
_ASCII_SPACE = " \t\n\x0c\r"
_INT32 = (-(1 << 31), (1 << 31) - 1)
_UINT32 = (0, (1 << 32) - 1)
_DECIMAL = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?")
_HEX_DIGITS = frozenset("0123456789abcdefABCDEF")
_DECIMAL_DIGITS = frozenset("0123456789")
_LENGTH_SUFFIX = "MIL"
_TRUE = "TRUE"
_FALSE = "FALSE"

# Keys the typed model reads. Their sidebands and the UNICODE marker are
# consumed by the codec; every other pair is kept in `untyped_fields`.
_TYPED_KEYS = frozenset(
    (
        "ISVIEWPORT",
        "DOCUMENTPATH",
        "LAYER",
        "LAYER_V7",
        "X",
        "Y",
        "ROTATION",
        "MIRROR",
        "ROWCOUNT",
        "COLCOUNT",
        "ROWSPACING",
        "COLSPACING",
        "ORIGINMODE",
        "TRANSMITLAYERS",
        "TRANSMITPARAMETERS",
        "TRANSMITDRILLTABLE",
        "TRANSMITBOARDSHAPE",
        "TRANSMITDIMENSIONS",
        "TRANSMITLAYERSTACKTABLE",
        "X1",
        "Y1",
        "X2",
        "Y2",
        "KEEPOUT",
        "VIEWPORTX1",
        "VIEWPORTY1",
        "VIEWPORTX2",
        "VIEWPORTY2",
        "VIEWPORTSCALE",
        "VIEWPORTVISIBLE",
        "VIEWPORTTITLE",
        "FONTNAME",
        "FONTSIZE",
        "FONTCOLOR",
        "VISIBLELAYERS",
    )
)


def _ascii_upper(text: str) -> str:
    return "".join(chr(ord(char) - 32) if "a" <= char <= "z" else char for char in text)


class _FieldReader:
    """Reads typed values from one record's fields and collects diagnostics."""

    def __init__(self, fields: tuple[tuple[str, str], ...], record_index: int) -> None:
        self._fields = fields
        self._values: Mapping[str, str] = _first_values(fields)
        self._record_index = record_index
        self.diagnostics: list[PcbEmbeddedBoardDiagnostic] = []

    def _report(
        self,
        code: PcbEmbeddedBoardDiagnosticCode,
        field: str,
        detail: str,
        *,
        required: bool,
    ) -> None:
        severity = (
            PcbEmbeddedBoardDiagnosticSeverity.ERROR
            if required
            else PcbEmbeddedBoardDiagnosticSeverity.WARNING
        )
        self.diagnostics.append(
            PcbEmbeddedBoardDiagnostic(
                code=code,
                severity=severity,
                record_index=self._record_index,
                field=field,
                message=f"EmbeddedBoards6 record {self._record_index}: {field} {detail}",
            )
        )

    def _stored(self, key: str, *, required: bool) -> str | None:
        value = self._values.get(key)
        if value is None and required:
            self._report(
                PcbEmbeddedBoardDiagnosticCode.FIELD_ABSENT,
                key,
                "is absent",
                required=True,
            )
        return value

    def _unreadable(self, key: str, value: str, what: str, *, required: bool) -> None:
        self._report(
            PcbEmbeddedBoardDiagnosticCode.FIELD_UNREADABLE,
            key,
            f"{value!r} is not {what}",
            required=required,
        )

    def text(self, key: str, *, required: bool) -> str | None:
        return self._stored(key, required=required)

    def placement_layer_token(self) -> str | None:
        # A saved V7 layer token wins over the legacy LAYER text, as Altium
        # reads a textual-layer primitive (the Layer Identity notes, "Textual
        # V7_LAYER tokens").
        for key in ("LAYER_V7", "LAYER"):
            value = self._values.get(key)
            if value is not None and value.strip(_ASCII_SPACE):
                return value.strip(_ASCII_SPACE)
        return None

    def boolean(self, key: str, *, required: bool) -> bool | None:
        value = self._stored(key, required=required)
        if value is None:
            return None
        token = _ascii_upper(value.strip(_ASCII_SPACE))
        if token in (_TRUE, _FALSE):
            return token == _TRUE
        self._unreadable(key, value, "TRUE or FALSE", required=required)
        return None

    def transmit_flag(self, key: str) -> bool | None:
        # Altium saves a transmit flag only when it is FALSE: opened and saved
        # again, a record's TRANSMIT*=TRUE pairs are dropped. Absent is TRUE.
        if self._values.get(key) is None:
            return True
        return self.boolean(key, required=False)

    def integer(
        self,
        key: str,
        bounds: tuple[int, int],
        *,
        required: bool = True,
    ) -> int | None:
        value = self._stored(key, required=required)
        if value is None:
            return None
        number = _delphi_integer(value)
        if number is None or not bounds[0] <= number <= bounds[1]:
            self._unreadable(key, value, "an integer in range", required=required)
            return None
        return number

    def decimal(self, key: str, *, required: bool) -> float | None:
        value = self._stored(key, required=required)
        if value is None:
            return None
        number = _finite_decimal(value)
        if number is None:
            self._unreadable(key, value, "a finite decimal", required=required)
        return number

    def length(self, key: str, *, required: bool = True) -> int | None:
        value = self._stored(key, required=required)
        if value is None:
            return None
        units = _mil_length(value)
        if units is None:
            self._unreadable(key, value, "a length in mil", required=required)
        return units

    def rectangle(
        self, keys: tuple[str, str, str, str]
    ) -> tuple[int, int, int, int] | None:
        x1, y1, x2, y2 = (self.length(key, required=False) for key in keys)
        if x1 is None or y1 is None or x2 is None or y2 is None:
            return None
        return (x1, y1, x2, y2)

    def origin_anchor(
        self, origin_mode: int | None
    ) -> PcbEmbeddedBoardOriginMode | None:
        if origin_mode is None:
            return None
        if origin_mode not in (
            PcbEmbeddedBoardOriginMode.BOARD_ORIGIN,
            PcbEmbeddedBoardOriginMode.BOTTOM_LEFT,
        ):
            self._report(
                PcbEmbeddedBoardDiagnosticCode.ORIGIN_MODE_UNCONFIRMED,
                "ORIGINMODE",
                f"{origin_mode} is not an origin mode Altium defines; the copies "
                "are anchored as Altium anchors an unknown mode, at the bottom "
                "left of the child outline",
                required=False,
            )
        if origin_mode == PcbEmbeddedBoardOriginMode.BOARD_ORIGIN:
            return PcbEmbeddedBoardOriginMode.BOARD_ORIGIN
        return PcbEmbeddedBoardOriginMode.BOTTOM_LEFT

    def transmit_layers(self) -> tuple[tuple[int, bool], ...]:
        value = self._stored("TRANSMITLAYERS", required=False)
        if value is None:
            return ()
        entries: list[tuple[int, bool]] = []
        for token in value.split(","):
            entry = _layer_hash_entry(token)
            if entry is not None:
                entries.append(entry)
            elif not _is_layer_hash_header(token):
                self._unreadable(
                    "TRANSMITLAYERS", token, "a layer=0|1 entry", required=False
                )
        return tuple(entries)

    def transmit_parameters(self) -> tuple[str, ...]:
        value = self._stored("TRANSMITPARAMETERS", required=False)
        if value is None:
            return ()
        names: list[str] = []
        for token in value.split(","):
            cleaned = token.strip(_ASCII_SPACE).lstrip(".")
            if cleaned:
                names.append(cleaned)
        return tuple(names)

    def untyped_fields(self) -> tuple[tuple[str, str], ...]:
        return tuple(
            (key, value)
            for key, value in self._fields
            if _ascii_upper(key) not in _TYPED_KEYS
        )


def _delphi_integer(value: str) -> int | None:
    # An integer property as Altium reads it: optional sign, then decimal
    # digits or hex with a `$` or `0x` prefix (`$10` and `0x10` are 16); `1.0`
    # is not one.
    text = value.strip(_ASCII_SPACE)
    sign = -1 if text.startswith("-") else 1
    if text[:1] in ("+", "-"):
        text = text[1:]
    radix, digits = 10, text
    if text.startswith("$"):
        radix, digits = 16, text[1:]
    elif text[:2] in ("0x", "0X"):
        radix, digits = 16, text[2:]
    allowed = _HEX_DIGITS if radix == 16 else _DECIMAL_DIGITS
    if not digits or not all(char in allowed for char in digits):
        return None
    try:
        return sign * int(digits, radix)
    except ValueError:
        # More decimal digits than Python converts: far outside any range.
        return None


def _finite_decimal(value: str) -> float | None:
    text = value.strip(_ASCII_SPACE)
    if _DECIMAL.fullmatch(text) is None:
        return None
    number = float(text)
    return number if math.isfinite(number) else None


def _mil_length(value: str) -> int | None:
    # Altium saves every embedded-board length as decimal mils with a "mil"
    # suffix. The number is read as Altium's PCB text-coordinate reader reads
    # Board6 lengths (Real48, times 10,000, rounded half to even).
    text = value.strip(_ASCII_SPACE)
    if _ascii_upper(text[-3:]) != _LENGTH_SUFFIX:
        return None
    mils = _finite_decimal(text[:-3])
    if mils is None or not math.isfinite(mils * 10_000.0):
        return None
    try:
        units = altium_read_mils_to_internal_units(mils)
    except (OverflowError, ValueError):
        return None
    return units if _INT32[0] <= units <= _INT32[1] else None


def _layer_hash_entry(token: str) -> tuple[int, bool] | None:
    # A layer hash entry is `<V7 layer id>=<0|1>`.
    key, separator, value = token.partition("=")
    layer = _delphi_integer(key) if separator else None
    if layer is None or not _UINT32[0] <= layer <= _UINT32[1]:
        return None
    flag = value.strip(_ASCII_SPACE)
    if flag not in ("0", "1"):
        return None
    return (layer, flag == "1")


def _is_layer_hash_header(token: str) -> bool:
    # The version and class-name keys head the serialized layer hash (keys
    # that are not layer ids; the EmbeddedBoards6 record notes, "Typed Source
    # fields"); an empty token carries nothing.
    if not token.strip(_ASCII_SPACE):
        return True
    key, separator, _value = token.partition("=")
    name = key.strip(_ASCII_SPACE)
    return bool(separator and name) and _delphi_integer(name) is None


__all__ = (
    "AltiumPcbEmbeddedBoard",
    "EmbeddedBoardStreamError",
    "PcbEmbeddedBoardDiagnostic",
    "PcbEmbeddedBoardDiagnosticCode",
    "PcbEmbeddedBoardDiagnosticSeverity",
    "PcbEmbeddedBoardKind",
    "PcbEmbeddedBoardOriginMode",
    "PcbEmbeddedBoardSource",
    "PcbEmbeddedBoardViewport",
    "interpret_embedded_board",
    "interpret_embedded_boards",
    "ALTIUM_DEFAULT_BOARD_PAYLOAD",
    "PcbEmbeddedBoardsSection",
    "embedded_boards6_header_count",
    "parse_embedded_boards6_stream",
    "read_embedded_boards6_section",
)
