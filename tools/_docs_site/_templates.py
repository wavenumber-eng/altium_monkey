"""HTML5 shell templates and interactive client script for the Monkey Kit docs site."""

from __future__ import annotations

from datetime import datetime, timezone
import html
import os
import re
import subprocess
from dataclasses import dataclass
from functools import lru_cache

from ._markdown import TocEntry


_CHAPTER_HEADING_RE = re.compile(r"^\d+\.\s+")
_FIRST_H2_RE = re.compile(r"<h2\b")
_AUTO_TOC_MARKER = "<!-- AUTO_TOC -->"


def _inject_article_toc(body_html: str, toc: list[TocEntry]) -> str:
    """Insert an in-article Contents card at the top of numbered deep-dive monographs
    (or any page with an explicit <!-- AUTO_TOC --> marker)."""
    has_marker = _AUTO_TOC_MARKER in body_html
    h2_items = [item for item in toc if item.level == 2]
    numbered_h2 = sum(1 for item in h2_items if _CHAPTER_HEADING_RE.match(item.title))
    if not h2_items or (not has_marker and numbered_h2 < 4):
        return body_html.replace(_AUTO_TOC_MARKER, "")

    items_html = "".join(
        f'<li><a href="#{html.escape(item.slug, quote=True)}">'
        f"{html.escape(item.title)}</a></li>"
        for item in h2_items
    )
    toc_block = (
        '<nav class="mk-article-toc" aria-label="Contents">'
        '<div class="mk-article-toc-title">Contents</div>'
        f"<ul>{items_html}</ul>"
        "</nav>\n"
    )
    if has_marker:
        return body_html.replace(_AUTO_TOC_MARKER, toc_block, 1)
    match = _FIRST_H2_RE.search(body_html)
    if not match:
        return body_html
    return body_html[: match.start()] + toc_block + body_html[match.start() :]


@lru_cache(maxsize=1)
def _default_build_stamp() -> str:
    now = datetime.now(timezone.utc).strftime("%Y.%m.%d %H:%M UTC")
    sha = os.environ.get("GITHUB_SHA", "").strip()[:7]
    if not sha:
        try:
            proc = subprocess.run(
                ["git", "rev-parse", "--short", "HEAD"],
                capture_output=True,
                text=True,
                timeout=2,
                check=False,
            )
            if proc.returncode == 0:
                sha = proc.stdout.strip()[:7]
        except OSError:
            sha = ""
    return f"{now} ({sha})" if sha else now


MONKEY_ASCII_ART = """          ▓▓▓▓▓▓▓▓▓▓
        ▓▓▓▓▓▓▓▓▓▓▓▓▓▓
      ▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓
    ▓▓▓▓░░░░░░▓▓░░░░░░▓▓▓▓
░░░░▓▓░░░░░░░░░░░░░░░░░░▓▓░░░░
░░░░▓▓░░████░░░░░░████░░▓▓░░░░
  ░░▓▓░░  ██░░░░░░  ██░░▓▓░░
    ▓▓░░░░░░░░░░░░░░░░░░▓▓
      ▓▓░░░░░░░░░░░░░░▓▓
        ▓▓▓▓░░░░░░▓▓▓▓
            ▓▓▓▓▓▓        ░░
          ▓▓▓▓▓▓▓▓▓▓      ▓▓
          ▓▓▓▓▓▓▓▓▓▓    ▓▓▓▓
        ▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓
        ▓▓▓▓░░▓▓░░▓▓▓▓"""


