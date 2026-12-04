"""Deterministic ODB++ packaging into ``.tgz``, ``.zip``, or directory ``FabOutput``.

Streams one serialized ODB++ file at a time directly into the output container
so large boards never hold all uncompressed ASCII layers and the archive buffer
simultaneously in memory.
"""

from __future__ import annotations

import gzip
import io
import time
import zipfile
from collections.abc import Callable, Mapping, Sequence

from altium_monkey.fab.output import FabFile, FabOutput
from altium_monkey.fab_view_contracts.generated import (
    FabDiagnostic,
    FabOdbppArchive,
)

_ZIP_TIMESTAMP = (1980, 1, 1, 0, 0, 0)
# Level 4 gives ~35% faster zlib compression with ~3-4% archive size growth vs level 6.
_DEFAULT_COMPRESS_LEVEL = 4
_ZERO_BLOCK = bytes(512)
_USTAR_MAGIC = b"ustar\x0000"
_ZERO_OCT7 = b"0000000\x00"
_ZERO_OCT11 = b"00000000000\x00"


def _parent_dirs(paths: Sequence[str]) -> list[str]:
    dirs: set[str] = set()
    for path in paths:
        parts = path.split("/")
        for idx in range(1, len(parts)):
            dirs.add("/".join(parts[:idx]))
    return sorted(dirs)


def _split_ustar_path(path: str) -> tuple[bytes, bytes]:
    raw = path.encode("utf-8")
    if len(raw) <= 100:
        return b"", raw
    idx = raw.rfind(b"/")
    while idx > 0:
        prefix = raw[:idx]
        name = raw[idx + 1 :]
        if len(prefix) <= 155 and 0 < len(name) <= 100:
            return prefix, name
        idx = raw.rfind(b"/", 0, idx)
    raise ValueError(f"path {path!r} exceeds POSIX ustar 255-byte limit")


def _ustar_header(path: str, size: int, mode: int, typeflag: int) -> bytes:
    prefix, name = _split_ustar_path(path)
    size_bytes = f"{size:011o}\x00".encode("ascii")
    if len(size_bytes) != 12:
        raise ValueError(f"file {path!r} exceeds POSIX ustar size limit")
    header = bytearray(512)
    header[: len(name)] = name
    header[100:108] = f"{mode:07o}\x00".encode("ascii")
    header[108:116] = _ZERO_OCT7
    header[116:124] = _ZERO_OCT7
    header[124:136] = size_bytes
    header[136:148] = _ZERO_OCT11
    header[148:156] = b"        "
    header[156] = typeflag
    header[257:265] = _USTAR_MAGIC
    header[329:337] = _ZERO_OCT7
    header[337:345] = _ZERO_OCT7
    if prefix:
        header[345 : 345 + len(prefix)] = prefix
    chksum = sum(header)
    header[148:156] = f"{chksum:06o}\x00 ".encode("ascii")
    return bytes(header)


def _write_ustar_entry(gz: gzip.GzipFile, path: str, payload: bytes) -> None:
    gz.write(_ustar_header(path, len(payload), 0o644, 0x30))
    if payload:
        gz.write(payload)
    pad = (-len(payload)) % 512
    if pad:
        gz.write(_ZERO_BLOCK[:pad])


def pack_tgz(files: Mapping[str, bytes]) -> bytes:
    """Pack relative file payloads into a deterministic POSIX ``ustar`` ``.tgz``."""

    ordered = sorted(files.items())
    buf = io.BytesIO()
    with gzip.GzipFile(
        filename="",
        mode="wb",
        fileobj=buf,
        compresslevel=_DEFAULT_COMPRESS_LEVEL,
        mtime=0,
    ) as gz:
        for directory in _parent_dirs([path for path, _ in ordered]):
            gz.write(_ustar_header(directory, 0, 0o755, 0x35))
        for path, payload in ordered:
            _write_ustar_entry(gz, path, payload)
        gz.write(_ZERO_BLOCK)
        gz.write(_ZERO_BLOCK)
    return buf.getvalue()


def pack_zip(files: Mapping[str, bytes]) -> bytes:
    """Pack relative file payloads into a deterministic DEFLATE ``.zip``."""

    buf = io.BytesIO()
    with zipfile.ZipFile(
        buf,
        mode="w",
        compression=zipfile.ZIP_DEFLATED,
        compresslevel=_DEFAULT_COMPRESS_LEVEL,
    ) as zf:
        for path, payload in sorted(files.items()):
            info = zipfile.ZipInfo(filename=path, date_time=_ZIP_TIMESTAMP)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            zf.writestr(info, payload)
    return buf.getvalue()


