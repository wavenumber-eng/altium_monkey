"""Build the standalone Monkey-themed Rust documentation portal (altium-monkey.rs).

Run from the repository root:

    python tools/build_rust_docs.py
    python tools/build_rust_docs.py --main-docs-url ../site/index.html
    python tools/build_rust_docs.py --rustdoc-dir target/doc
    python tools/build_rust_docs.py --check
    python tools/build_rust_docs.py --serve
"""

from __future__ import annotations

import argparse
import functools
import html
import http.server
import json
import posixpath
import re
import shutil
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

from _docs_site._markdown import TocEntry, render_markdown
from _docs_site._templates import (
    HERO_MONKEY_SVG,
    MONKEY_ASCII_ART,
    SITE_JS,
    NavLink,
    NavSection,
    render_page,
    resolve_portal_href,
)
from generate_docs import load_release_notes


REPO_ROOT = Path(__file__).resolve().parents[1]
RUST_DOCS_ROOT = REPO_ROOT / "docs" / "rust"
ASSETS_ROOT = REPO_ROOT / "assets"
RELEASE_CODENAME = "santy-claws"
RELEASE_CHANNEL = "prerelease"
VALID_RELEASE_CHANNELS = ("prerelease", "stable")
VALID_CLI_CHANNELS = ("auto", "prerelease", "stable")

_VERSION_RE = re.compile(r'^__version__\s*=\s*"([^"]+)"', re.MULTILINE)
_HREF_RE = re.compile(r'href="([^"]+)"')
_ASSET_SRC_RE = re.compile(r'(?:src|data-paper-src|data-dark-src)="([^"]+)"')
_ID_RE = re.compile(r'\bid="([^"]+)"')


@dataclass(frozen=True)
class RustPageSpec:
    key: str
    src_name: str
    dest_rel: str
    nav_label: str
    card_badge: str
    card_summary: str


@dataclass(frozen=True)
class SearchRecord:
    title: str
    section: str
    href: str
    keywords: str


RUST_PAGES: tuple[RustPageSpec, ...] = (
    RustPageSpec(
        key="home",
        src_name="index.md",
        dest_rel="index.html",
        nav_label="Overview",
        card_badge="Portal",
        card_summary="Pre-Release status, crate architecture map, safety policy, and quick start.",
    ),
    RustPageSpec(
        key="crates",
        src_name="crates.md",
        dest_rel="crates.html",
        nav_label="Crates Reference",
        card_badge="Workspace",
        card_summary="Crate-by-crate breakdown, dependency layering, unsafe_code policy, and Cargo usage.",
    ),
    RustPageSpec(
        key="fab",
        src_name="fab.md",
        dest_rel="fab.html",
        nav_label="Fab & ODB++",
        card_badge="Fabrication",
        card_summary="Fab / FabView pipeline: Gerber, NC drill, IPC-2581B, ODB++ v8.1u4, SVG, PnP/BOM, Virtual Layers, and Micro-STEP.",
    ),
    RustPageSpec(
        key="multiboard",
        src_name="multiboard.md",
        dest_rel="multiboard.html",
        nav_label="Multi-Board",
        card_badge="Experimental",
        card_summary=".PrjMbd manifests, .MbsDoc graphs, cross-board netlists, C0 AltiumSystem, and .MbaDoc pose writing.",
    ),
    RustPageSpec(
        key="cookbook",
        src_name="cookbook.md",
        dest_rel="cookbook.html",
        nav_label="Cookbook",
        card_badge="Recipes",
        card_summary="End-to-end Rust recipes for PcbDoc, SchDoc, PrjPcb, Fab outputs, ODB++ & virtual layers, and diagnostics.",
    ),
)


def _read_version(repo_root: Path) -> str:
    candidates = (
        repo_root / "src" / "py" / "altium_monkey" / "_version.py",
        repo_root.parent / "src" / "py" / "altium_monkey" / "_version.py",
    )
    for path in candidates:
        if path.is_file():
            match = _VERSION_RE.search(path.read_text(encoding="utf-8"))
            if match is not None:
                return match.group(1)
    return "dev"