def _build_mini_monkey_svg(
    art: str,
    *,
    css_class: str = "mk-brand-monkey",
    aria_label: str | None = None,
) -> str:
    """Build a crisp aspect-matched inline SVG icon from the ASCII monkey art."""
    cell_w, cell_h = 11, 21
    opacity_map = {"█": "1", "▓": "0.82", "░": "0.34"}
    lines = art.splitlines()
    cols = max((len(line) for line in lines), default=1)
    rows = len(lines)
    rects: list[str] = []
    for y, line in enumerate(lines):
        x = 0
        while x < len(line):
            ch = line[x]
            op = opacity_map.get(ch)
            if op is None:
                x += 1
                continue
            end = x + 1
            while end < len(line) and line[end] == ch:
                end += 1
            rects.append(
                f'<rect x="{x * cell_w}" y="{y * cell_h}" '
                f'width="{(end - x) * cell_w}" height="{cell_h}" '
                f'fill="currentColor" opacity="{op}"/>'
            )
            x = end
    a11y = (
        f'role="img" aria-label="{html.escape(aria_label, quote=True)}"'
        if aria_label
        else 'aria-hidden="true" focusable="false"'
    )
    return (
        f'<svg class="{css_class}" viewBox="0 0 {cols * cell_w} {rows * cell_h}" '
        f'shape-rendering="crispEdges" {a11y}>{"".join(rects)}</svg>'
    )


MINI_MONKEY_SVG = _build_mini_monkey_svg(MONKEY_ASCII_ART)
HERO_MONKEY_SVG = _build_mini_monkey_svg(
    MONKEY_ASCII_ART,
    css_class="monkey-art-svg",
    aria_label="altium monkey logo",
)


@dataclass(frozen=True)
class NavLink:
    label: str
    href: str


@dataclass(frozen=True)
class NavGroup:
    heading: str
    links: tuple[NavLink, ...]
    default_open: bool = True


@dataclass(frozen=True)
class NavSection:
    heading: str
    links: tuple[NavLink, ...] = ()
    groups: tuple[NavGroup, ...] = ()


def relative_prefix(page_rel_path: str) -> str:
    depth = page_rel_path.count("/")
    return "../" * depth


def resolve_portal_href(url: str, page_rel_path: str) -> str:
    """Resolve an external portal URL relative to the current page when not absolute."""
    cleaned = url.strip()
    if cleaned.startswith(("http://", "https://", "/", "//")):
        return cleaned
    return f"{relative_prefix(page_rel_path)}{cleaned}"


