"""ZIP archive reader for MbsDoc containers, following .NET's ``ZipArchive``.

Altium opens an MbsDoc with .NET 8.0.15 ``new ZipArchive(stream,
ZipArchiveMode.Read)``, so this reader applies the same rules:

- the end record is searched backwards from 18 bytes before the end of the
  file (Altium's seek backwards to signature), and a ZIP64 end record is
  read when the classic record holds a 0xFFFF / 0xFFFFFFFF sentinel;
- the central directory starts at its stored offset and is read until an
  entry lacks the ``PK 01 02`` signature; the entry count must equal the end
  record's (``ZipArchive.ReadCentralDirectory``), and the directory size
  field is never read;
- every name decodes as UTF-8 with U+FFFD for invalid bytes, whatever the
  UTF-8 flag says; only a ZIP64 extra field is interpreted;
- a member opens when its method is stored, deflate, or Deflate64, its disk
  is the archive's, and its local header and data lie inside the file
  (``ZipArchiveEntry.IsOpenable``); the local name, the flags, and the CRC-32
  are never checked;
- stored data is the compressed size in bytes; deflate output stops at the
  declared uncompressed size or at the end of the deflate stream, whichever
  comes first, and a truncated stream yields what it held.

Every problem is a ``MbsZipError``; nothing else is raised for malformed
bytes.
"""

from __future__ import annotations

import struct
import zlib
from dataclasses import dataclass

_EOCD_SIGNATURE = 0x06054B50
_ZIP64_LOCATOR_SIGNATURE = 0x07064B50
_ZIP64_EOCD_SIGNATURE = 0x06064B50
_CENTRAL_SIGNATURE = 0x02014B50
_LOCAL_SIGNATURE = 0x04034B50
_EOCD_SIZE = 22
_CENTRAL_SIZE = 46
# SeekBackwardsToSignature reads 32-byte blocks while at most this many bytes
# have been read (65539 for the end record, 4 for the ZIP64 locator).
_SEARCH_BLOCK = 32
_EOCD_SEARCH_LIMIT = 65539
_LOCATOR_SEARCH_LIMIT = 4

METHOD_STORED = 0
METHOD_DEFLATED = 8
METHOD_DEFLATE64 = 9
# BZip2 and LZMA get their own refusal message from .NET.
_NAMED_UNSUPPORTED = {12: "BZip2", 14: "LZMA"}

_U16_MAX = 0xFFFF
_U32_MAX = 0xFFFFFFFF
_I64_MAX = 2**63 - 1
_EXTRA_ZIP64 = 0x0001
_UNIX_PLATFORM = 3


class MbsZipError(Exception):
    """The archive, or one member of it, cannot be read."""


class _EndOfStream(Exception):
    """A read ran past the end of the archive (.NET EndOfStreamException)."""


@dataclass
class ZipEntry:
    """One central directory entry.

    Attributes:
        raw_name: Stored name decoded as UTF-8 (U+FFFD for invalid bytes).
        platform: The high byte of "version made by" (3 is Unix).
    """

    raw_name: str
    platform: int
    flags: int
    method: int
    crc: int
    compressed_size: int
    size: int
    header_offset: int
    disk: int

    @property
    def file_name(self) -> str:
        """``ZipArchiveEntry.Name``: the text after the last ``/``, or for any
        platform but Unix after the last ``\\``, ``/``, or ``:``."""
        separators = "/" if self.platform == _UNIX_PLATFORM else "\\/:"
        cut = max(self.raw_name.rfind(separator) for separator in separators)
        return self.raw_name[cut + 1 :]


class _Reader:
    """Little-endian reads over the archive bytes; short reads raise."""

    def __init__(self, data: bytes, at: int = 0) -> None:
        self.data = data
        self.at = at

    def take(self, length: int) -> bytes:
        chunk = self.data[self.at : self.at + length]
        if len(chunk) != length:
            raise _EndOfStream
        self.at += length
        return chunk

    def u16(self) -> int:
        return int.from_bytes(self.take(2), "little")

    def u32(self) -> int:
        return int.from_bytes(self.take(4), "little")

    def u64(self) -> int:
        return int.from_bytes(self.take(8), "little")

    def some(self, length: int) -> bytes:
        """``BinaryReader.ReadBytes``: up to ``length`` bytes, fewer at the end."""
        chunk = self.data[self.at : self.at + length]
        self.at += len(chunk)
        return chunk


def _seek_backwards(data: bytes, start: int, signature: int, limit: int) -> int | None:
    """Altium's seek backwards to signature from ``start``: the highest
    position below it where ``signature`` starts, within the blocks read."""
    blocks = limit // _SEARCH_BLOCK + 1
    lowest = max(0, start - blocks * _SEARCH_BLOCK)
    wanted = signature.to_bytes(4, "little")
    found = data.rfind(wanted, lowest, start)
    return None if found < 0 else found


