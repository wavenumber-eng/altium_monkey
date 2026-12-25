"""Dependency-free GFM Markdown to HTML renderer for altium-monkey docs."""

from __future__ import annotations

import html
import re
from collections.abc import Callable
from dataclasses import dataclass, field

from ._syntax import render_code_block


LinkRewriter = Callable[[str], str]
CodeLinkResolver = Callable[[str], str | None]

_HEADING_RE = re.compile(r"^(#{1,4})\s+(.*)$")
_FENCE_RE = re.compile(r"^```([A-Za-z0-9_+-]*)\s*$")
_ANCHOR_ONLY_RE = re.compile(r'^<a\s+id="([^"]+)"\s*>\s*</a>\s*$')
_TABLE_SEP_RE = re.compile(r"^\s*\|?(?:\s*:?-+:?\s*\|)+\s*:?-+:?\s*\|?\s*$")
_UL_RE = re.compile(r"^(\s*)[-*+]\s+(.*)$")
_OL_RE = re.compile(r"^(\s*)\d+\.\s+(.*)$")
_HR_RE = re.compile(r"^\s*(?:-{3,}|\*{3,}|_{3,})\s*$")
_CALLOUT_RE = re.compile(
    r"^\[!(NOTE|TIP|IMPORTANT|WARNING|CAUTION)\]\s*(.*)$", re.IGNORECASE
)

_INLINE_CODE_RE = re.compile(r"`([^`]+)`")
_INLINE_MATH_RE = re.compile(
    r"(?<!\\)(?<!\$)\$(?!\$)(?!\s)((?:\\\$|[^$\n])+?)(?<!\s)(?<!\\)\$(?!\$)(?![0-9])"
)
_ESCAPED_DOLLAR_RE = re.compile(r"\\\$")
_MATH_BLOCK_OPEN_RE = re.compile(r"^\s*\$\$\s*$")
_MATH_BLOCK_SINGLE_RE = re.compile(r"^\s*\$\$(.+?)\$\$\s*$")
_LINK_RE = re.compile(r"(!)?\[([^\]]+)\]\(([^)\s]+)\)")
_CITE_ITEM_PATTERN = r"\[(\d+)\]\((#ref-\d+)\)"
_CITE_SEP_PATTERN = r"(?:\s*,\s*|\s*[\u2013-]\s*)"
_CITE_BRACKET_PATTERN = (
    rf"\[{_CITE_ITEM_PATTERN}(?:{_CITE_SEP_PATTERN}{_CITE_ITEM_PATTERN})*\]"
)
_CITE_GROUP_RE = re.compile(
    rf"{_CITE_BRACKET_PATTERN}(?:[\u2013-]{_CITE_BRACKET_PATTERN})*"
)
_CITE_ITEM_RE = re.compile(_CITE_ITEM_PATTERN)
_BOLD_RE = re.compile(r"\*\*([^*]+)\*\*")
_ITALIC_RE = re.compile(r"(?<!\*)\*([^*]+)\*(?!\*)")
_SLUG_STRIP_RE = re.compile(r"[^a-z0-9\s_-]")
_SLUG_SPACE_RE = re.compile(r"[\s]+")


@dataclass(frozen=True)
class TocEntry:
    level: int
    slug: str
    title: str


@dataclass(frozen=True)
class RenderedMarkdown:
    html: str
    title: str
    toc: tuple[TocEntry, ...]


@dataclass
class _ParseState:
    rewrite_link: LinkRewriter | None
    resolve_code_link: CodeLinkResolver | None
    strip_first_h1: bool
    blocks: list[str] = field(default_factory=list)
    toc: list[TocEntry] = field(default_factory=list)
    seen_slugs: dict[str, int] = field(default_factory=dict)
    doc_title: str = ""
    pending_anchor: str | None = None
    first_h1_seen: bool = False


def slugify(text: str) -> str:
    plain = re.sub(r"`([^`]+)`", r"\1", text)
    plain = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", plain)
    plain = re.sub(r"<[^>]+>", "", plain)
    cleaned = _SLUG_STRIP_RE.sub("", plain.strip().lower())
    return _SLUG_SPACE_RE.sub("-", cleaned).strip("-") or "section"


def _unique_slug(base: str, seen: dict[str, int]) -> str:
    count = seen.get(base, 0)
    seen[base] = count + 1
    return base if count == 0 else f"{base}-{count}"