def resolve_release_channel(
    channel: str,
    *,
    version: str,
    releases_dir: Path,
    default_channel: str = RELEASE_CHANNEL,
) -> str:
    """Resolve CLI/build channel ('auto' | 'prerelease' | 'stable') to 'prerelease' or 'stable'."""
    if channel not in VALID_CLI_CHANNELS:
        raise ValueError(f"Unsupported channel: {channel!r}")
    if default_channel not in VALID_RELEASE_CHANNELS:
        raise ValueError(f"Unsupported default RELEASE_CHANNEL: {default_channel!r}")
    if channel in VALID_RELEASE_CHANNELS:
        return channel
    if default_channel == "prerelease":
        return "prerelease"
    known_versions = {entry.version for entry in load_release_notes(releases_dir)}
    if version not in known_versions:
        return "prerelease"
    return "stable"


def _write_html(out_dir: Path, rel_path: str, content: str) -> None:
    target = out_dir / rel_path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8", newline="\n")


def _copy_rust_site_assets(repo_root: Path, out_dir: Path) -> None:
    src_assets = repo_root / "assets"
    dest_assets = out_dir / "assets"
    dest_assets.mkdir(parents=True, exist_ok=True)

    for filename in ("altium-monkey-docs.css", "wn-media-viewer.js"):
        src_file = src_assets / filename
        if src_file.is_file():
            shutil.copy2(src_file, dest_assets / filename)

    src_fonts = src_assets / "fonts"
    if src_fonts.is_dir():
        shutil.copytree(src_fonts, dest_assets / "fonts", dirs_exist_ok=True)


def _build_route_map() -> dict[str, str]:
    return {page.src_name: page.dest_rel for page in RUST_PAGES}


def _make_link_rewriter(
    dest_rel: str,
    routes: dict[str, str],
) -> object:
    dest_dir = posixpath.dirname(dest_rel)

    def _rewrite(href: str) -> str:
        if not href or href.startswith(("http://", "https://", "mailto:", "#")):
            return href
        target_part, _, frag = href.partition("#")
        normalized = posixpath.normpath(target_part)
        mapped = routes.get(normalized)
        if mapped is None:
            return href
        rel_href = posixpath.relpath(mapped, dest_dir or ".")
        return f"{rel_href}#{frag}" if frag else rel_href

    return _rewrite


def _build_sidebar(*, has_rustdoc: bool) -> tuple[NavSection, ...]:
    sections: list[NavSection] = [
        NavSection(
            "Rust Portal",
            links=tuple(NavLink(page.nav_label, page.dest_rel) for page in RUST_PAGES),
        )
    ]
    if has_rustdoc:
        sections.append(
            NavSection(
                "Crate API",
                links=(NavLink("Crate API (rustdoc)", "api/index.html"),),
            )
        )
    return tuple(sections)


def _build_top_items(page_rel_path: str) -> tuple[tuple[str, str, str], ...]:
    depth = page_rel_path.count("/")
    prefix = "../" * depth
    return (
        ("home", "Home", f"{prefix}index.html"),
        ("crates", "Crates", f"{prefix}crates.html"),
        ("fab", "Fab & ODB++", f"{prefix}fab.html"),
        ("multiboard", "Multi-Board", f"{prefix}multiboard.html"),
        ("cookbook", "Cookbook", f"{prefix}cookbook.html"),
    )


def _build_portal_links(
    *,
    main_docs_url: str | None,
    has_rustdoc: bool,
) -> tuple[tuple[str, str, bool], ...]:
    links: list[tuple[str, str, bool]] = []
    if has_rustdoc:
        links.append(("Crate API (rustdoc)", "api/index.html", False))
    if main_docs_url and main_docs_url.strip():
        links.append(("Python & CLI Docs", main_docs_url.strip(), True))
    return tuple(links)


def _render_home_hero() -> str:
    return (
        '<header class="monkey-mark">'
        f'<pre class="monkey-art" role="img" aria-label="altium-monkey.rs logo">{html.escape(MONKEY_ASCII_ART)}</pre>'
        f"{HERO_MONKEY_SVG}"
        '<div class="monkey-caption">'
        '<h1 class="monkey-title">altium-monkey.rs</h1>'
        '<p class="monkey-tagline">Rust Power-User Docs &mdash; native crates for Altium Designer I/O, fabrication, and multi-board systems</p>'
        "</div>"
        "</header>"
    )