@dataclass
class _EndRecord:
    disk: int
    entries: int
    directory: int


def _read_end_record(data: bytes) -> _EndRecord:
    """``ZipArchive.ReadEndOfCentralDirectory``."""
    try:
        return _end_record(data)
    except _EndOfStream:
        raise MbsZipError("Central Directory corrupt.") from None


def _end_record(data: bytes) -> _EndRecord:
    start = len(data) - 18
    if start < 0:
        raise MbsZipError("Central Directory corrupt.")
    position = _seek_backwards(data, start, _EOCD_SIGNATURE, _EOCD_SEARCH_LIMIT)
    if position is None:
        raise MbsZipError("End of Central Directory record could not be found.")
    reader = _Reader(data, position + 4)
    disk, directory_disk, entries_here, entries = (reader.u16() for _ in range(4))
    reader.u32()  # directory size: never used by .NET
    directory = reader.u32()
    if disk != directory_disk or entries_here != entries:
        raise MbsZipError("Split or spanned archives are not supported.")
    end = _EndRecord(disk, entries, directory)
    if _U16_MAX in (disk, entries) or directory == _U32_MAX:
        _read_zip64_end_record(data, position, end)
    if end.directory > len(data):
        raise MbsZipError(
            "The central directory offset is past the end of the archive."
        )
    return end


def _read_zip64_end_record(data: bytes, position: int, end: _EndRecord) -> None:
    """``ZipArchive.TryReadZip64EndOfCentralDirectory``."""
    start = position - 16
    if start < 0:
        raise MbsZipError("Central Directory corrupt.")
    locator = _seek_backwards(
        data, start, _ZIP64_LOCATOR_SIGNATURE, _LOCATOR_SEARCH_LIMIT
    )
    if locator is None:
        return
    reader = _Reader(data, locator + 8)
    record_at = reader.u64()
    if record_at > _I64_MAX:
        raise MbsZipError("The ZIP64 end record offset is too large.")
    record = _Reader(data, record_at)
    if record.u32() != _ZIP64_EOCD_SIGNATURE:
        raise MbsZipError("Zip64 end of central directory record not where expected.")
    record.take(12)  # record size, version made by, version needed
    disk = record.u32()
    record.u32()  # disk with the directory
    entries_here, entries = record.u64(), record.u64()
    record.u64()  # directory size
    directory = record.u64()
    if entries > _I64_MAX or directory > _I64_MAX:
        raise MbsZipError("A ZIP64 end record field is too large.")
    if entries != entries_here:
        raise MbsZipError("Split or spanned archives are not supported.")
    end.disk, end.entries, end.directory = disk, entries, directory


def _zip64_values(
    extra: bytes, wanted: tuple[bool, bool, bool, bool]
) -> list[int | None]:
    """``Zip64ExtraField.GetJustZip64Block``: the first 0x0001 field supplies
    the uncompressed size, compressed size, local header offset, and start
    disk whose 32-bit (or 16-bit) values were sentinels, in that order."""
    at = 0
    while len(extra) - at >= 4:
        tag, size = struct.unpack_from("<HH", extra, at)
        at += 4
        if len(extra) - at < size:
            break
        body = extra[at : at + size]
        at += size
        if tag == _EXTRA_ZIP64:
            return _zip64_block(body, wanted)
    return [None, None, None, None]


def _zip64_block(
    body: bytes, wanted: tuple[bool, bool, bool, bool]
) -> list[int | None]:
    values: list[int | None] = [None, None, None, None]
    size = len(body)
    if size < 8:
        return values
    full = size >= 28
    at = 0
    for slot, width in enumerate((8, 8, 8, 4)):
        if at > size - width:
            return values
        if wanted[slot]:
            values[slot] = int.from_bytes(
                body[at : at + width], "little", signed=width == 8
            )
            at += width
        elif full:
            at += width
    if any(value is not None and value < 0 for value in values[:3]):
        raise MbsZipError("A ZIP64 extra field value is too large.")
    return values


