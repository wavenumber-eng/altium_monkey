"""Interactive Altium Output Differences (AOD) register parser and renderer."""

from __future__ import annotations

import html
import re
from collections import Counter
from dataclasses import dataclass

from ._markdown import CodeLinkResolver, LinkRewriter, TocEntry, render_markdown


_H2_RE = re.compile(r"^##\s+(.+)$")
_AOD_HEAD_RE = re.compile(r"^###\s+(AOD-\d+):\s+(.+)$")
_FIELD_RE = re.compile(r"^-\s+\*\*(Kind|Outputs|Status):\*\*\s*(.+)$")
_EXT_REF_RE = re.compile(
    r"https://(bugcrunch|forum)\.live\.altium\.com/#/(bug|idea|posts)/(\d+)"
)
_KNOWN_OUTPUTS = (
    ("gerber", "Gerber"),
    ("nc drill", "NC drill"),
    ("ipc-2581", "IPC-2581"),
    ("odb++", "ODB++"),
    ("svg", "SVG"),
    ("pick and place", "Pick and Place"),
    ("bom", "BOM"),
)


@dataclass(frozen=True)
class AodExternalRef:
    label: str
    url: str
    source: str


@dataclass(frozen=True)
class AodEntry:
    aod_id: str
    anchor: str
    title: str
    section: str
    kind_label: str
    kind_slug: str
    status_label: str
    status_slug: str
    outputs: tuple[str, ...]
    external_refs: tuple[AodExternalRef, ...]
    body_md: str


@dataclass(frozen=True)
class AodDocument:
    intro_md: str
    sections: tuple[str, ...]
    entries: tuple[AodEntry, ...]


def _classify_kind(raw: str) -> tuple[str, str]:
    cleaned = raw.strip().rstrip(".")
    low = cleaned.lower()
    if "bug fixed" in low:
        return ("Altium bug fixed", "fixed")
    if "heal" in low:
        return ("Heal of bad source data", "heal")
    if "divergence" in low:
        return ("Deliberate divergence", "divergence")
    if "not reproduced" in low or "not mirrored" in low:
        return ("Altium quirk not mirrored", "not-reproduced")
    if "bug matched" in low:
        return ("Altium bug matched", "matched")
    return (cleaned or "Recorded", "recorded")


def _classify_status(raw: str) -> tuple[str, str]:
    cleaned = raw.strip().rstrip(".")
    low = cleaned.lower()
    if low.startswith("done"):
        return ("Done", "done")
    if "deferred" in low:
        return ("Recorded, deferred", "recorded")
    if low.startswith("recorded"):
        return ("Recorded", "recorded")
    return (cleaned or "Recorded", "recorded")


def _extract_outputs(raw: str) -> tuple[str, ...]:
    low = raw.lower()
    found = [label for needle, label in _KNOWN_OUTPUTS if needle in low]
    return tuple(found) if found else ("General",)


def _extract_external_refs(body_md: str) -> tuple[AodExternalRef, ...]:
    seen: set[str] = set()
    refs: list[AodExternalRef] = []
    for match in _EXT_REF_RE.finditer(body_md):
        host, kind, num = match.group(1), match.group(2), match.group(3)
        url = match.group(0)
        if url in seen:
            continue
        seen.add(url)
        if host == "bugcrunch":
            label = f"BC Idea #{num}" if kind == "idea" else f"BC #{num}"
            refs.append(AodExternalRef(label=label, url=url, source="bugcrunch"))
        else:
            refs.append(AodExternalRef(label=f"Forum #{num}", url=url, source="forum"))
    return tuple(refs)


def _parse_entry_block(
    aod_id: str, title: str, section: str, body_lines: list[str]
) -> AodEntry:
    kind_raw = ""
    outputs_raw = ""
    status_raw = ""
    display_lines: list[str] = []
    for line in body_lines:
        match = _FIELD_RE.match(line.strip())
        if match is None:
            display_lines.append(line)
            continue
        field = match.group(1)
        value = match.group(2).strip()
        if field == "Kind":
            kind_raw = value
            # Rewrite confusing raw "not reproduced" wording in rendered body too
            if "not reproduced" in value.lower():
                display_lines.append("- **Kind:** Altium quirk not mirrored.")
            else:
                display_lines.append(line)
        elif field == "Outputs":
            outputs_raw = value
            display_lines.append(line)
        elif field == "Status":
            # Omit internal tracker status ("Done", "Recorded") from public cards
            status_raw = value
    body_md = "\n".join(display_lines).strip()
    kind_label, kind_slug = _classify_kind(kind_raw)
    status_label, status_slug = _classify_status(status_raw)
    outputs = _extract_outputs(outputs_raw or title)
    external_refs = _extract_external_refs(body_md)
    return AodEntry(
        aod_id=aod_id,
        anchor=aod_id.lower(),
        title=title.strip(),
        section=section,
        kind_label=kind_label,
        kind_slug=kind_slug,
        status_label=status_label,
        status_slug=status_slug,
        outputs=outputs,
        external_refs=external_refs,
        body_md=body_md,
    )


