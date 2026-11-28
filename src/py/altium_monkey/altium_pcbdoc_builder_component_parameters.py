"""
PrimitiveParameters authoring helpers for `PcbDocBuilder`.

The parser already treats `PrimitiveParameters/Data` as component-owned cached
metadata keyed by component `UNIQUEID`. The builder should use the same model.

Current corpus-backed understanding:

- `PrimitiveParameters/Data` is a flat record list.
- For each component with cached parameters, Altium emits two leading records:
  1. `PRIMITIVEID=<UID> | ID=Component#<n> | APPURTENANCE=System | VARIANTGUID=System | COUNT=0`
  2. `PRIMITIVEID=<UID> | ID=Component#<n> | VARIANTGUID= | COUNT=<param_count>`
- Then follow `param_count` records with `NAME` / `VALUE` pairs.
- `PrimitiveParameters/Header` appears to be `2 * component_group_count`, i.e.
  the count of those two `PRIMITIVEID` records per included component.

What remains partially inferred:

- The exact meaning of `APPURTENANCE` / `VARIANTGUID` beyond the common corpus
  values above.
- Additional per-parameter flags such as `ISIMPORTED`. Altium writes
  `ISIMPORTED=TRUE` for a parameter imported from the schematic and no
  `ISIMPORTED` field otherwise, so authored rows carry none.
"""

from __future__ import annotations

import struct
from collections import OrderedDict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from .altium_pcb_component import AltiumPcbComponent
from .altium_pcb_property_helpers import (
    _build_pcb_parameter_record,
    decode_dxp_parameter_value,
    encode_dxp_parameter_value,
)
from .altium_pcb_text_codec import (
    decode_pcb_record,
    encode_pcb_text_stream,
    trim_pcb_field,
)


@dataclass(frozen=True)
class PcbDocParameterGroup:
    """
    One PrimitiveParameters group as stored: its context records and rows.

    `key` is the context's PRIMITIVEID, or ``#<n>`` for a context whose
    PRIMITIVEID is empty and whose ID is ``Component#<n>``; `source` is the
    group's framed records, written back unchanged while the component's
    parameters are unedited.
    """

    key: str
    rows: tuple[tuple[str, str], ...]
    source: bytes
    context_count: int


def parse_component_parameter_groups(data: bytes) -> list[PcbDocParameterGroup]:
    """
    Read `PrimitiveParameters/Data` into its groups, in stream order.

    Every row is kept, including two with the same name and a row with no
    VALUE (an empty value), as the open path reads them (issue 134 audit
    PY_MISC-044; probe runs 20260928T190000-reader-probes-pcbdoc-b and
    20260928T215740-reader-probes-pcbdoc-rerun). A row before any context
    fails the section in Altium, so the stream then reads as no groups.
    """
    drafts: list[_GroupDraft] = []
    for framed, payload in _parameter_records(data):
        fields = decode_pcb_record(payload)
        if "PRIMITIVEID" in fields:
            key = parameter_context_key(fields)
            if not drafts or drafts[-1].key != key:
                drafts.append(_GroupDraft(key))
            drafts[-1].add_context(framed)
            continue
        if not drafts:
            return []
        drafts[-1].add_row(framed, parameter_row(fields))
    return [draft.group() for draft in drafts]


class _GroupDraft:
    """A parameter group while its records are read."""

    def __init__(self, key: str) -> None:
        self.key = key
        self._rows: list[tuple[str, str]] = []
        self._source = bytearray()
        self._context_count = 0

    def add_context(self, framed: bytes) -> None:
        self._source += framed
        self._context_count += 1

    def add_row(self, framed: bytes, row: tuple[str, str] | None) -> None:
        self._source += framed
        if row is not None:
            self._rows.append(row)

    def group(self) -> PcbDocParameterGroup:
        return PcbDocParameterGroup(
            key=self.key,
            rows=tuple(self._rows),
            source=bytes(self._source),
            context_count=self._context_count,
        )


def parameter_context_key(record: Mapping[str, object]) -> str:
    """The component key of a PrimitiveParameters context record."""
    primitive_id = str(record.get("PRIMITIVEID") or "")
    if primitive_id:
        return primitive_id
    owner = str(record.get("ID") or "")
    prefix, _, number = owner.partition("#")
    # ASCII digits only, as the reader keys them (inventory row PP-A1).
    if prefix.upper() == "COMPONENT" and number.isascii() and number.isdigit():
        return f"#{int(number)}"
    return ""


def parameter_row(record: Mapping[str, object]) -> tuple[str, str] | None:
    """
    One parameter row's name and value, or None for a record with no NAME.

    A row with no VALUE is a parameter with an empty value: Altium keeps it
    and saves it back with ``VALUE=`` (probe run
    20260928T190000-reader-probes-pcbdoc-b). The record reader already
    applied the ``UNICODE__`` rule; the name and value then carry the DXP
    separators.
    """
    name = record.get("NAME")
    if name is None:
        return None
    value = record.get("VALUE")
    return (
        decode_dxp_parameter_value(str(name)),
        decode_dxp_parameter_value("" if value is None else str(value)),
    )


def component_parameter_rows(
    groups: Sequence[PcbDocParameterGroup], unique_id: str, index: int
) -> tuple[tuple[str, str], ...]:
    """
    The rows of the component at ``index`` with ``unique_id``, in order.

    A group whose PRIMITIVEID is empty attaches by its ``Component#<n>`` ID,
    as Altium attaches it (probe run 20260928T190000-reader-probes-pcbdoc-b).
    """
    keys = {unique_id, f"#{index}"} - {""}
    return tuple(row for group in groups if group.key in keys for row in group.rows)