def _render_home_cards(
    *,
    main_docs_url: str | None,
    has_rustdoc: bool,
) -> str:
    cards: list[str] = []
    for page in RUST_PAGES:
        if page.key == "home":
            continue
        badge_kind = "warning" if page.key == "multiboard" else "new"
        cards.append(
            f'<a class="mk-card" href="{html.escape(page.dest_rel, quote=True)}">'
            f'<span class="mk-badge" data-kind="{badge_kind}">{html.escape(page.card_badge)}</span>'
            f"<h3>{html.escape(page.nav_label)}</h3>"
            f"<p>{html.escape(page.card_summary)}</p>"
            "</a>"
        )
    if has_rustdoc:
        cards.append(
            '<a class="mk-card" href="api/index.html">'
            '<span class="mk-badge" data-kind="fixed">rustdoc &#8599;</span>'
            "<h3>Crate API Reference</h3>"
            "<p>Generated <code>cargo doc</code> module, struct, trait, and function reference for workspace crates.</p>"
            "</a>"
        )
    if main_docs_url and main_docs_url.strip():
        resolved = resolve_portal_href(main_docs_url.strip(), "index.html")
        cards.append(
            f'<a class="mk-card" data-external-portal="true" href="{html.escape(resolved, quote=True)}">'
            '<span class="mk-badge" data-kind="info">Main Portal &#8599;</span>'
            "<h3>Python &amp; CLI Docs</h3>"
            "<p>Concepts, Python API reference, Examples gallery, AOD register, and <code>acr</code> CLI docs.</p>"
            "</a>"
        )
    return (
        '<h2 id="portal-guides">Portal Navigation</h2>'
        f'<div class="mk-card-grid">{"".join(cards)}</div>'
    )


def _mount_rustdoc(
    *,
    rustdoc_dir: Path,
    out_dir: Path,
    version: str,
    codename: str,
    channel: str,
    sidebar: tuple[NavSection, ...],
    portal_links: tuple[tuple[str, str, bool], ...],
) -> None:
    source = rustdoc_dir.resolve()
    if not source.is_dir():
        raise FileNotFoundError(f"rustdoc directory does not exist: {source}")
    api_dest = out_dir / "api"
    shutil.copytree(source, api_dest, dirs_exist_ok=True)
    if (api_dest / "index.html").is_file():
        return

    crate_dirs = sorted(
        child.name
        for child in api_dest.iterdir()
        if child.is_dir() and (child / "index.html").is_file()
    )
    cards = "".join(
        f'<a class="mk-card" href="{html.escape(crate, quote=True)}/index.html">'
        '<span class="mk-badge" data-kind="fixed">rustdoc</span>'
        f"<h3>{html.escape(crate)}</h3>"
        f"<p>Generated Rust API documentation for <code>{html.escape(crate)}</code>.</p>"
        "</a>"
        for crate in crate_dirs
    )
    body = (
        "<h1>Crate API Reference (rustdoc)</h1>"
        "<p>Select a workspace crate below to browse its generated <code>rustdoc</code> API reference.</p>"
        f'<div class="mk-card-grid">{cards}</div>'
    )
    _write_html(
        out_dir,
        "api/index.html",
        render_page(
            title="Crate API Reference",
            version=version,
            codename=codename,
            channel=channel,
            page_rel_path="api/index.html",
            active_section="api",
            sidebar=sidebar,
            body_html=body,
            site_brand="altium-monkey.rs",
            title_suffix="altium-monkey.rs",
            footer_brand="altium-monkey.rs · Rust Power-User Docs",
            search_placeholder="Search Rust crates, Fab, ODB++...",
            top_items=_build_top_items("api/index.html"),
            portal_links=portal_links,
        ),
    )