def _flush_aod(
    current_aod: tuple[str, str, str, list[str]] | None, entries: list[AodEntry]
) -> None:
    if current_aod is not None:
        entries.append(_parse_entry_block(*current_aod))


def _handle_aod_heading(
    heading: str,
    sections: list[str],
    intro_lines: list[str],
    line: str,
) -> tuple[str, bool]:
    low = heading.lower()
    if low == "index":
        return ("", True)
    if low == "how to read it":
        intro_lines.append(line)
        return ("", False)
    if heading not in sections:
        sections.append(heading)
    return (heading, False)


def parse_aod_register(markdown_text: str) -> AodDocument:
    intro_lines: list[str] = []
    sections: list[str] = []
    entries: list[AodEntry] = []
    current_section = ""
    in_index = False
    current_aod: tuple[str, str, str, list[str]] | None = None

    for line in markdown_text.splitlines():
        h2 = _H2_RE.match(line)
        if h2 is not None:
            _flush_aod(current_aod, entries)
            current_aod = None
            current_section, in_index = _handle_aod_heading(
                h2.group(1).strip(), sections, intro_lines, line
            )
            continue
        if in_index:
            continue
        if not current_section:
            intro_lines.append(line)
            continue
        aod_head = _AOD_HEAD_RE.match(line)
        if aod_head is not None:
            _flush_aod(current_aod, entries)
            current_aod = (aod_head.group(1), aod_head.group(2), current_section, [])
        elif current_aod is not None and not line.strip().startswith('<a id="aod-'):
            current_aod[3].append(line)

    _flush_aod(current_aod, entries)
    return AodDocument(
        intro_md="\n".join(intro_lines).strip(),
        sections=tuple(sections),
        entries=tuple(entries),
    )


def _render_aod_card(
    entry: AodEntry,
    *,
    rewrite_link: LinkRewriter | None,
    resolve_code_link: CodeLinkResolver | None,
) -> str:
    body_html = render_markdown(
        entry.body_md,
        rewrite_link=rewrite_link,
        resolve_code_link=resolve_code_link,
    ).html
    outputs_attr = ",".join(o.lower() for o in entry.outputs)
    ext_search = " ".join(f"{r.source} {r.label}" for r in entry.external_refs)
    search_blob = (
        f"{entry.aod_id} {entry.title} {entry.section} {entry.kind_label} "
        f"{outputs_attr} {ext_search}"
    ).lower()
    output_badges = "".join(
        f'<span class="mk-badge" data-kind="info">{html.escape(out)}</span>'
        for out in entry.outputs
    )
    ext_badges = "".join(
        f'<a class="mk-badge mk-ext-ref" data-kind="{html.escape(ref.source, quote=True)}" '
        f'href="{html.escape(ref.url, quote=True)}" target="_blank" rel="noopener">'
        f"{html.escape(ref.label)}</a>"
        for ref in entry.external_refs
    )
    return (
        f'<article class="mk-aod-card" id="{html.escape(entry.anchor, quote=True)}" '
        f'data-kind="{html.escape(entry.kind_slug, quote=True)}" '
        f'data-status="{html.escape(entry.status_slug, quote=True)}" '
        f'data-outputs="{html.escape(outputs_attr, quote=True)}" '
        f'data-section="{html.escape(entry.section, quote=True)}" '
        f'data-search="{html.escape(search_blob, quote=True)}">'
        '<div class="mk-aod-head">'
        f'<span class="mk-badge" data-kind="aod">{html.escape(entry.aod_id)}</span>'
        f'<span class="mk-badge" data-kind="{html.escape(entry.kind_slug, quote=True)}">'
        f"{html.escape(entry.kind_label)}</span>"
        f"{output_badges}"
        f"{ext_badges}"
        f"<h3>{html.escape(entry.title)}</h3>"
        "</div>"
        f"{body_html}"
        "</article>"
    )