def render_inline(
    text: str,
    *,
    rewrite_link: LinkRewriter | None = None,
    resolve_code_link: CodeLinkResolver | None = None,
) -> str:
    code_tokens: list[str] = []
    placeholders: list[str] = []

    def _stash(fragment: str) -> str:
        idx = len(placeholders)
        placeholders.append(fragment)
        return f"\x00PH{idx}\x00"

    def _replace_code(match: re.Match[str]) -> str:
        idx = len(code_tokens)
        code_tokens.append(match.group(1))
        return f"\x00CD{idx}\x00"

    def _render_plain_code(raw_code: str) -> str:
        return f"<code>{html.escape(raw_code)}</code>"

    def _render_standalone_code(raw_code: str) -> str:
        escaped_code = html.escape(raw_code)
        if resolve_code_link is not None:
            href = resolve_code_link(raw_code)
            if href:
                return (
                    f'<a class="mk-sym-link" href="{html.escape(href, quote=True)}">'
                    f"<code>{escaped_code}</code></a>"
                )
        return f"<code>{escaped_code}</code>"

    def _replace_link(match: re.Match[str]) -> str:
        label_raw = match.group(2)
        href_raw = match.group(3)
        href = rewrite_link(href_raw) if rewrite_link else href_raw
        if match.group(1):
            alt_text = label_raw
            for idx, raw_code in enumerate(code_tokens):
                alt_text = alt_text.replace(f"\x00CD{idx}\x00", raw_code)
            for idx, val in enumerate(placeholders):
                alt_text = alt_text.replace(
                    f"\x00PH{idx}\x00", re.sub(r"<[^>]+>", "", val)
                )
            return _stash(
                f'<img src="{html.escape(href, quote=True)}" '
                f'alt="{html.escape(alt_text, quote=True)}">'
            )
        label = _format_emphasis(html.escape(label_raw))
        for idx, raw_code in enumerate(code_tokens):
            label = label.replace(f"\x00CD{idx}\x00", _render_plain_code(raw_code))
        for idx, val in enumerate(placeholders):
            label = label.replace(f"\x00PH{idx}\x00", val)
        if not href:
            return _stash(f'<span class="muted">{label}</span>')
        return _stash(f'<a href="{html.escape(href, quote=True)}">{label}</a>')

    def _replace_math(match: re.Match[str]) -> str:
        tex = html.escape(match.group(1))
        return _stash(f'<span class="mk-math-inline">${tex}$</span>')

    def _replace_cite_item(match: re.Match[str]) -> str:
        num = match.group(1)
        href_raw = match.group(2)
        href = rewrite_link(href_raw) if rewrite_link else href_raw
        return f'<a href="{html.escape(href, quote=True)}">{num}</a>'

    def _replace_cite_group(match: re.Match[str]) -> str:
        rendered = _CITE_ITEM_RE.sub(_replace_cite_item, match.group(0))
        return _stash(f'<sup class="mk-cite">{rendered}</sup>')

    work = _INLINE_CODE_RE.sub(_replace_code, text)
    work = _INLINE_MATH_RE.sub(_replace_math, work)
    work = _ESCAPED_DOLLAR_RE.sub("$", work)
    work = work.replace("<br>", "\x00BR\x00").replace("<br/>", "\x00BR\x00")
    work = _CITE_GROUP_RE.sub(_replace_cite_group, work)
    work = _LINK_RE.sub(_replace_link, work)
    escaped = _format_emphasis(html.escape(work)).replace("\x00BR\x00", "<br>")
    for idx, val in enumerate(placeholders):
        escaped = escaped.replace(f"\x00PH{idx}\x00", val)
    for idx, raw_code in enumerate(code_tokens):
        escaped = escaped.replace(f"\x00CD{idx}\x00", _render_standalone_code(raw_code))
    return escaped


def _format_emphasis(escaped: str) -> str:
    return _ITALIC_RE.sub(r"<em>\1</em>", _BOLD_RE.sub(r"<strong>\1</strong>", escaped))


def _split_table_row(line: str) -> list[str]:
    stripped = line.strip().removeprefix("|").removesuffix("|")
    cells: list[str] = []
    buf: list[str] = []
    escaped = False
    for ch in stripped:
        if escaped:
            if ch == "|":
                buf.append("|")
            else:
                buf.append("\\")
                buf.append(ch)
            escaped = False
        elif ch == "\\":
            escaped = True
        elif ch == "|":
            cells.append("".join(buf).strip())
            buf = []
        else:
            buf.append(ch)
    if escaped:
        buf.append("\\")
    cells.append("".join(buf).strip())
    return cells