def build_rust_site(
    *,
    repo_root: Path = REPO_ROOT,
    out_dir: Path | None = None,
    main_docs_url: str | None = None,
    rustdoc_dir: Path | None = None,
    codename: str = RELEASE_CODENAME,
    channel: str = "auto",
) -> Path:
    dest = out_dir or (repo_root / "site_rust")
    if dest.exists():
        shutil.rmtree(dest)
    dest.mkdir(parents=True, exist_ok=True)

    docs_dir = repo_root / "docs" / "rust"
    normalized_main_url = (
        main_docs_url.strip() if main_docs_url and main_docs_url.strip() else None
    )
    has_rustdoc = rustdoc_dir is not None
    version = _read_version(repo_root)
    resolved_channel = resolve_release_channel(
        channel,
        version=version,
        releases_dir=repo_root / "docs" / "releases",
    )
    routes = _build_route_map()
    sidebar = _build_sidebar(has_rustdoc=has_rustdoc)
    portal_links = _build_portal_links(
        main_docs_url=normalized_main_url,
        has_rustdoc=has_rustdoc,
    )
    search_records: list[SearchRecord] = []

    _copy_rust_site_assets(repo_root, dest)

    if rustdoc_dir is not None:
        _mount_rustdoc(
            rustdoc_dir=rustdoc_dir,
            out_dir=dest,
            version=version,
            codename=codename,
            channel=resolved_channel,
            sidebar=sidebar,
            portal_links=portal_links,
        )
        search_records.append(
            SearchRecord(
                title="Crate API Reference (rustdoc)",
                section="Crate API",
                href="api/index.html",
                keywords="rustdoc api reference structs traits functions",
            )
        )

    for page in RUST_PAGES:
        src_path = docs_dir / page.src_name
        if not src_path.is_file():
            raise FileNotFoundError(f"Missing Rust documentation page: {src_path}")

        rewrite = _make_link_rewriter(page.dest_rel, routes)
        is_home = page.key == "home"
        rendered = render_markdown(
            src_path.read_text(encoding="utf-8"),
            rewrite_link=rewrite,  # type: ignore[arg-type]
            strip_first_h1=is_home,
        )
        toc: tuple[TocEntry, ...] = rendered.toc
        if is_home:
            cards_html = _render_home_cards(
                main_docs_url=normalized_main_url,
                has_rustdoc=has_rustdoc,
            )
            body_html = "\n".join([_render_home_hero(), rendered.html, cards_html])
            toc = (*rendered.toc, TocEntry(2, "portal-guides", "Portal Navigation"))
            title = "Rust Power-User Docs"
        else:
            body_html = rendered.html
            title = rendered.title or page.nav_label

        page_html = render_page(
            title=title,
            version=version,
            codename=codename,
            channel=resolved_channel,
            page_rel_path=page.dest_rel,
            active_section=page.key,
            sidebar=sidebar,
            body_html=body_html,
            toc=toc,
            site_brand="altium-monkey.rs",
            title_suffix="altium-monkey.rs",
            footer_brand="altium-monkey.rs · Rust Power-User Docs",
            search_placeholder="Search Rust crates, Fab, ODB++...",
            top_items=_build_top_items(page.dest_rel),
            portal_links=portal_links,
        )
        _write_html(dest, page.dest_rel, page_html)

        search_records.append(
            SearchRecord(
                title=title,
                section=page.card_badge,
                href=page.dest_rel,
                keywords=f"rust {page.key} {page.nav_label} {page.card_summary}",
            )
        )
        for entry in rendered.toc:
            if entry.level == 2:
                search_records.append(
                    SearchRecord(
                        title=entry.title,
                        section=page.nav_label,
                        href=f"{page.dest_rel}#{entry.slug}",
                        keywords=f"rust {page.key} {entry.title}",
                    )
                )

    search_payload = [
        {
            "title": record.title,
            "section": record.section,
            "href": record.href,
            "keywords": record.keywords,
        }
        for record in search_records
    ]
    (dest / "assets").mkdir(parents=True, exist_ok=True)
    (dest / "assets" / "search-index.js").write_text(
        "window.AM_SEARCH_INDEX = "
        + json.dumps(search_payload, ensure_ascii=False)
        + ";\n",
        encoding="utf-8",
        newline="\n",
    )
    (dest / "assets" / "docs-site.js").write_text(
        SITE_JS, encoding="utf-8", newline="\n"
    )
    return dest


def _is_skipped_link_check_html(site_dir: Path, html_file: Path) -> bool:
    if html_file.name == "demo.html":
        return True
    rel = html_file.relative_to(site_dir).as_posix()
    # rustdoc -D warnings verifies links inside generated rustdoc pages.
    return rel.startswith("api/")


