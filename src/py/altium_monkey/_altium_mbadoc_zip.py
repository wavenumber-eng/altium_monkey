"""Raw compressed-stream ZIP rewriter for targeted ``.MbaDoc`` member edits.

Untouched entries are copied as raw compressed payloads without inflating or
re-deflating them, preserving native Windows backslash member names, timestamps,
compression methods, CRCs, and archive comments.
"""

from __future__ import annotations

import struct
import zlib
from collections.abc import Mapping
from dataclasses import dataclass

from ._altium_mbsdoc_zip import (
    METHOD_DEFLATED,
    METHOD_STORED,
    MbsZipError,
    _CENTRAL_SIGNATURE,
    _EOCD_SIGNATURE,
    _EXTRA_ZIP64,
    _LOCAL_SIGNATURE,
    _U16_MAX,
    _U32_MAX,
    _ZIP64_EOCD_SIGNATURE,
    _ZIP64_LOCATOR_SIGNATURE,
    _read_end_record,
    _seek_backwards,
    _zip64_values,
)

_FLAG_DATA_DESCRIPTOR = 0x0008
_LOCAL_HEADER_FMT = "<IHHHHHIIIHH"
_LOCAL_HEADER_SIZE = 30
_CENTRAL_HEADER_FMT = "<IHHHHHHIIIHHHHHII"
_CENTRAL_HEADER_SIZE = 46


@dataclass(frozen=True)
class _RawCentralEntry:
    version_made_by: int
    version_needed: int
    flags: int
    method: int
    mod_time: int
    mod_date: int
    crc: int
    compressed_size: int
    uncompressed_size: int
    disk: int
    internal_attr: int
    external_attr: int
    header_offset: int
    name_bytes: bytes
    extra_bytes: bytes
    comment_bytes: bytes


def _strip_zip64_extra(extra: bytes) -> bytes:
    out = bytearray()
    at = 0
    while len(extra) - at >= 4:
        tag, size = struct.unpack_from("<HH", extra, at)
        end = at + 4 + size
        if end > len(extra):
            out.extend(extra[at:])
            break
        if tag != _EXTRA_ZIP64:
            out.extend(extra[at:end])
        at = end
    return bytes(out)


def _pack_zip64_extra(
    uncompressed: int | None,
    compressed: int | None,
    offset: int | None,
) -> bytes:
    body = bytearray()
    if uncompressed is not None:
        body.extend(struct.pack("<Q", uncompressed))
    if compressed is not None:
        body.extend(struct.pack("<Q", compressed))
    if offset is not None:
        body.extend(struct.pack("<Q", offset))
    if not body:
        return b""
    return struct.pack("<HH", _EXTRA_ZIP64, len(body)) + bytes(body)


def _extract_archive_comment(data: bytes) -> bytes:
    start = len(data) - 18
    if start < 0:
        return b""
    pos = _seek_backwards(data, start, _EOCD_SIGNATURE, 65539)
    if pos is None or pos + 22 > len(data):
        return b""
    comment_len = struct.unpack_from("<H", data, pos + 20)[0]
    return data[pos + 22 : pos + 22 + comment_len]


def _parse_raw_central_directory(data: bytes) -> list[_RawCentralEntry]:
    end = _read_end_record(data)
    at = end.directory
    entries: list[_RawCentralEntry] = []
    while at + _CENTRAL_HEADER_SIZE <= len(data):
        fields = struct.unpack_from(_CENTRAL_HEADER_FMT, data, at)
        if fields[0] != _CENTRAL_SIGNATURE:
            break
        at += _CENTRAL_HEADER_SIZE
        name_len, extra_len, comment_len = fields[10], fields[11], fields[12]
        if at + name_len + extra_len + comment_len > len(data):
            raise MbsZipError("Central Directory is invalid.")
        name_bytes = data[at : at + name_len]
        at += name_len
        extra_bytes = data[at : at + extra_len]
        at += extra_len
        comment_bytes = data[at : at + comment_len]
        at += comment_len
        comp, uncomp, offset, disk = fields[8], fields[9], fields[16], fields[13]
        zip64 = _zip64_values(
            extra_bytes,
            (
                uncomp == _U32_MAX,
                comp == _U32_MAX,
                offset == _U32_MAX,
                disk == _U16_MAX,
            ),
        )
        entries.append(
            _RawCentralEntry(
                version_made_by=fields[1],
                version_needed=fields[2],
                flags=fields[3],
                method=fields[4],
                mod_time=fields[5],
                mod_date=fields[6],
                crc=fields[7],
                compressed_size=comp if zip64[1] is None else zip64[1],
                uncompressed_size=uncomp if zip64[0] is None else zip64[0],
                disk=disk if zip64[3] is None else zip64[3],
                internal_attr=fields[14],
                external_attr=fields[15],
                header_offset=offset if zip64[2] is None else zip64[2],
                name_bytes=name_bytes,
                extra_bytes=extra_bytes,
                comment_bytes=comment_bytes,
            )
        )
    if len(entries) != end.entries:
        raise MbsZipError("Central Directory entry count mismatch.")
    return entries