def render_aod_page(
    markdown_text: str,
    *,
    rewrite_link: LinkRewriter | None = None,
    resolve_code_link: CodeLinkResolver | None = None,
) -> tuple[str, tuple[TocEntry, ...]]:
    doc = parse_aod_register(markdown_text)
    intro_html = render_markdown(
        doc.intro_md,
        rewrite_link=rewrite_link,
        resolve_code_link=resolve_code_link,
    ).html
    kind_counts = Counter(entry.kind_slug for entry in doc.entries)

    summary_cards = (
        '<div class="mk-card-grid">'
        f'<div class="mk-card"><h3>{len(doc.entries)} Total AOD Entries</h3>'
        "<p>Tracked fabrication output differences with Altium captures and matching options.</p></div>"
        f'<div class="mk-card"><h3>{kind_counts["fixed"]} Bugs Fixed</h3>'
        "<p>Cases where Altium output breaks the spec or omits valid board artwork.</p></div>"
        f'<div class="mk-card"><h3>{kind_counts["heal"]} Source Heals</h3>'
        "<p>Malformed source geometry repaired cleanly before fabrication output.</p></div>"
        f'<div class="mk-card"><h3>{kind_counts["divergence"] + kind_counts["matched"]} Decisions &amp; Matched</h3>'
        "<p>Deliberate drawing divergences and matched Altium manufacturing rules.</p></div>"
        "</div>"
    )

    section_options = "".join(
        f'<option value="{html.escape(sec, quote=True)}">{html.escape(sec)}</option>'
        for sec in doc.sections
    )
    filter_bar = (
        '<div class="mk-filter-bar" data-filter-scope="aod">'
        '<input type="search" id="aod-search" placeholder="Search AOD-001, BC #1345, forum, mask, font..." aria-label="Search AOD entries">'
        '<select id="aod-kind" aria-label="Filter by kind">'
        '<option value="">All kinds</option>'
        '<option value="fixed">Altium bug fixed</option>'
        '<option value="heal">Heal of bad source data</option>'
        '<option value="divergence">Deliberate divergence</option>'
        '<option value="not-reproduced">Altium quirk not mirrored</option>'
        '<option value="matched">Altium bug matched</option>'
        "</select>"
        '<select id="aod-output" aria-label="Filter by output">'
        '<option value="">All outputs</option>'
        '<option value="gerber">Gerber</option>'
        '<option value="nc drill">NC drill</option>'
        '<option value="ipc-2581">IPC-2581</option>'
        '<option value="odb++">ODB++</option>'
        '<option value="svg">SVG</option>'
        '<option value="pick and place">Pick and Place</option>'
        '<option value="bom">BOM</option>'
        "</select>"
        '<select id="aod-section" aria-label="Filter by section">'
        '<option value="">All sections</option>'
        f"{section_options}"
        "</select>"
        f'<span class="mk-filter-count" id="aod-count">{len(doc.entries)} / {len(doc.entries)} shown</span>'
        "</div>"
    )

    by_section: dict[str, list[AodEntry]] = {sec: [] for sec in doc.sections}
    for entry in doc.entries:
        by_section.setdefault(entry.section, []).append(entry)

    sections_html: list[str] = []
    toc: list[TocEntry] = [TocEntry(2, "how-to-read-it", "How to read it")]
    for sec in doc.sections:
        sec_slug = re.sub(r"[^a-z0-9]+", "-", sec.lower()).strip("-")
        toc.append(TocEntry(2, sec_slug, sec))
        cards = "\n".join(
            _render_aod_card(
                entry,
                rewrite_link=rewrite_link,
                resolve_code_link=resolve_code_link,
            )
            for entry in by_section.get(sec, [])
        )
        sections_html.append(
            f'<section class="mk-aod-section" data-section="{html.escape(sec, quote=True)}">'
            f'<h2 id="{html.escape(sec_slug, quote=True)}">{html.escape(sec)}</h2>'
            f"{cards}</section>"
        )

    full_html = "\n".join([intro_html, summary_cards, filter_bar, *sections_html])
    return full_html, tuple(toc)