def check_internal_links(site_dir: Path) -> list[str]:
    broken: list[str] = []
    root = site_dir.resolve()
    ids_by_file: dict[Path, set[str]] = {}
    texts_by_file: dict[Path, str] = {}
    html_files = sorted(site_dir.rglob("*.html"))

    for html_file in html_files:
        if _is_skipped_link_check_html(site_dir, html_file):
            continue
        resolved_file = html_file.resolve()
        text = html_file.read_text(encoding="utf-8")
        texts_by_file[resolved_file] = text
        ids_by_file[resolved_file] = set(_ID_RE.findall(text))

    for html_file in html_files:
        if _is_skipped_link_check_html(site_dir, html_file):
            continue
        resolved_self = html_file.resolve()
        text = texts_by_file[resolved_self]
        rel_self = html_file.relative_to(site_dir)

        for match in _HREF_RE.finditer(text):
            href = match.group(1).strip()
            if not href or href.startswith(("http://", "https://", "mailto:", "javascript:")):
                continue
            tag_start = text.rfind("<", 0, match.start())
            tag_end = text.find(">", match.end())
            if (
                tag_start != -1
                and tag_end != -1
                and 'data-external-portal="true"' in text[tag_start : tag_end + 1]
            ):
                continue
            if "#" in href:
                target_part, fragment = href.split("#", 1)
            else:
                target_part, fragment = href, ""
            if target_part:
                resolved = (html_file.parent / target_part).resolve()
                try:
                    resolved.relative_to(root)
                except ValueError:
                    broken.append(f"{rel_self} -> {href}")
                    continue
                if not resolved.exists():
                    broken.append(f"{rel_self} -> {href}")
                    continue
            else:
                resolved = resolved_self
            if fragment and resolved.suffix.lower() == ".html":
                target_ids = ids_by_file.get(resolved)
                if target_ids is None:
                    target_ids = set(_ID_RE.findall(resolved.read_text(encoding="utf-8")))
                    ids_by_file[resolved] = target_ids
                if fragment not in target_ids:
                    broken.append(
                        f"{rel_self} -> {href} (missing anchor #{fragment})"
                    )

        for match in _ASSET_SRC_RE.finditer(text):
            src = match.group(1).strip()
            if not src or src.startswith(("http://", "https://", "data:", "//")):
                continue
            target_part = src.split("#", 1)[0].split("?", 1)[0]
            resolved = (html_file.parent / target_part).resolve()
            try:
                resolved.relative_to(root)
            except ValueError:
                broken.append(f"{rel_self} -> asset {src}")
                continue
            if not resolved.is_file():
                broken.append(f"{rel_self} -> missing asset {src}")

    return broken


def _serve_dir(site_dir: Path, port: int) -> None:
    handler = functools.partial(
        http.server.SimpleHTTPRequestHandler, directory=str(site_dir)
    )
    with http.server.ThreadingHTTPServer(("127.0.0.1", port), handler) as server:
        print(
            f"Serving {site_dir} at http://127.0.0.1:{port}/index.html (Ctrl+C to stop)"
        )
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(
        description="Build the standalone Rust documentation portal (altium-monkey.rs)."
    )
    parser.add_argument(
        "--output",
        "--out",
        dest="output",
        type=Path,
        default=None,
        help="Output directory (default: site_rust/).",
    )
    parser.add_argument(
        "--main-docs-url",
        type=str,
        default=None,
        help="Optional back-link URL (absolute or relative, e.g. ../site/index.html) to the main Python/CLI docs site.",
    )
    parser.add_argument(
        "--rustdoc-dir",
        type=Path,
        default=None,
        help="Optional prebuilt cargo doc directory to mount at <output>/api/.",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="Build into a temp folder and verify 0 broken internal links.",
    )
    parser.add_argument(
        "--serve",
        action="store_true",
        help="Serve the built site locally after building.",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=8766,
        help="Local server port when using --serve (default: 8766).",
    )
    parser.add_argument(
        "--channel",
        choices=VALID_CLI_CHANNELS,
        default="auto",
        help="Release channel treatment: 'auto' (default), 'prerelease', or 'stable'.",
    )
    args = parser.parse_args(argv)

    if args.check:
        with tempfile.TemporaryDirectory(prefix="am_rust_docs_check_") as tmp:
            built = build_rust_site(
                out_dir=Path(tmp) / "site_rust",
                main_docs_url=args.main_docs_url,
                rustdoc_dir=args.rustdoc_dir,
                channel=args.channel,
            )
            broken = check_internal_links(built)
            if broken:
                print("Broken internal links found:", file=sys.stderr)
                for item in broken[:40]:
                    print(f"  - {item}", file=sys.stderr)
                return 1
            page_count = sum(1 for _ in built.rglob("*.html"))
            print(
                f"OK: built {page_count} Rust portal HTML pages with 0 broken internal links."
            )
            return 0

    built = build_rust_site(
        out_dir=args.output,
        main_docs_url=args.main_docs_url,
        rustdoc_dir=args.rustdoc_dir,
        channel=args.channel,
    )
    page_count = sum(1 for _ in built.rglob("*.html"))
    print(f"Built {page_count} Rust portal HTML pages into {built}")
    if args.serve:
        _serve_dir(built, args.port)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