def _is_table_at(lines: list[str], idx: int) -> bool:
    return (
        "|" in lines[idx]
        and idx + 1 < len(lines)
        and _TABLE_SEP_RE.match(lines[idx + 1]) is not None
    )


def _render_table(
    lines: list[str],
    start: int,
    *,
    rewrite_link: LinkRewriter | None,
    resolve_code_link: CodeLinkResolver | None,
) -> tuple[str, int]:
    headers = _split_table_row(lines[start])
    idx = start + 2
    rows: list[list[str]] = []
    while idx < len(lines) and lines[idx].strip() and "|" in lines[idx]:
        rows.append(_split_table_row(lines[idx]))
        idx += 1
    head_html = "".join(
        f"<th>{render_inline(cell, rewrite_link=rewrite_link)}</th>" for cell in headers
    )
    body_rows = [
        "<tr>"
        + "".join(
            f"<td>{render_inline(cell, rewrite_link=rewrite_link, resolve_code_link=resolve_code_link)}</td>"
            for cell in (row + [""] * len(headers))[: len(headers)]
        )
        + "</tr>"
        for row in rows
    ]
    return (
        '<div class="mk-table-wrap"><table>'
        f"<thead><tr>{head_html}</tr></thead>"
        f"<tbody>{''.join(body_rows)}</tbody></table></div>",
        idx,
    )


def _render_blockquote(
    lines: list[str],
    start: int,
    *,
    rewrite_link: LinkRewriter | None,
    resolve_code_link: CodeLinkResolver | None,
) -> tuple[str, int]:
    collected: list[str] = []
    idx = start
    while idx < len(lines) and lines[idx].lstrip().startswith(">"):
        stripped = lines[idx].lstrip()[1:]
        collected.append(stripped[1:] if stripped.startswith(" ") else stripped)
        idx += 1

    callout = _CALLOUT_RE.match(collected[0].strip()) if collected else None
    if callout is not None:
        kind_raw = callout.group(1).lower()
        kind_map = {
            "note": "info",
            "tip": "tip",
            "important": "decision",
            "warning": "warning",
            "caution": "breaking",
        }
        rest = [callout.group(2), *collected[1:]] if callout.group(2) else collected[1:]
        inner = render_markdown(
            "\n".join(rest),
            rewrite_link=rewrite_link,
            resolve_code_link=resolve_code_link,
        ).html
        return (
            f'<div class="mk-callout" data-kind="{kind_map.get(kind_raw, "info")}">'
            f"<strong>{html.escape(kind_raw)}</strong>{inner}</div>",
            idx,
        )

    inner = render_markdown(
        "\n".join(collected),
        rewrite_link=rewrite_link,
        resolve_code_link=resolve_code_link,
    ).html
    return f"<blockquote>{inner}</blockquote>", idx


def _list_continues_after_blank(
    lines: list[str], idx: int, pattern: re.Pattern[str], base_indent: int
) -> bool:
    if idx + 1 >= len(lines):
        return False
    nxt = pattern.match(lines[idx + 1])
    return nxt is not None and len(nxt.group(1)) == base_indent


def _collect_list_items(
    lines: list[str], start: int, pattern: re.Pattern[str], base_indent: int
) -> tuple[list[list[str]], int]:
    items: list[list[str]] = []
    idx = start
    while idx < len(lines):
        line = lines[idx]
        if not line.strip():
            if not _list_continues_after_blank(lines, idx, pattern, base_indent):
                break
            idx += 1
            continue
        match = pattern.match(line)
        if match and len(match.group(1)) == base_indent:
            items.append([match.group(2)])
        elif items and (len(line) - len(line.lstrip(" "))) > base_indent:
            indent = len(line) - len(line.lstrip(" "))
            items[-1].append(line[min(indent, base_indent + 2) :])
        else:
            break
        idx += 1
    return items, idx


def _render_list(
    lines: list[str],
    start: int,
    *,
    ordered: bool,
    rewrite_link: LinkRewriter | None,
    resolve_code_link: CodeLinkResolver | None,
) -> tuple[str, int]:
    pattern = _OL_RE if ordered else _UL_RE
    tag = "ol" if ordered else "ul"
    first = pattern.match(lines[start])
    assert first is not None
    items, idx = _collect_list_items(lines, start, pattern, len(first.group(1)))
    rendered = [
        f"<li>{_render_list_item_body(item, rewrite_link=rewrite_link, resolve_code_link=resolve_code_link)}</li>"
        for item in items
    ]
    return f"<{tag}>{''.join(rendered)}</{tag}>", idx


