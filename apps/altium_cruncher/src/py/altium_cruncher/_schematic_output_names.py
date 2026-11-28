"""Compiled schematic page filenames matching Altium .SchDoc names.

Single-instance sheets use their sanitized source stem directly (e.g.
``CPU.svg``). Sheets instantiated multiple times (repeated channels or
reused sub-sheets) append their first nonblank room/channel/path label
(e.g. ``ShutdownSegement__SHDN_SEG1.svg``). Case-insensitive collisions
receive ``_2``, ``_3``, ... suffixes.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Collection, Sequence
from pathlib import Path
import re

from altium_monkey.sch_compiled_design.generated import models as dto

_UNSAFE_RE = re.compile(r"[^A-Za-z0-9_.-]+")


def sanitize_filename_stem(value: str, *, fallback: str = "sheet") -> str:
    """Return a portable ASCII filename stem."""
    cleaned = _UNSAFE_RE.sub("_", value.strip()).strip("._")
    return cleaned or fallback


def _page_label(page: dto.CompilationPage) -> str:
    metadata = page.altium
    labels = (
        (
            metadata.room_name,
            metadata.channel_prefix,
            metadata.channel_alpha,
            metadata.physical_instance_path,
            page.id,
        )
        if isinstance(metadata, dto.CompilationAltiumPage)
        else (page.id,)
    )
    return next((value.strip() for value in labels if value.strip()), "")


def repeated_source_stems(pages: Sequence[dto.CompilationPage]) -> frozenset[str]:
    """Return casefolded sanitized stems appearing on more than one compiled page."""
    counts = Counter(
        sanitize_filename_stem(Path(page.document_path).stem).casefold()
        for page in pages
    )
    return frozenset(stem for stem, count in counts.items() if count > 1)


def page_svg_filename(
    page: dto.CompilationPage,
    *,
    index: int | None = None,
    used_names: set[str],
    repeated_stems: Collection[str] | None = None,
) -> str:
    """Return a clean, collision-free SVG filename for one compiled page."""
    del index  # Page order lives in the manifest/report, not in redundant prefixes.
    source_stem = sanitize_filename_stem(Path(page.document_path).stem)
    is_repeated = (
        repeated_stems is not None and source_stem.casefold() in repeated_stems
    )
    base = source_stem
    if is_repeated:
        label = sanitize_filename_stem(_page_label(page), fallback="")
        if label and label.casefold() != source_stem.casefold():
            base = f"{source_stem}__{label}"
    name = f"{base}.svg"
    suffix = 2
    while name.casefold() in used_names:
        name = f"{base}_{suffix}.svg"
        suffix += 1
    used_names.add(name.casefold())
    return name


def page_svg_filenames(pages: Sequence[dto.CompilationPage]) -> list[str]:
    """Return clean, collision-free SVG filenames for every compiled page."""
    repeated = repeated_source_stems(pages)
    used_names: set[str] = set()
    return [
        page_svg_filename(page, used_names=used_names, repeated_stems=repeated)
        for page in pages
    ]