def first_parameter_values(rows: Sequence[tuple[str, str]]) -> dict[str, object]:
    """One value per name, the first row's, as Altium's lookups take it."""
    values: dict[str, object] = {}
    for name, value in rows:
        values.setdefault(name, value)
    return values


def parse_component_parameter_stream(data: bytes) -> dict[str, dict[str, object]]:
    """
    Parse `PrimitiveParameters/Data` into `key -> {name: value}`.

    Each name holds its first row's value; `parse_component_parameter_groups`
    keeps every row.
    """
    rows_by_key: dict[str, list[tuple[str, str]]] = {}
    for group in parse_component_parameter_groups(data):
        rows_by_key.setdefault(group.key, []).extend(group.rows)
    return {key: first_parameter_values(rows) for key, rows in rows_by_key.items()}


def _parameter_records(data: bytes) -> list[tuple[bytes, bytes]]:
    """
    The records of PrimitiveParameters/Data Altium reads, framed and bare.

    Stray bytes too few for a record are ignored and a last record that runs
    past the stream is read from the bytes present. A zero-length record ends
    the section with the records before it kept: Altium raises there
    ('Catastrophic failure') and keeps what it had read (issue 134 audit
    PY_PCBDOC-077, probes 20260928T190000 and 20260928T215740).
    """
    records: list[tuple[bytes, bytes]] = []
    offset = 0
    while offset + 4 <= len(data):
        record_len = struct.unpack_from("<I", data, offset)[0]
        if record_len == 0:
            break
        framed = bytes(data[offset : offset + 4 + record_len])
        payload = framed[4:]
        records.append((framed, payload[:-1] if payload.endswith(b"\0") else payload))
        offset += 4 + record_len
    return records


def build_component_parameter_stream(
    components: Sequence[AltiumPcbComponent],
    source_groups: Sequence[PcbDocParameterGroup] = (),
) -> tuple[bytes, bytes]:
    """
    Build `PrimitiveParameters/Header` and `PrimitiveParameters/Data`.

    The source groups keep their stream order: a group of a component whose
    parameters are unedited, or of no component, is written as stored; an
    edited component gets a new group in place of its first one. Components
    with parameters and no source group follow. A new group is written only
    for a component with a non-empty `parameters` dict and a UNIQUEID.
    """
    owners = _group_owners(components, source_groups)
    data = bytearray()
    context_count = 0
    placed: set[int] = set()
    for group in source_groups:
        owner = owners.get(id(group))
        if owner is None or not _parameters_edited(owner[1], source_groups, owner[0]):
            data += group.source
            context_count += group.context_count
        elif owner[0] not in placed:
            context_count += _append_authored_group(data, owner[0], owner[1])
        if owner is not None:
            placed.add(owner[0])
    for index, component in enumerate(components):
        if index not in placed:
            context_count += _append_authored_group(data, index, component)
    return struct.pack("<I", context_count), bytes(data)


def _group_owners(
    components: Sequence[AltiumPcbComponent],
    source_groups: Sequence[PcbDocParameterGroup],
) -> dict[int, tuple[int, AltiumPcbComponent]]:
    owners: dict[int, tuple[int, AltiumPcbComponent]] = {}
    for index, component in enumerate(components):
        keys = {str(component.unique_id or ""), f"#{index}"} - {""}
        for group in source_groups:
            if group.key in keys:
                owners[id(group)] = (index, component)
    return owners


def _parameters_edited(
    component: AltiumPcbComponent,
    source_groups: Sequence[PcbDocParameterGroup],
    index: int,
) -> bool:
    rows = component_parameter_rows(
        source_groups, str(component.unique_id or ""), index
    )
    return (component.parameters or {}) != first_parameter_values(rows)


def _append_authored_group(
    data: bytearray, index: int, component: AltiumPcbComponent
) -> int:
    """Append a new group for the component; return its context count."""
    unique_id = str(component.unique_id or "").strip()
    if not component.parameters or not unique_id:
        return 0
    component_id = f"Component#{index}"
    param_items = list(component.parameters.items())
    records: list[Mapping[str, object]] = [
        OrderedDict(
            (
                ("PRIMITIVEID", unique_id),
                ("ID", component_id),
                ("APPURTENANCE", "System"),
                ("VARIANTGUID", "System"),
                ("COUNT", "0"),
            )
        ),
        OrderedDict(
            (
                ("PRIMITIVEID", unique_id),
                ("ID", component_id),
                ("VARIANTGUID", ""),
                ("COUNT", str(len(param_items))),
            )
        ),
    ]
    records.extend(_build_parameter_record(name, value) for name, value in param_items)
    # PCB streams use UNICODE__ sidebands, not the schematic %UTF8% sidecars.
    data += encode_pcb_text_stream(records)
    return 2


def _build_parameter_record(name: object, value: object) -> OrderedDict[str, str]:
    """
    Build one authored PcbDoc parameter row as Altium writes it.

    Altium keeps the trimmed name and value (`trim_pcb_field`), stores the
    name with the same DXP separators as the value, and writes no
    `ISIMPORTED` field for a parameter that was not imported.
    """
    record = _build_pcb_parameter_record(
        trim_pcb_field(str(name)), trim_pcb_field(str(value)), imported=None
    )
    record["NAME"] = encode_dxp_parameter_value(record["NAME"])
    return record