def render_page(
    *,
    title: str,
    version: str,
    page_rel_path: str,
    active_section: str,
    sidebar: tuple[NavSection, ...],
    body_html: str,
    toc: tuple[TocEntry, ...] = (),
    codename: str = "",
    channel: str = "stable",
    built_at: str | None = None,
    rust_url: str | None = None,
    site_brand: str = "altium monkey",
    title_suffix: str = "altium-monkey",
    footer_brand: str = "altium-monkey",
    version_badge_override: str | None = None,
    search_placeholder: str = "Search docs, examples, API...",
    top_items: tuple[tuple[str, str, str], ...] | None = None,
    portal_links: tuple[tuple[str, str, bool], ...] = (),
) -> str:
    prefix = relative_prefix(page_rel_path)
    resolved_top_items = (
        top_items
        if top_items is not None
        else (
            ("home", "Home", f"{prefix}index.html"),
            ("guides", "Guides", f"{prefix}guides/index.html"),
            ("cli", "CLI", f"{prefix}cli/index.html"),
            ("examples", "Examples", f"{prefix}examples/index.html"),
            ("api", "API Reference", f"{prefix}api/index.html"),
            ("aod", "AOD Register", f"{prefix}aod.html"),
            ("contracts", "Contracts", f"{prefix}contracts/index.html"),
            ("releases", "Releases", f"{prefix}releases/index.html"),
            ("fonts", "Fonts", f"{prefix}fonts/index.html"),
        )
    )
    topnav_html = "".join(
        f'<a href="{html.escape(href, quote=True)}"'
        f"{' data-active="true"' if key == active_section else ''}>"
        f"{html.escape(label)}</a>"
        for key, label, href in resolved_top_items
    )
    if rust_url and rust_url.strip():
        rust_href = resolve_portal_href(rust_url, page_rel_path)
        topnav_html += (
            f'<a class="mk-portal-link" data-external-portal="true" '
            f'href="{html.escape(rust_href, quote=True)}">Rust Docs &#8599;</a>'
        )
    for portal_label, portal_target, is_external in portal_links:
        cleaned = portal_target.strip()
        if not cleaned:
            continue
        if is_external:
            resolved_href = resolve_portal_href(cleaned, page_rel_path)
            ext_attr = ' data-external-portal="true"'
        else:
            resolved_href = f"{prefix}{cleaned}"
            ext_attr = ""
        topnav_html += (
            f'<a class="mk-portal-link"{ext_attr} '
            f'href="{html.escape(resolved_href, quote=True)}">'
            f"{html.escape(portal_label)} &#8599;</a>"
        )

    sidebar_parts: list[str] = [
        '<div class="mk-drawer-head">'
        '<span class="eyebrow" style="margin:0;">Navigation</span>'
        '<button type="button" class="mk-drawer-close" id="mk-drawer-close" aria-label="Close navigation">&times;</button>'
        "</div>"
        f'<nav class="mk-drawer-topnav" aria-label="Sections">{topnav_html}</nav>'
        '<div class="mk-search-box">'
        f'<input type="search" id="mk-global-search" placeholder="{html.escape(search_placeholder, quote=True)}" aria-label="Search documentation">'
        '<div class="mk-search-results" id="mk-search-results"></div>'
        "</div>"
    ]
    def _render_nav_links(links: tuple[NavLink, ...]) -> str:
        items: list[str] = ["<ul>"]
        for link in links:
            full_href = f"{prefix}{link.href}"
            active_attr = ' data-active="true"' if link.href == page_rel_path else ""
            items.append(
                f'<li><a href="{html.escape(full_href, quote=True)}"{active_attr}>'
                f"{html.escape(link.label)}</a></li>"
            )
        items.append("</ul>")
        return "".join(items)

    for section in sidebar:
        sidebar_parts.append(f"<h3>{html.escape(section.heading)}</h3>")
        if section.links:
            sidebar_parts.append(_render_nav_links(section.links))
        for group in section.groups:
            is_open = group.default_open or any(
                link.href == page_rel_path for link in group.links
            )
            open_attr = " open" if is_open else ""
            sidebar_parts.append(
                f'<details class="mk-nav-group"{open_attr}>'
                f'<summary class="mk-nav-group-title">{html.escape(group.heading)}</summary>'
                f"{_render_nav_links(group.links)}"
                "</details>"
            )

    body_html = _inject_article_toc(body_html, toc)
    toc_html = ""
    inline_toc_html = ""
    no_toc_attr = ' data-no-toc="true"'
    if toc:
        no_toc_attr = ""
        toc_items = "".join(
            f'<li data-level="{item.level}">'
            f'<a href="#{html.escape(item.slug, quote=True)}">{html.escape(item.title)}</a>'
            "</li>"
            for item in toc
        )
        toc_html = (
            f'<aside class="mk-toc"><h4>On This Page</h4><ul>{toc_items}</ul></aside>'
        )
        inline_toc_html = (
            '<details class="mk-inline-toc">'
            f"<summary>On This Page ({len(toc)})</summary>"
            f"<ul>{toc_items}</ul>"
            "</details>"
        )

    if channel not in {"prerelease", "stable"}:
        raise ValueError(f"Unsupported docs channel: {channel!r}")
    is_prerelease = channel == "prerelease"

    if version_badge_override is not None:
        version_badge = html.escape(version_badge_override)
    else:
        badge_parts = [f"v{html.escape(version)}"]
        if codename:
            badge_parts.append(html.escape(codename))
        if is_prerelease:
            badge_parts.append("pre-release")
        version_badge = " &middot; ".join(badge_parts)

    robots_meta = (
        '<meta name="robots" content="noindex, nofollow">\n'
        if is_prerelease
        else ""
    )
    prerelease_banner = ""
    if is_prerelease:
        ver_label = (
            f"<code>v{html.escape(version)}</code> &middot; "
            f"<code>{html.escape(codename)}</code>"
            if codename
            else f"<code>v{html.escape(version)}</code>"
        )
        prerelease_banner = (
            '<div class="mk-prerelease-banner" role="status" '
            'aria-label="Pre-release documentation notice">\n'
            '  <div class="mk-prerelease-banner-inner">\n'
            '    <span class="mk-badge" data-kind="warning">Pre-release</span>\n'
            f"    <span><strong>Pre-release / Bleeding-edge ({ver_label})</strong> &mdash; "
            "Work-in-progress documentation built from <code>main</code>. "
            "Features documented here may not yet be published to PyPI and can change "
            "before the next stable release.</span>\n"
            "  </div>\n"
            "</div>\n"
        )

    has_math = 'class="mk-math-' in body_html
    katex_head = (
        '<link rel="stylesheet" href="https://cdn.jsdelivr.net/npm/katex@0.16.11/dist/katex.min.css">\n'
        if has_math
        else ""
    )
    katex_scripts = (
        '<script defer src="https://cdn.jsdelivr.net/npm/katex@0.16.11/dist/katex.min.js"></script>\n'
        '<script defer src="https://cdn.jsdelivr.net/npm/katex@0.16.11/dist/contrib/auto-render.min.js" '
        'onload="document.querySelectorAll(\'.mk-math-inline, .mk-math-block\').forEach(function(el){'
        "renderMathInElement(el,{delimiters:[{left:'$$',right:'$$',display:true},"
        "{left:'$',right:'$',display:false}],throwOnError:false});});\"></script>\n"
        if has_math
        else ""
    )

    build_stamp = html.escape(built_at if built_at is not None else _default_build_stamp())
    footer_html = (
        '<footer class="mk-page-footer">'
        f"<span>{html.escape(footer_brand)} {version_badge}</span>"
        f'<span class="mk-page-footer-sep">&middot;</span>'
        f"<span>Docs updated {build_stamp}</span>"
        "</footer>"
    )
    return (
        "<!DOCTYPE html>\n"
        '<html lang="en" data-theme="amber" data-font="stroke">\n'
        "<head>\n"
        '<meta charset="utf-8">\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
        f"{robots_meta}"
        f"<title>{html.escape(title)} — {html.escape(title_suffix)}</title>\n"
        f'<link rel="stylesheet" href="{html.escape(prefix, quote=True)}assets/altium-monkey-docs.css">\n'
        f"{katex_head}"
        "<script>"
        "(function(){try{"
        "var t=localStorage.getItem('am-docs-theme');"
        "if(t==='light'||t==='amber')document.documentElement.setAttribute('data-theme',t);"
        "var f=localStorage.getItem('am-docs-font');"
        "if(f==='stroke'||f==='stroke-sans'||f==='stroke-serif')document.documentElement.setAttribute('data-font',f);"
        "if(localStorage.getItem('am-docs-sidebar')==='collapsed')document.documentElement.setAttribute('data-sidebar-collapsed','true');"
        "}catch(e){}})();"
        "</script>\n"
        "</head>\n"
        f'<body data-root-prefix="{html.escape(prefix, quote=True)}">\n'
        '<header class="mk-topbar">\n'
        '  <div class="mk-topbar-left">\n'
        '    <button type="button" class="mk-nav-toggle" id="mk-sidebar-toggle" aria-controls="mk-sidebar" aria-expanded="false" title="Toggle navigation sidebar">&#9776; Nav</button>\n'
        f'    <a class="mk-brand" href="{html.escape(prefix, quote=True)}index.html">'
        f"{MINI_MONKEY_SVG}"
        f'<span>{html.escape(site_brand)}</span> <small class="mk-version-pill" data-channel="{channel}">{version_badge}</small></a>\n'
        "  </div>\n"
        f'  <nav class="mk-topnav" aria-label="Primary">{topnav_html}</nav>\n'
        '  <div class="mk-controls">\n'
        '    <div class="mk-pill-group" role="group" aria-label="Color theme">\n'
        '      <button type="button" data-set-theme="amber" title="Amber phosphor dark theme">Amber</button>\n'
        '      <button type="button" data-set-theme="light" title="Light engineering paper theme">Light</button>\n'
        "    </div>\n"
        '    <div class="mk-pill-group" role="group" aria-label="Font family">\n'
        '      <button type="button" data-set-font="stroke" title="Altium Stroke Default">Stroke</button>\n'
        '      <button type="button" data-set-font="stroke-sans" title="Altium Stroke Sans">Sans</button>\n'
        '      <button type="button" data-set-font="stroke-serif" title="Altium Stroke Serif">Serif</button>\n'
        "    </div>\n"
        "  </div>\n"
        "</header>\n"
        f"{prerelease_banner}"
        '<div class="mk-backdrop" id="mk-backdrop" hidden></div>\n'
        f'<div class="mk-shell"{no_toc_attr}>\n'
        f'  <aside class="mk-sidebar" id="mk-sidebar" aria-label="Documentation navigation">{"".join(sidebar_parts)}</aside>\n'
        f'  <main class="mk-document">{inline_toc_html}{body_html}{footer_html}</main>\n'
        f"  {toc_html}\n"
        "</div>\n"
        f'<script src="{html.escape(prefix, quote=True)}assets/search-index.js"></script>\n'
        f'<script src="{html.escape(prefix, quote=True)}assets/docs-site.js"></script>\n'
        f'<script src="{html.escape(prefix, quote=True)}assets/mk-media-viewer.js"></script>\n'
        f"{katex_scripts}"
        "</body>\n"
        "</html>\n"
    )