def _read_local_header_parts(
    data: bytes, entry: _RawCentralEntry
) -> tuple[int, int, bytes, bytes]:
    offset = entry.header_offset
    if offset + _LOCAL_HEADER_SIZE > len(data):
        raise MbsZipError("A local file header is corrupt.")
    fields = struct.unpack_from(_LOCAL_HEADER_FMT, data, offset)
    if fields[0] != _LOCAL_SIGNATURE:
        raise MbsZipError("A local file header is corrupt.")
    name_len, extra_len = fields[9], fields[10]
    header_end = offset + _LOCAL_HEADER_SIZE + name_len + extra_len
    data_end = header_end + entry.compressed_size
    if data_end > len(data):
        raise MbsZipError("A local file header is corrupt.")
    local_name = data[offset + _LOCAL_HEADER_SIZE : offset + _LOCAL_HEADER_SIZE + name_len]
    local_extra = data[
        offset + _LOCAL_HEADER_SIZE + name_len : header_end
    ]
    return fields[1], fields[2], local_name, local_extra


def _clamp32(value: int) -> int:
    return _U32_MAX if value >= _U32_MAX else value


def _build_local_header(
    entry: _RawCentralEntry,
    *,
    version_needed: int,
    flags: int,
    method: int,
    crc: int,
    compressed_size: int,
    uncompressed_size: int,
    local_name: bytes,
    local_extra_clean: bytes,
) -> bytes:
    need_z64 = compressed_size >= _U32_MAX or uncompressed_size >= _U32_MAX
    z64 = _pack_zip64_extra(uncompressed_size, compressed_size, None) if need_z64 else b""
    local_extra = local_extra_clean + z64
    return (
        struct.pack(
            _LOCAL_HEADER_FMT,
            _LOCAL_SIGNATURE,
            max(version_needed, 45) if need_z64 else version_needed,
            flags,
            method,
            entry.mod_time,
            entry.mod_date,
            crc,
            _U32_MAX if need_z64 else compressed_size,
            _U32_MAX if need_z64 else uncompressed_size,
            len(local_name),
            len(local_extra),
        )
        + local_name
        + local_extra
    )


def _build_cd_header(
    entry: _RawCentralEntry,
    *,
    local_offset: int,
    version_needed: int,
    flags: int,
    method: int,
    crc: int,
    compressed_size: int,
    uncompressed_size: int,
) -> bytes:
    cd_z64 = _pack_zip64_extra(
        uncompressed_size if uncompressed_size >= _U32_MAX else None,
        compressed_size if compressed_size >= _U32_MAX else None,
        local_offset if local_offset >= _U32_MAX else None,
    )
    cd_extra = _strip_zip64_extra(entry.extra_bytes) + cd_z64
    return (
        struct.pack(
            _CENTRAL_HEADER_FMT,
            _CENTRAL_SIGNATURE,
            entry.version_made_by,
            max(version_needed, 45) if cd_z64 else version_needed,
            flags,
            method,
            entry.mod_time,
            entry.mod_date,
            crc,
            _clamp32(compressed_size),
            _clamp32(uncompressed_size),
            len(entry.name_bytes),
            len(cd_extra),
            len(entry.comment_bytes),
            0,
            entry.internal_attr,
            entry.external_attr,
            _clamp32(local_offset),
        )
        + entry.name_bytes
        + cd_extra
        + entry.comment_bytes
    )


def _build_local_and_cd_entry(
    entry: _RawCentralEntry,
    *,
    local_offset: int,
    version_needed: int,
    flags: int,
    method: int,
    crc: int,
    compressed_size: int,
    uncompressed_size: int,
    local_name: bytes,
    local_extra_clean: bytes,
) -> tuple[bytes, bytes]:
    local_hdr = _build_local_header(
        entry,
        version_needed=version_needed,
        flags=flags,
        method=method,
        crc=crc,
        compressed_size=compressed_size,
        uncompressed_size=uncompressed_size,
        local_name=local_name,
        local_extra_clean=local_extra_clean,
    )
    cd_hdr = _build_cd_header(
        entry,
        local_offset=local_offset,
        version_needed=version_needed,
        flags=flags,
        method=method,
        crc=crc,
        compressed_size=compressed_size,
        uncompressed_size=uncompressed_size,
    )
    return local_hdr, cd_hdr