def _render_list_item_body(
    item_lines: list[str],
    *,
    rewrite_link: LinkRewriter | None,
    resolve_code_link: CodeLinkResolver | None,
) -> str:
    if len(item_lines) == 1:
        if _MATH_BLOCK_SINGLE_RE.match(item_lines[0]):
            block, _ = _consume_math_block(item_lines, 0)
            return block
        return render_inline(
            item_lines[0],
            rewrite_link=rewrite_link,
            resolve_code_link=resolve_code_link,
        )
    split_at = next(
        (
            idx
            for idx, ln in enumerate(item_lines[1:], start=1)
            if _UL_RE.match(ln) or _OL_RE.match(ln)
        ),
        None,
    )
    head_lines = item_lines[:split_at] if split_at is not None else item_lines
    has_block_math = any(
        _MATH_BLOCK_OPEN_RE.match(ln) or _MATH_BLOCK_SINGLE_RE.match(ln)
        for ln in head_lines
    )
    if has_block_math:
        parts: list[str] = []
        prose: list[str] = []
        idx = 0
        while idx < len(head_lines):
            ln = head_lines[idx]
            if _MATH_BLOCK_OPEN_RE.match(ln) or _MATH_BLOCK_SINGLE_RE.match(ln):
                if prose:
                    parts.append(
                        render_inline(
                            " ".join(p.strip() for p in prose),
                            rewrite_link=rewrite_link,
                            resolve_code_link=resolve_code_link,
                        )
                    )
                    prose = []
                block, idx = _consume_math_block(head_lines, idx)
                parts.append(block)
            else:
                prose.append(ln)
                idx += 1
        if prose:
            parts.append(
                render_inline(
                    " ".join(p.strip() for p in prose),
                    rewrite_link=rewrite_link,
                    resolve_code_link=resolve_code_link,
                )
            )
        head = "".join(parts)
    else:
        head = render_inline(
            " ".join(ln.strip() for ln in head_lines),
            rewrite_link=rewrite_link,
            resolve_code_link=resolve_code_link,
        )
    if split_at is None:
        return head
    tail = render_markdown(
        "\n".join(item_lines[split_at:]),
        rewrite_link=rewrite_link,
        resolve_code_link=resolve_code_link,
    ).html
    return f"{head}{tail}"


def _is_block_start(lines: list[str], idx: int) -> bool:
    line = lines[idx]
    stripped = line.strip()
    if not stripped or line.lstrip().startswith(("<!--", ">")):
        return True
    if any(
        rx.match(line)
        for rx in (
            _HEADING_RE,
            _FENCE_RE,
            _HR_RE,
            _UL_RE,
            _OL_RE,
            _MATH_BLOCK_OPEN_RE,
            _MATH_BLOCK_SINGLE_RE,
        )
    ):
        return True
    return _ANCHOR_ONLY_RE.match(stripped) is not None or _is_table_at(lines, idx)


def _consume_math_block(lines: list[str], idx: int) -> tuple[str, int]:
    single = _MATH_BLOCK_SINGLE_RE.match(lines[idx])
    if single is not None:
        tex = html.escape(single.group(1).strip())
        return f'<div class="mk-math-block">$${tex}$$</div>', idx + 1
    idx += 1
    math_lines: list[str] = []
    while idx < len(lines) and not _MATH_BLOCK_OPEN_RE.match(lines[idx]):
        math_lines.append(lines[idx])
        idx += 1
    tex = html.escape("\n".join(math_lines).strip())
    return f'<div class="mk-math-block">$$\n{tex}\n$$</div>', idx + (
        1 if idx < len(lines) else 0
    )


def _consume_fence(lines: list[str], idx: int, lang: str) -> tuple[str, int]:
    idx += 1
    code_lines: list[str] = []
    while idx < len(lines) and not lines[idx].startswith("```"):
        code_lines.append(lines[idx])
        idx += 1
    return render_code_block("\n".join(code_lines), lang), idx + (
        1 if idx < len(lines) else 0
    )