def _read_central_entry(reader: _Reader) -> ZipEntry | None:
    """``ZipCentralDirectoryFileHeader.TryReadBlock``: None when the next
    block is not a central directory entry."""
    if reader.u32() != _CENTRAL_SIGNATURE:
        return None
    _, platform = reader.take(2)
    reader.u16()  # version needed
    flags, method = reader.u16(), reader.u16()
    reader.u32()  # modification time
    crc, compressed, size = reader.u32(), reader.u32(), reader.u32()
    name_length, extra_length, comment_length = reader.u16(), reader.u16(), reader.u16()
    disk = reader.u16()
    reader.take(6)  # attributes
    offset = reader.u32()
    name = reader.some(name_length)
    extra_start = reader.at
    extra = reader.data[extra_start : extra_start + extra_length]
    wanted = (
        size == _U32_MAX,
        compressed == _U32_MAX,
        offset == _U32_MAX,
        disk == _U16_MAX,
    )
    zip64 = _zip64_values(extra, wanted)
    reader.at = extra_start
    reader.take(extra_length)
    reader.some(comment_length)
    return ZipEntry(
        # codec: ZipArchiveEntry decodes every name as UTF-8 with replacement
        raw_name=name.decode("utf-8", "replace"),
        platform=platform,
        flags=flags,
        method=method,
        crc=crc,
        compressed_size=compressed if zip64[1] is None else zip64[1],
        size=size if zip64[0] is None else zip64[0],
        header_offset=offset if zip64[2] is None else zip64[2],
        disk=disk if zip64[3] is None else zip64[3],
    )


def _inflate(body: bytes, size: int) -> bytes:
    """``DeflateStream`` with a known uncompressed size: output stops at
    ``size`` bytes or at the end of the stream; a truncated stream yields
    what it held. ``Inflater.InflateVerified`` treats -1 as unknown and any
    other size it has reached (0 or negative) as done."""
    if size != -1 and size <= 0:
        return b""
    try:
        return zlib.decompressobj(-15).decompress(body, max(size, 0))
    except zlib.error as exc:
        raise MbsZipError(f"corrupt deflate data: {exc}") from None


class ZipArchive:
    """A parsed archive: the central directory over the archive bytes."""

    def __init__(self, data: bytes, entries: list[ZipEntry], disk: int) -> None:
        self._data = data
        self._disk = disk
        self.entries = entries

    @classmethod
    def parse(cls, data: bytes) -> ZipArchive:
        """Read the end record and the central directory.

        Raises:
            MbsZipError: .NET's ``ZipArchive`` refuses the archive (no end
                record, a split archive, a directory past the end of the
                file, a truncated entry, or an entry count other than the end
                record's).
        """
        end = _read_end_record(data)
        reader = _Reader(data, end.directory)
        entries: list[ZipEntry] = []
        try:
            while (entry := _read_central_entry(reader)) is not None:
                entries.append(entry)
        except _EndOfStream:
            raise MbsZipError("Central Directory is invalid.") from None
        if len(entries) != end.entries:
            raise MbsZipError(
                "Number of entries expected in End Of Central Directory does not "
                "correspond to number of entries in Central Directory."
            )
        return cls(data, entries, end.disk)

    def read(self, entry: ZipEntry) -> bytes:
        """The member's bytes, as ``entry.Open()`` and ``ReadToEnd`` give them.

        Raises:
            MbsZipError: ``ZipArchiveEntry.IsOpenable`` refuses the member
                (method, disk, or a local header or data outside the file),
                it uses Deflate64 (no decoder here), or its deflate data is
                invalid.
        """
        if entry.method not in (METHOD_STORED, METHOD_DEFLATED, METHOD_DEFLATE64):
            name = _NAMED_UNSUPPORTED.get(entry.method)
            if name is not None:
                raise MbsZipError(f"The archive entry was compressed using {name}.")
            raise MbsZipError(f"compression method {entry.method} is not supported")
        if entry.disk != self._disk:
            raise MbsZipError("Split or spanned archives are not supported.")
        data_start = self._local_data_start(entry)
        if data_start + entry.compressed_size > len(self._data):
            raise MbsZipError("A local file header is corrupt.")
        body = self._data[data_start : data_start + entry.compressed_size]
        if entry.method == METHOD_STORED:
            return body
        if entry.method == METHOD_DEFLATE64:
            # .NET inflates Deflate64 with DeflateManagedStream; neither
            # Python nor Rust ships a Deflate64 decoder here.
            raise MbsZipError("Deflate64 (method 9) members are not supported yet")
        return _inflate(body, entry.size)

    def _local_data_start(self, entry: ZipEntry) -> int:
        """``ZipLocalFileHeader.TrySkipBlock``: where the member data starts."""
        header = entry.header_offset
        if header > len(self._data):
            raise MbsZipError("A local file header is corrupt.")
        reader = _Reader(self._data, header)
        try:
            if reader.u32() != _LOCAL_SIGNATURE:
                raise MbsZipError("A local file header is corrupt.")
            if len(self._data) < reader.at + 22:
                raise MbsZipError("A local file header is corrupt.")
            reader.take(22)
            name_length, extra_length = reader.u16(), reader.u16()
        except _EndOfStream:
            raise MbsZipError("A local file header is corrupt.") from None
        if len(self._data) < reader.at + name_length + extra_length:
            raise MbsZipError("A local file header is corrupt.")
        return reader.at + name_length + extra_length