SITE_JS = r"""(function () {
  var root = document.documentElement;
  var prefix = document.body.getAttribute("data-root-prefix") || "";

  function syncControlButtons() {
    var theme = root.getAttribute("data-theme") || "amber";
    document.querySelectorAll("[data-set-theme]").forEach(function (btn) {
      btn.setAttribute("data-active", btn.getAttribute("data-set-theme") === theme ? "true" : "false");
    });
    var font = root.getAttribute("data-font") || "stroke";
    document.querySelectorAll("[data-set-font]").forEach(function (btn) {
      btn.setAttribute("data-active", btn.getAttribute("data-set-font") === font ? "true" : "false");
    });
  }

  function applySvgFrameMode(frame, mode) {
    frame.setAttribute("data-canvas", mode);
    frame.querySelectorAll("[data-svg-canvas]").forEach(function (btn) {
      btn.setAttribute("data-active", btn.getAttribute("data-svg-canvas") === mode ? "true" : "false");
    });
    var nextSrc = frame.getAttribute(mode === "dark" ? "data-dark-src" : "data-paper-src");
    var nextName = frame.getAttribute(mode === "dark" ? "data-dark-name" : "data-paper-name");
    if (nextSrc) {
      var img = frame.querySelector(".mk-svg-canvas img");
      if (img) {
        img.setAttribute("src", nextSrc);
        if (nextName && !img.getAttribute("alt")) img.setAttribute("alt", nextName);
      }
      var openLink = frame.querySelector(".mk-svg-bar a");
      if (openLink) openLink.setAttribute("href", nextSrc);
      var label = frame.querySelector(".mk-svg-bar > span");
      if (label && nextName) label.textContent = nextName;
    }
  }

  function syncPairedSvgFrames() {
    var theme = root.getAttribute("data-theme") || "amber";
    var mode = theme === "light" ? "paper" : "dark";
    document.querySelectorAll(".mk-svg-frame[data-paper-src][data-dark-src]").forEach(function (frame) {
      if (!frame.hasAttribute("data-canvas-pinned")) {
        applySvgFrameMode(frame, mode);
      }
    });
  }

  document.querySelectorAll("[data-set-theme]").forEach(function (btn) {
    btn.addEventListener("click", function () {
      var val = btn.getAttribute("data-set-theme");
      root.setAttribute("data-theme", val);
      try { localStorage.setItem("am-docs-theme", val); } catch (e) {}
      syncControlButtons();
      syncPairedSvgFrames();
    });
  });

  document.querySelectorAll("[data-set-font]").forEach(function (btn) {
    btn.addEventListener("click", function () {
      var val = btn.getAttribute("data-set-font");
      root.setAttribute("data-font", val);
      try { localStorage.setItem("am-docs-font", val); } catch (e) {}
      syncControlButtons();
    });
  });
  syncControlButtons();

  var navToggle = document.getElementById("mk-sidebar-toggle");
  var drawerClose = document.getElementById("mk-drawer-close");
  var backdrop = document.getElementById("mk-backdrop");
  var sidebarEl = document.getElementById("mk-sidebar");
  var drawerMq = window.matchMedia("(max-width: 1024px)");

  function syncNavState() {
    if (!navToggle) return;
    if (drawerMq.matches) {
      var open = root.getAttribute("data-drawer-open") === "true";
      navToggle.setAttribute("aria-expanded", open ? "true" : "false");
      navToggle.setAttribute("data-active", open ? "true" : "false");
      if (backdrop) backdrop.hidden = !open;
    } else {
      root.removeAttribute("data-drawer-open");
      if (backdrop) backdrop.hidden = true;
      var collapsed = root.getAttribute("data-sidebar-collapsed") === "true";
      navToggle.setAttribute("aria-expanded", collapsed ? "false" : "true");
      navToggle.setAttribute("data-active", collapsed ? "false" : "true");
    }
  }

  function closeDrawer() {
    if (root.getAttribute("data-drawer-open") === "true") {
      root.removeAttribute("data-drawer-open");
      syncNavState();
    }
  }

  if (navToggle) {
    navToggle.addEventListener("click", function () {
      if (drawerMq.matches) {
        if (root.getAttribute("data-drawer-open") === "true") {
          root.removeAttribute("data-drawer-open");
        } else {
          root.setAttribute("data-drawer-open", "true");
        }
      } else {
        if (root.getAttribute("data-sidebar-collapsed") === "true") {
          root.removeAttribute("data-sidebar-collapsed");
          try { localStorage.setItem("am-docs-sidebar", "open"); } catch (e) {}
        } else {
          root.setAttribute("data-sidebar-collapsed", "true");
          try { localStorage.setItem("am-docs-sidebar", "collapsed"); } catch (e) {}
        }
      }
      syncNavState();
    });
  }
  if (drawerClose) drawerClose.addEventListener("click", closeDrawer);
  if (backdrop) backdrop.addEventListener("click", closeDrawer);
  if (sidebarEl) {
    sidebarEl.addEventListener("click", function (ev) {
      if (drawerMq.matches && ev.target && ev.target.closest("a")) {
        closeDrawer();
      }
    });
  }
  document.addEventListener("keydown", function (ev) {
    if (ev.key === "Escape") closeDrawer();
  });
  if (drawerMq.addEventListener) {
    drawerMq.addEventListener("change", syncNavState);
  }
  syncNavState();

  document.querySelectorAll(".mk-inline-toc a").forEach(function (link) {
    link.addEventListener("click", function () {
      var details = link.closest("details");
      if (details) details.open = false;
    });
  });

  document.querySelectorAll(".mk-copy-btn").forEach(function (btn) {
    btn.addEventListener("click", function () {
      var block = btn.closest(".mk-code-block");
      var code = block ? block.querySelector("code") : null;
      if (!code || !navigator.clipboard) return;
      navigator.clipboard.writeText(code.textContent || "").then(function () {
        var old = btn.textContent;
        btn.textContent = "Copied";
        setTimeout(function () { btn.textContent = old; }, 1200);
      });
    });
  });

  document.querySelectorAll("[data-svg-canvas]").forEach(function (btn) {
    btn.addEventListener("click", function () {
      var frame = btn.closest(".mk-svg-frame");
      if (!frame) return;
      var mode = btn.getAttribute("data-svg-canvas");
      frame.setAttribute("data-canvas-pinned", "true");
      applySvgFrameMode(frame, mode);
    });
  });
  syncPairedSvgFrames();

  var searchInput = document.getElementById("mk-global-search");
  var searchBox = document.getElementById("mk-search-results");
  if (searchInput && searchBox && Array.isArray(window.AM_SEARCH_INDEX)) {
    searchInput.addEventListener("input", function () {
      var q = searchInput.value.trim().toLowerCase();
      if (!q) {
        searchBox.innerHTML = "";
        searchBox.setAttribute("data-open", "false");
        return;
      }
      var terms = q.split(/\s+/);
      var matches = window.AM_SEARCH_INDEX.filter(function (item) {
        var hay = (item.title + " " + item.section + " " + item.keywords).toLowerCase();
        return terms.every(function (t) { return hay.indexOf(t) !== -1; });
      }).slice(0, 14);
      if (!matches.length) {
        searchBox.innerHTML = '<div class="muted" style="padding:0.35rem 0.5rem;">No matches</div>';
      } else {
        searchBox.innerHTML = matches.map(function (m) {
          return '<a href="' + prefix + m.href + '"><strong>' + m.title + '</strong> <span class="muted">(' + m.section + ')</span></a>';
        }).join("");
      }
      searchBox.setAttribute("data-open", "true");
    });
  }

  function wireFilter(scope) {
    if (scope === "aod") {
      var qEl = document.getElementById("aod-search");
      var kEl = document.getElementById("aod-kind");
      var oEl = document.getElementById("aod-output");
      var sEl = document.getElementById("aod-section");
      var cEl = document.getElementById("aod-count");
      var cards = Array.prototype.slice.call(document.querySelectorAll(".mk-aod-card"));
      var sections = Array.prototype.slice.call(document.querySelectorAll(".mk-aod-section"));
      function applyAod() {
        var q = (qEl && qEl.value || "").trim().toLowerCase();
        var k = kEl ? kEl.value : "";
        var o = oEl ? oEl.value : "";
        var s = sEl ? sEl.value : "";
        var shown = 0;
        cards.forEach(function (card) {
          var ok = (!q || (card.getAttribute("data-search") || "").indexOf(q) !== -1)
            && (!k || card.getAttribute("data-kind") === k)
            && (!o || (card.getAttribute("data-outputs") || "").indexOf(o) !== -1)
            && (!s || card.getAttribute("data-section") === s);
          card.style.display = ok ? "" : "none";
          if (ok) shown += 1;
        });
        sections.forEach(function (sec) {
          var anyVisible = sec.querySelector('.mk-aod-card:not([style*="display: none"])');
          sec.style.display = anyVisible ? "" : "none";
        });
        if (cEl) cEl.textContent = shown + " / " + cards.length + " shown";
      }
      [qEl, kEl, oEl, sEl].forEach(function (el) {
        if (el) el.addEventListener("input", applyAod);
        if (el) el.addEventListener("change", applyAod);
      });
    } else if (scope === "examples") {
      var eq = document.getElementById("ex-search");
      var ea = document.getElementById("ex-area");
      var ep = document.getElementById("ex-preview-only");
      var ec = document.getElementById("ex-count");
      var exCards = Array.prototype.slice.call(document.querySelectorAll(".mk-example-card"));
      function applyEx() {
        var q = (eq && eq.value || "").trim().toLowerCase();
        var a = ea ? ea.value : "";
        var p = ep ? ep.checked : false;
        var shown = 0;
        exCards.forEach(function (card) {
          var areas = (card.getAttribute("data-areas") || "").split(",");
          var ok = (!q || (card.getAttribute("data-search") || "").indexOf(q) !== -1)
            && (!a || areas.indexOf(a) !== -1)
            && (!p || card.getAttribute("data-has-preview") === "true");
          card.style.display = ok ? "" : "none";
          if (ok) shown += 1;
        });
        if (ec) ec.textContent = shown + " / " + exCards.length + " shown";
      }
      [eq, ea, ep].forEach(function (el) {
        if (el) el.addEventListener("input", applyEx);
        if (el) el.addEventListener("change", applyEx);
      });
    } else if (scope === "api") {
      var aq = document.getElementById("api-search");
      var ak = document.getElementById("api-kind");
      var ac = document.getElementById("api-count");
      var apiCards = Array.prototype.slice.call(document.querySelectorAll(".mk-api-card"));
      function applyApi() {
        var q = (aq && aq.value || "").trim().toLowerCase();
        var k = ak ? ak.value : "";
        var shown = 0;
        apiCards.forEach(function (card) {
          var ok = (!q || (card.getAttribute("data-search") || "").indexOf(q) !== -1)
            && (!k || card.getAttribute("data-kind") === k);
          card.style.display = ok ? "" : "none";
          if (ok) shown += 1;
        });
        if (ac) ac.textContent = shown + " / " + apiCards.length + " shown";
      }
      [aq, ak].forEach(function (el) {
        if (el) el.addEventListener("input", applyApi);
        if (el) el.addEventListener("change", applyApi);
      });
    }
  }

  document.querySelectorAll("[data-filter-scope]").forEach(function (el) {
    wireFilter(el.getAttribute("data-filter-scope"));
  });
})();
"""