def _consume_heading(match: re.Match[str], state: _ParseState) -> None:
    level = len(match.group(1))
    raw_title = match.group(2).strip()
    slug = state.pending_anchor or _unique_slug(slugify(raw_title), state.seen_slugs)
    state.pending_anchor = None
    plain = re.sub(r"`([^`]+)`", r"\1", raw_title)
    if level == 1 and not state.doc_title:
        state.doc_title = plain
    if level == 1 and state.strip_first_h1 and not state.first_h1_seen:
        state.first_h1_seen = True
        return
    if level in {2, 3}:
        state.toc.append(TocEntry(level=level, slug=slug, title=plain))
    inner = render_inline(raw_title, rewrite_link=state.rewrite_link)
    state.blocks.append(
        f'<h{level} id="{html.escape(slug, quote=True)}">{inner}</h{level}>'
    )


def _consume_paragraph(lines: list[str], idx: int, state: _ParseState) -> int:
    para_lines = [lines[idx].strip()]
    idx += 1
    while idx < len(lines) and not _is_block_start(lines, idx):
        para_lines.append(lines[idx].strip())
        idx += 1
    para_html = render_inline(
        " ".join(para_lines),
        rewrite_link=state.rewrite_link,
        resolve_code_link=state.resolve_code_link,
    )
    if state.pending_anchor:
        anchor = html.escape(state.pending_anchor, quote=True)
        state.blocks.append(f'<p id="{anchor}">{para_html}</p>')
        state.pending_anchor = None
    else:
        state.blocks.append(f"<p>{para_html}</p>")
    return idx


def _step_block(lines: list[str], idx: int, state: _ParseState) -> int:
    line = lines[idx]
    stripped = line.strip()
    if not stripped:
        return idx + 1
    if stripped.startswith("<!--"):
        while idx < len(lines) and "-->" not in lines[idx]:
            idx += 1
        return idx + 1
    anchor_match = _ANCHOR_ONLY_RE.match(stripped)
    if anchor_match is not None:
        state.pending_anchor = anchor_match.group(1)
        return idx + 1
    fence_match = _FENCE_RE.match(line)
    if fence_match is not None:
        block, next_idx = _consume_fence(lines, idx, fence_match.group(1) or "text")
        state.blocks.append(block)
        return next_idx
    if _MATH_BLOCK_OPEN_RE.match(line) or _MATH_BLOCK_SINGLE_RE.match(line):
        block, next_idx = _consume_math_block(lines, idx)
        state.blocks.append(block)
        return next_idx
    heading_match = _HEADING_RE.match(line)
    if heading_match is not None:
        _consume_heading(heading_match, state)
        return idx + 1
    return _step_structural_block(lines, idx, state)


def _step_structural_block(lines: list[str], idx: int, state: _ParseState) -> int:
    line = lines[idx]
    if _HR_RE.match(line):
        state.blocks.append("<hr>")
        return idx + 1
    if _is_table_at(lines, idx):
        block, next_idx = _render_table(
            lines,
            idx,
            rewrite_link=state.rewrite_link,
            resolve_code_link=state.resolve_code_link,
        )
        state.blocks.append(block)
        return next_idx
    if line.lstrip().startswith(">"):
        block, next_idx = _render_blockquote(
            lines,
            idx,
            rewrite_link=state.rewrite_link,
            resolve_code_link=state.resolve_code_link,
        )
        state.blocks.append(block)
        return next_idx
    if _UL_RE.match(line) or _OL_RE.match(line):
        block, next_idx = _render_list(
            lines,
            idx,
            ordered=_OL_RE.match(line) is not None,
            rewrite_link=state.rewrite_link,
            resolve_code_link=state.resolve_code_link,
        )
        state.blocks.append(block)
        return next_idx
    return _consume_paragraph(lines, idx, state)


def render_markdown(
    text: str,
    *,
    rewrite_link: LinkRewriter | None = None,
    resolve_code_link: CodeLinkResolver | None = None,
    strip_first_h1: bool = False,
) -> RenderedMarkdown:
    lines = text.lstrip("\ufeff").splitlines()
    state = _ParseState(
        rewrite_link=rewrite_link,
        resolve_code_link=resolve_code_link,
        strip_first_h1=strip_first_h1,
    )
    idx = 0
    while idx < len(lines):
        idx = _step_block(lines, idx, state)
    return RenderedMarkdown(
        html="\n".join(state.blocks), title=state.doc_title, toc=tuple(state.toc)
    )