def _encode_edited_payload(raw_bytes: bytes, method: int) -> tuple[int, bytes]:
    if method == METHOD_STORED or not raw_bytes:
        return METHOD_STORED, raw_bytes
    if method == METHOD_DEFLATED:
        compressor = zlib.compressobj(level=1, method=zlib.DEFLATED, wbits=-15)
        return METHOD_DEFLATED, compressor.compress(raw_bytes) + compressor.flush()
    raise ValueError(f"Unsupported compression method {method} on edited member")


def _build_eocd(count: int, cd_size: int, cd_offset: int, comment: bytes) -> bytes:
    out = bytearray()
    need_zip64 = count >= _U16_MAX or cd_size >= _U32_MAX or cd_offset >= _U32_MAX
    if need_zip64:
        z64_offset = cd_offset + cd_size
        out.extend(
            struct.pack(
                "<IQHHIIQQQQ",
                _ZIP64_EOCD_SIGNATURE,
                44,
                45,
                45,
                0,
                0,
                count,
                count,
                cd_size,
                cd_offset,
            )
        )
        out.extend(struct.pack("<IIQI", _ZIP64_LOCATOR_SIGNATURE, 0, z64_offset, 1))
    out.extend(
        struct.pack(
            "<IHHHHIIH",
            _EOCD_SIGNATURE,
            0,
            0,
            _U16_MAX if count >= _U16_MAX else count,
            _U16_MAX if count >= _U16_MAX else count,
            _U32_MAX if cd_size >= _U32_MAX else cd_size,
            _U32_MAX if cd_offset >= _U32_MAX else cd_offset,
            len(comment),
        )
    )
    out.extend(comment)
    return bytes(out)


def rewrite_zip_members(data: bytes, edits: Mapping[int, bytes]) -> bytes:
    """Return archive bytes with only ``edits`` replaced and all other entries copied raw."""
    if not edits:
        return data
    entries = _parse_raw_central_directory(data)
    seen_names: set[bytes] = set()
    for entry in entries:
        if entry.name_bytes in seen_names:
            raise ValueError("Duplicate ZIP member names cannot be preserved on rewrite")
        seen_names.add(entry.name_bytes)

    comment = _extract_archive_comment(data)
    body = bytearray()
    central_dir = bytearray()

    for idx, entry in enumerate(entries):
        local_offset = len(body)
        if idx in edits:
            payload = edits[idx]
            method, compressed = _encode_edited_payload(payload, entry.method)
            crc = zlib.crc32(payload) & 0xFFFFFFFF
            flags = entry.flags & ~_FLAG_DATA_DESCRIPTOR
            local_hdr, cd_hdr = _build_local_and_cd_entry(
                entry,
                local_offset=local_offset,
                version_needed=max(entry.version_needed, 20),
                flags=flags,
                method=method,
                crc=crc,
                compressed_size=len(compressed),
                uncompressed_size=len(payload),
                local_name=entry.name_bytes,
                local_extra_clean=b"",
            )
            body.extend(local_hdr)
            body.extend(compressed)
            central_dir.extend(cd_hdr)
        else:
            l_ver, l_flags, l_name, l_extra = _read_local_header_parts(data, entry)
            data_start = (
                entry.header_offset + _LOCAL_HEADER_SIZE + len(l_name) + len(l_extra)
            )
            raw_compressed = data[data_start : data_start + entry.compressed_size]
            clean_flags = (entry.flags | l_flags) & ~_FLAG_DATA_DESCRIPTOR
            local_hdr, cd_hdr = _build_local_and_cd_entry(
                entry,
                local_offset=local_offset,
                version_needed=max(entry.version_needed, l_ver),
                flags=clean_flags,
                method=entry.method,
                crc=entry.crc,
                compressed_size=entry.compressed_size,
                uncompressed_size=entry.uncompressed_size,
                local_name=l_name,
                local_extra_clean=_strip_zip64_extra(l_extra),
            )
            body.extend(local_hdr)
            body.extend(raw_compressed)
            central_dir.extend(cd_hdr)

    cd_offset = len(body)
    body.extend(central_dir)
    body.extend(_build_eocd(len(entries), len(central_dir), cd_offset, comment))
    return bytes(body)