def _stream_tgz(
    manifest: Sequence[tuple[str, Callable[[], str]]],
) -> tuple[bytes, float, float]:
    emit_s = 0.0
    arch_s = 0.0
    buf = io.BytesIO()
    t0 = time.perf_counter()
    with gzip.GzipFile(
        filename="",
        mode="wb",
        fileobj=buf,
        compresslevel=_DEFAULT_COMPRESS_LEVEL,
        mtime=0,
    ) as gz:
        for directory in _parent_dirs([path for path, _ in manifest]):
            gz.write(_ustar_header(directory, 0, 0o755, 0x35))
        arch_s += time.perf_counter() - t0
        for path, emitter in manifest:
            te = time.perf_counter()
            payload = emitter().encode("utf-8")
            emit_s += time.perf_counter() - te
            ta = time.perf_counter()
            _write_ustar_entry(gz, path, payload)
            arch_s += time.perf_counter() - ta
        tf = time.perf_counter()
        gz.write(_ZERO_BLOCK)
        gz.write(_ZERO_BLOCK)
    arch_s += time.perf_counter() - tf
    return buf.getvalue(), emit_s * 1000.0, arch_s * 1000.0


def _stream_zip(
    manifest: Sequence[tuple[str, Callable[[], str]]],
) -> tuple[bytes, float, float]:
    emit_s = 0.0
    arch_s = 0.0
    buf = io.BytesIO()
    t0 = time.perf_counter()
    with zipfile.ZipFile(
        buf,
        mode="w",
        compression=zipfile.ZIP_DEFLATED,
        compresslevel=_DEFAULT_COMPRESS_LEVEL,
    ) as zf:
        arch_s += time.perf_counter() - t0
        for path, emitter in manifest:
            te = time.perf_counter()
            payload = emitter().encode("utf-8")
            emit_s += time.perf_counter() - te
            ta = time.perf_counter()
            info = zipfile.ZipInfo(filename=path, date_time=_ZIP_TIMESTAMP)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            zf.writestr(info, payload)
            arch_s += time.perf_counter() - ta
        tf = time.perf_counter()
    arch_s += time.perf_counter() - tf
    return buf.getvalue(), emit_s * 1000.0, arch_s * 1000.0


def stream_package_odbpp(
    job_name: str,
    manifest: Sequence[tuple[str, Callable[[], str]]],
    archive: FabOdbppArchive,
    *,
    feature_count: int,
    diagnostics: Sequence[FabDiagnostic] = (),
) -> tuple[FabOutput, float, float]:
    """Stream-emit and package ODB++ files into ``FabOutput``, returning stage timings."""

    diag_tuple = tuple(diagnostics)
    status = (
        "partial" if any(item.severity == "error" for item in diag_tuple) else "written"
    )
    if archive == "tgz":
        data, emit_ms, arch_ms = _stream_tgz(manifest)
        out = FabOutput(
            [
                FabFile(
                    name=f"{job_name}.tgz",
                    data=data,
                    role="odbpp",
                    status=status,
                    count=feature_count,
                    diagnostics=diag_tuple,
                )
            ]
        )
        return out, emit_ms, arch_ms
    if archive == "zip":
        data, emit_ms, arch_ms = _stream_zip(manifest)
        out = FabOutput(
            [
                FabFile(
                    name=f"{job_name}.zip",
                    data=data,
                    role="odbpp",
                    status=status,
                    count=feature_count,
                    diagnostics=diag_tuple,
                )
            ]
        )
        return out, emit_ms, arch_ms
    if archive == "directory":
        te = time.perf_counter()
        fab_files = [
            FabFile(
                name=path,
                data=emitter().encode("utf-8"),
                role="odbpp",
                status="written",
            )
            for path, emitter in manifest
        ]
        emit_ms = (time.perf_counter() - te) * 1000.0
        ta = time.perf_counter()
        out = FabOutput(fab_files, diag_tuple, allow_subpaths=True)
        arch_ms = (time.perf_counter() - ta) * 1000.0
        return out, emit_ms, arch_ms
    raise ValueError(f"unsupported ODB++ archive mode: {archive!r}")


def package_odbpp(
    job_name: str,
    files: Mapping[str, bytes],
    archive: FabOdbppArchive,
    *,
    feature_count: int,
    diagnostics: Sequence[FabDiagnostic] = (),
) -> FabOutput:
    """Package serialized ODB++ files into a ``FabOutput`` container."""

    diag_tuple = tuple(diagnostics)
    status = (
        "partial" if any(item.severity == "error" for item in diag_tuple) else "written"
    )
    if archive == "tgz":
        data = pack_tgz(files)
        return FabOutput(
            [
                FabFile(
                    name=f"{job_name}.tgz",
                    data=data,
                    role="odbpp",
                    status=status,
                    count=feature_count,
                    diagnostics=diag_tuple,
                )
            ]
        )
    if archive == "zip":
        data = pack_zip(files)
        return FabOutput(
            [
                FabFile(
                    name=f"{job_name}.zip",
                    data=data,
                    role="odbpp",
                    status=status,
                    count=feature_count,
                    diagnostics=diag_tuple,
                )
            ]
        )
    if archive == "directory":
        fab_files = [
            FabFile(name=path, data=payload, role="odbpp", status="written")
            for path, payload in sorted(files.items())
        ]
        return FabOutput(fab_files, diag_tuple, allow_subpaths=True)
    raise ValueError(f"unsupported ODB++ archive mode: {archive!r}")


__all__ = ["pack_tgz", "pack_zip", "package_odbpp", "stream_package_odbpp"]
