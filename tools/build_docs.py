"""Build the Monkey-themed static HTML documentation site for altium-monkey.

Run from the repository root:

    uv run python tools/build_docs.py
    uv run python tools/build_docs.py --serve
    uv run python tools/build_docs.py --check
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
import tomllib
import zipfile
from dataclasses import dataclass
from pathlib import Path

from _docs_site._aod import AodDocument, parse_aod_register, render_aod_page
from _docs_site._api_ref import ApiGroup, collect_api_groups, render_api_group_page
from _docs_site._markdown import (
    CodeLinkResolver,
    TocEntry,
    render_inline,
    render_markdown,
)
from _docs_site._syntax import render_code_block
from _docs_site._templates import (
    HERO_MONKEY_SVG,
    MONKEY_ASCII_ART,
    SITE_JS,
    NavGroup,
    NavLink,
    NavSection,
    render_page,
)
from generate_docs import ReleaseNoteEntry, load_release_notes


REPO_ROOT = Path(__file__).resolve().parents[1]
DOCS_ROOT = REPO_ROOT / "docs"
ASSETS_ROOT = REPO_ROOT / "assets"
EXAMPLES_ROOT = REPO_ROOT / "examples"
RELEASE_CODENAME = "santy-claws"
RELEASE_CHANNEL = "stable"
VALID_RELEASE_CHANNELS = ("prerelease", "stable")
VALID_CLI_CHANNELS = ("auto", "prerelease", "stable")

_VERSION_RE = re.compile(r'^__version__\s*=\s*"([^"]+)"', re.MULTILINE)
_HREF_RE = re.compile(r'href="([^"]+)"')
_ASSET_SRC_RE = re.compile(r'(?:src|data-paper-src|data-dark-src)="([^"]+)"')
_STANDALONE_SVG_IMG_RE = re.compile(r'<p><img src="([^"]+\.svg)" alt="([^"]*)"></p>')
_SVG_PAINT_RE = re.compile(r'(?:fill|stroke)="([^"]+)"')
_DARK_INK_TOKENS = frozenset({"#000", "#000000", "#111", "#111111", "black"})
_MONO_SAFE_TOKENS = frozenset(
    {
        "#000",
        "#000000",
        "#111",
        "#111111",
        "black",
        "#fff",
        "#ffffff",
        "white",
        "#b8b8b8",
        "#d00000",
        "#00aeef",
        "#00a651",
    }
)


def _svg_ink_mode(svg_path: Path) -> str:
    """Classify monochrome/black-ink SVGs so dark canvas inverts black strokes."""
    try:
        text = svg_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return "color"
    paints = {
        token.strip().lower()
        for token in _SVG_PAINT_RE.findall(text)
        if token.strip().lower() not in ("", "none", "transparent")
    }
    if not paints or not (paints & _DARK_INK_TOKENS):
        return "color"
    if paints <= _MONO_SAFE_TOKENS:
        return "mono"
    return "color"


_CODE_CALL_RE = re.compile(
    r"^([A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)?)\([^()]*\)$"
)
_FEATURED_EXAMPLES = (
    "pcbdoc_xsignals_zstack_timing",
    "fab_release_package",
    "fab_virtual_layers_to_mechanical",
    "sch_paint_ir_views_and_png",
    "compiled_design_c0_and_paint_bindings",
    "pcbdoc_barcodes_1d_and_2d",
    "pcbdoc_embedded_board_panel",
    "pcbdoc_vgroove_panel",
    "multiboard_system_netlist_and_c0",
    "pcbdoc_svg",
    "schdoc_svg",
)


@dataclass(frozen=True)
class ExampleRecord:
    example_id: str
    title: str
    summary: str
    areas: tuple[str, ...]
    tags: tuple[str, ...]
    entrypoint: str
    doc: str
    requires_extra: tuple[str, ...]
    preview_svgs: tuple[Path, ...]


@dataclass(frozen=True)
class SearchRecord:
    title: str
    section: str
    href: str
    keywords: str


def _read_version(repo_root: Path) -> str:
    candidates = [
        repo_root / "src" / "py" / "altium_monkey" / "_version.py",
        repo_root.parent / "src" / "py" / "altium_monkey" / "_version.py",
    ]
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
    releases: list[ReleaseNoteEntry],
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
    known_versions = {entry.version for entry in releases}
    if version not in known_versions:
        return "prerelease"
    return "stable"


def _str_tuple(value: object) -> tuple[str, ...]:
    if not isinstance(value, list):
        return ()
    return tuple(str(item) for item in value if isinstance(item, str))


def _collect_example_preview_svgs(
    repo_root: Path, ex_id: str, declared_outputs: tuple[str, ...]
) -> tuple[Path, ...]:
    """Collect preview SVGs from committed assets/images/examples/<id>/ first,
    falling back to examples/<id>/output/ for legacy or freshly run outputs."""
    svgs: list[Path] = []
    seen_names: set[str] = set()
    img_dir = repo_root / "assets" / "images" / "examples" / ex_id
    out_dir = repo_root / "examples" / ex_id / "output"

    for raw_out in declared_outputs:
        if not raw_out.lower().endswith(".svg"):
            continue
        svg_name = Path(raw_out).name
        if svg_name in seen_names:
            continue
        for cand in (img_dir / svg_name, (repo_root / "examples" / raw_out).resolve()):
            if cand.is_file():
                seen_names.add(svg_name)
                svgs.append(cand.resolve())
                break

    for search_dir in (img_dir, out_dir):
        if not search_dir.is_dir():
            continue
        for cand in sorted(search_dir.rglob("*.svg")):
            if cand.name not in seen_names:
                seen_names.add(cand.name)
                svgs.append(cand.resolve())

    by_name = {p.name: p for p in svgs}
    paired_dark = {
        p.name
        for p in svgs
        if p.stem.endswith("_dark") and f"{p.stem[:-5]}.svg" in by_name
    }
    capped: list[Path] = []
    base_count = 0
    for svg in svgs:
        if svg.name in paired_dark:
            continue
        if base_count >= 10:
            break
        capped.append(svg)
        base_count += 1
        dark = by_name.get(f"{svg.stem}_dark.svg")
        if dark is not None:
            capped.append(dark)
    return tuple(capped)


def _record_from_entry(
    repo_root: Path, entry: dict[str, object]
) -> ExampleRecord | None:
    ex_id = str(entry.get("id", "")).strip()
    if not ex_id:
        return None
    svgs = _collect_example_preview_svgs(
        repo_root, ex_id, _str_tuple(entry.get("outputs"))
    )
    return ExampleRecord(
        example_id=ex_id,
        title=str(entry.get("title", ex_id)).strip(),
        summary=str(entry.get("summary", "")).strip(),
        areas=_str_tuple(entry.get("areas")),
        tags=_str_tuple(entry.get("tags")),
        entrypoint=str(entry.get("entrypoint", "")).strip(),
        doc=str(entry.get("doc", "")).strip(),
        requires_extra=_str_tuple(entry.get("requires_extra")),
        preview_svgs=svgs,
    )


def _load_examples(repo_root: Path) -> list[ExampleRecord]:
    manifest_path = repo_root / "examples" / "manifest.toml"
    if not manifest_path.is_file():
        return []
    raw = tomllib.loads(manifest_path.read_text(encoding="utf-8"))
    records: list[ExampleRecord] = []
    for entry in raw.get("examples", []):
        if isinstance(entry, dict):
            rec = _record_from_entry(repo_root, entry)
            if rec is not None:
                records.append(rec)
    return records


def _build_route_map(repo_root: Path, examples: list[ExampleRecord]) -> dict[str, str]:
    routes: dict[str, str] = {
        "README.md": "index.html",
        "RELEASE_NOTES.md": "releases/index.html",
        "CONTRIBUTING.md": "guides/contributing.html",
        "apps/altium_cruncher/README.md": "cli/index.html",
        "docs/index.md": "guides/index.html",
        "docs/install.md": "guides/install.html",
        "docs/altium_output_differences.md": "aod.html",
        "docs/examples/index.md": "examples/index.html",
        "docs/releases/index.md": "releases/index.html",
        "docs/format_contracts/index.md": "contracts/index.html",
        "docs/schemas/index.md": "schemas/index.html",
        "docs/schemas/altium_monkey/SPEC.md": "schemas/index.html",
        "docs/schemas/altium_monkey/typespec/README.md": "schemas/typespec.html",
        "assets/fonts/demo.html": "assets/fonts/demo.html",
    }
    docs_dir = repo_root / "docs"
    for path in sorted(docs_dir.glob("*.md")):
        rel = f"docs/{path.name}"
        if rel not in routes:
            routes[rel] = f"guides/{path.stem}.html"
    cli_dir = docs_dir / "cli"
    if cli_dir.is_dir():
        for path in sorted(cli_dir.glob("*.md")):
            rel = f"docs/cli/{path.name}"
            routes[rel] = f"cli/{path.stem}.html"
        cli_cmds_dir = cli_dir / "commands"
        if cli_cmds_dir.is_dir():
            for path in sorted(cli_cmds_dir.glob("*.md")):
                rel = f"docs/cli/commands/{path.name}"
                routes[rel] = f"cli/commands/{path.stem}.html"
    for path in sorted((docs_dir / "api_patterns").glob("*.md")):
        rel = f"docs/api_patterns/{path.name}"
        routes[rel] = f"guides/patterns-{path.stem}.html"
    for path in sorted((docs_dir / "format_contracts").glob("*.md")):
        rel = f"docs/format_contracts/{path.name}"
        if rel not in routes:
            routes[rel] = f"contracts/{path.stem}.html"
    for path in sorted((docs_dir / "releases").glob("*.md")):
        rel = f"docs/releases/{path.name}"
        if rel not in routes:
            routes[rel] = f"releases/{path.stem}.html"
    for ex in examples:
        if ex.doc:
            routes[f"examples/{ex.doc}"] = f"examples/{ex.example_id}.html"
    return routes


def _make_link_rewriter(
    source_rel: str,
    dest_rel: str,
    routes: dict[str, str],
) -> object:
    source_dir = posixpath.dirname(source_rel)
    dest_dir = posixpath.dirname(dest_rel)

    def _rewrite(href: str) -> str:
        if not href or href.startswith(("http://", "https://", "mailto:", "#")):
            return href
        target_part, _, frag = href.partition("#")
        joined = posixpath.normpath(posixpath.join(source_dir, target_part))
        mapped = routes.get(joined)
        if mapped is None and joined.startswith("assets/"):
            mapped = joined
        elif mapped is None and joined.startswith("docs/schemas/altium_monkey/"):
            mapped = "schemas/files/" + joined.removeprefix(
                "docs/schemas/altium_monkey/"
            )
        elif mapped is None and joined.startswith("docs/schemas/altium_cruncher/"):
            mapped = "schemas/files/altium_cruncher/" + joined.removeprefix(
                "docs/schemas/altium_cruncher/"
            )
        elif mapped is None and joined == "examples":
            mapped = "examples/index.html"
        elif mapped is None and joined == "LICENSE":
            mapped = "guides/license.html"
        if mapped is None:
            if target_part.lower().endswith(".md"):
                return ""
            return href
        rel_href = posixpath.relpath(mapped, dest_dir or ".")
        return f"{rel_href}#{frag}" if frag else rel_href

    return _rewrite


def _build_symbol_targets(
    repo_root: Path,
    api_groups: tuple[ApiGroup, ...],
    aod_doc: AodDocument | None,
) -> dict[str, str]:
    targets: dict[str, str] = {}
    for group in api_groups:
        for sym in group.symbols:
            dest = f"api/{group.slug}.html#sym-{sym.name.lower()}"
            targets[sym.name] = dest
            for member in sym.members:
                targets[f"{sym.name}.{member.name}"] = dest
    if aod_doc is not None:
        for entry in aod_doc.entries:
            targets[entry.aod_id] = f"aod.html#{entry.anchor}"
    for sub, url_prefix in (
        ("altium_monkey", "schemas/files"),
        ("altium_cruncher", "schemas/files/altium_cruncher"),
    ):
        schemas_dir = repo_root / "docs" / "schemas" / sub
        if not schemas_dir.is_dir():
            continue
        for schema_path in sorted(schemas_dir.rglob("*.schema.json")):
            rel = schema_path.relative_to(schemas_dir).as_posix()
            dest = f"{url_prefix}/{rel}"
            targets.setdefault(schema_path.name, dest)
            try:
                payload = json.loads(schema_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if not isinstance(payload, dict):
                continue
            props = payload.get("properties")
            schema_prop = props.get("schema") if isinstance(props, dict) else None
            schema_id = (
                schema_prop.get("const") if isinstance(schema_prop, dict) else None
            )
            if not (isinstance(schema_id, str) and schema_id):
                raw_id = payload.get("$id")
                if isinstance(raw_id, str) and raw_id:
                    schema_id = raw_id
            if isinstance(schema_id, str) and schema_id:
                targets[schema_id] = dest
    return targets


def _make_code_link_resolver(
    dest_rel: str,
    symbol_targets: dict[str, str],
) -> CodeLinkResolver:
    dest_dir = posixpath.dirname(dest_rel)

    def _resolve(raw_code: str) -> str | None:
        token = raw_code.strip()
        target = symbol_targets.get(token)
        if target is None:
            call_match = _CODE_CALL_RE.match(token)
            if call_match is not None:
                target = symbol_targets.get(call_match.group(1))
        if target is None:
            return None
        target_page, _, frag = target.partition("#")
        if target_page == dest_rel:
            return f"#{frag}" if frag else None
        rel_href = posixpath.relpath(target_page, dest_dir or ".")
        return f"{rel_href}#{frag}" if frag else rel_href

    return _resolve


def _build_sidebar(
    repo_root: Path,
    api_groups: tuple[ApiGroup, ...],
    releases: list[ReleaseNoteEntry],
) -> tuple[NavSection, ...]:
    docs_dir = repo_root / "docs"

    getting_started = [
        NavLink("Overview", "guides/index.html"),
    ]
    if (docs_dir / "install.md").is_file():
        getting_started.append(NavLink("Installation", "guides/install.html"))
    if (docs_dir / "api_patterns" / "index.md").is_file():
        getting_started.append(
            NavLink("Core API Patterns", "guides/patterns-index.html")
        )
    if (docs_dir / "api_patterns" / "assets.md").is_file():
        getting_started.append(
            NavLink("Asset & Library Extraction", "guides/patterns-assets.html")
        )
    if (docs_dir / "fonts.md").is_file():
        getting_started.append(NavLink("Text & Font Rendering", "guides/fonts.html"))
    if (docs_dir / "known_limitations.md").is_file():
        getting_started.append(
            NavLink("Known Limitations", "guides/known_limitations.html")
        )

    pcb_links = [
        NavLink("PcbDoc", "guides/pcbdoc.html"),
        NavLink("PCB Layers & Stackups", "guides/pcb_layer_stacks.html"),
        NavLink("PcbLib", "guides/pcblib.html"),
        NavLink("Fab & FabView", "guides/fab.html"),
        NavLink("DRC & Polygon Repour (Experimental)", "guides/drc_and_pour.html"),
        NavLink("Impedance Field Solver Deep Dive", "guides/impedance_solver.html"),
        NavLink("3D Z-Stack Timing Deep Dive", "guides/zstack_timing.html"),
        NavLink("Gerber & NC Drill", "guides/gerber.html"),
        NavLink("IPC-2581B", "guides/ipc2581.html"),
        NavLink("ODB++", "guides/odbpp.html"),
        NavLink("Virtual Fab Layers", "guides/virtual_layers.html"),
    ]
    sch_links = [
        NavLink("SchDoc", "guides/schdoc.html"),
        NavLink("SchLib", "guides/schlib.html"),
        NavLink("Schematic Rendering & Paint IR", "guides/sch_paint_ir.html"),
    ]
    design_links = [
        NavLink("PrjPcb", "guides/prjpcb.html"),
        NavLink("AltiumDesign & Compiled Design", "guides/altium_design.html"),
        NavLink("Multi-Board Systems", "guides/multiboard.html"),
        NavLink("IntLib", "guides/intlib.html"),
    ]
    desktop_links = [
        NavLink("Draftsman", "guides/draftsman.html"),
        NavLink("Launcher & OutJobs", "guides/launcher_outjob.html"),
    ]

    domain_groups = (
        NavGroup("PCB Domain", tuple(pcb_links)),
        NavGroup("Schematic Domain", tuple(sch_links)),
        NavGroup("Projects, Design & Multi-Board", tuple(design_links)),
        NavGroup("Draftsman & Desktop", tuple(desktop_links)),
    )

    cli_links: list[NavLink] = []
    if (docs_dir / "cli" / "index.md").is_file():
        cli_links.append(NavLink("CLI Quick Start & Config", "cli/index.html"))
    if (docs_dir / "cli" / "fab.md").is_file():
        cli_links.append(NavLink("Fabrication & Outputs", "cli/fab.html"))
    if (docs_dir / "cli" / "rendering.md").is_file():
        cli_links.append(NavLink("Rendering & Design Review", "cli/rendering.html"))
    if (docs_dir / "cli" / "mco.md").is_file():
        cli_links.append(NavLink("Monkey Change Orders (MCO)", "cli/mco.html"))
    if (docs_dir / "cli" / "commands.md").is_file():
        cli_links.append(NavLink("Full Command Reference", "cli/commands.html"))

    cli_cmd_links: list[NavLink] = []
    cli_cmds_dir = docs_dir / "cli" / "commands"
    if cli_cmds_dir.is_dir():
        for path in sorted(cli_cmds_dir.glob("*.md")):
            lines = path.read_text(encoding="utf-8").splitlines()
            first_line = lines[0].strip() if lines else ""
            if first_line.startswith("# "):
                label = first_line[2:].strip().strip("`")
            else:
                label = f"acr {path.stem}"
            cli_cmd_links.append(NavLink(label, f"cli/commands/{path.stem}.html"))
    cli_groups: tuple[NavGroup, ...] = (
        (
            NavGroup(
                "All Commands",
                tuple(cli_cmd_links),
                default_open=False,
            ),
        )
        if cli_cmd_links
        else ()
    )

    api_links = [NavLink("All API Groups", "api/index.html")]
    api_links.extend(NavLink(g.title, f"api/{g.slug}.html") for g in api_groups)

    contracts_dir = docs_dir / "format_contracts"
    contract_links = [
        NavLink("Contracts Overview", "contracts/index.html"),
        NavLink("JSON Schemas & TypeSpec", "schemas/index.html"),
    ]
    for p in sorted(contracts_dir.glob("*.md")):
        if p.name != "index.md":
            label = {
                "gerber": "Gerber Contract",
                "svg": "SVG Contract",
                "schematic_interop": "Schematic JSON Interop",
            }.get(p.stem, p.stem.replace("_", " ").title())
            contract_links.append(NavLink(label, f"contracts/{p.stem}.html"))

    release_links = [NavLink("All Releases", "releases/index.html")]
    release_links.extend(
        NavLink(entry.version, f"releases/{entry.version}.html")
        for entry in releases[:8]
    )
    if (docs_dir / "style.md").is_file():
        release_links.append(NavLink("Style & Theme", "guides/style.html"))

    sections: list[NavSection] = [
        NavSection("Getting Started", links=tuple(getting_started)),
        NavSection("Domain Guides", groups=domain_groups),
    ]
    if cli_links:
        sections.append(
            NavSection(
                "CLI (altium-cruncher)",
                links=tuple(cli_links),
                groups=cli_groups,
            )
        )
    sections.extend(
        [
            NavSection(
                "Examples Showcase",
                links=(
                    NavLink("Interactive Gallery", "examples/index.html"),
                    NavLink("Stroke Fonts & Downloads", "fonts/index.html"),
                ),
            ),
            NavSection("Python API Reference", links=tuple(api_links)),
            NavSection("Output & Wire Contracts", links=tuple(contract_links)),
            NavSection(
                "Altium Output Differences",
                links=(NavLink("AOD Register", "aod.html"),),
            ),
            NavSection("Releases", links=tuple(release_links)),
        ]
    )
    return tuple(sections)


def _write_html(out_dir: Path, rel_path: str, content: str) -> None:
    target = out_dir / rel_path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8", newline="\n")


def _render_home_body(
    version: str,
    examples: list[ExampleRecord],
    api_groups: tuple[ApiGroup, ...],
    releases: list[ReleaseNoteEntry],
    aod_count: int,
    *,
    rust_url: str | None = None,
    agent_monkey_url: str | None = None,
) -> str:
    _ = (examples, api_groups, aod_count)
    latest_ver = releases[0].version if releases else version
    hero = (
        '<header class="monkey-mark">'
        f'<pre class="monkey-art" role="img" aria-label="altium monkey logo">{html.escape(MONKEY_ASCII_ART)}</pre>'
        f"{HERO_MONKEY_SVG}"
        '<div class="monkey-caption">'
        '<h1 class="monkey-title">altium monkey</h1>'
        '<p class="monkey-tagline">Python toolkit for reading, writing, compiling, and rendering Altium Designer files</p>'
        "</div>"
        "</header>"
    )

    quick_install = render_code_block(
        "# Python library (core API)\n"
        "pip install altium-monkey\n"
        "uv add altium-monkey\n\n"
        "# Companion CLI (acr / altium-cruncher / ad)\n"
        "uv tool install altium-cruncher",
        "powershell",
        label="Install (Python 3.12 - 3.14)",
    )
    quick_py = render_code_block(
        "from altium_monkey import AltiumDesign, AltiumPcbDoc, AltiumSchDoc, SchPaintSvgOptions\n\n"
        'design = AltiumDesign.from_prjpcb("example.PrjPcb")\n'
        'schdoc = AltiumSchDoc("sheet.SchDoc")\n'
        "svg = schdoc.to_svg(options=SchPaintSvgOptions())\n\n"
        'board = AltiumPcbDoc.from_file("board.PcbDoc")\n'
        "fab = board.fab()\n"
        'fab.to_gerbers().write("out/gerber")\n'
        'fab.to_odbpp().write("out/odbpp")\n',
        "python",
        label="Python Quick Start",
    )

    rust_card = ""
    if rust_url and rust_url.strip():
        rust_card = (
            f'<a class="mk-card" data-external-portal="true" href="{html.escape(rust_url.strip(), quote=True)}">'
            "<h3>Rust Crates &amp; API Docs &#8599;</h3>"
            "<p>Separate native Rust workspace guide, crate cookbook, and <code>rustdoc</code> API reference.</p>"
            "</a>"
        )

    agent_monkey_card = ""
    if agent_monkey_url and agent_monkey_url.strip():
        agent_monkey_card = (
            f'<a class="mk-card" data-external-portal="true" href="{html.escape(agent_monkey_url.strip(), quote=True)}">'
            "<h3>Agent Monkey (Altium Extension &amp; x3) &#8599;</h3>"
            "<p>Live Altium Designer (<code>24.10.1+</code>) MCP extension with an embedded Agent Terminal, interactive WebView reports, and the bundled standalone <code>x3.exe</code> + <code>geometer.exe</code> CLI.</p>"
            "</a>"
        )

    pillars = (
        "<h2>Documentation</h2>"
        '<div class="mk-card-grid">'
        '<a class="mk-card" href="guides/index.html">'
        "<h3>Domain Guides &amp; Patterns</h3>"
        "<p>Guides for PCB, Schematic, and Project/Multi-Board workflows plus low-level vs. high-level API patterns.</p>"
        "</a>"
        '<a class="mk-card" href="cli/index.html">'
        "<h3>Altium Cruncher CLI</h3>"
        "<p>Ready-to-run command-line workflows (<code>acr drc</code>, <code>fab</code>, <code>gerbz</code>, <code>ipc2581</code>, <code>odbpp</code>, <code>pcb-svg</code>, <code>bom</code>, <code>pnp</code>, and more).</p>"
        "</a>"
        '<a class="mk-card" href="examples/index.html">'
        "<h3>Examples Showcase</h3>"
        "<p>Filterable gallery of runnable Python recipes with syntax-highlighted source and SVG previews.</p>"
        "</a>"
        '<a class="mk-card" href="api/index.html">'
        "<h3>Python API Reference</h3>"
        "<p>Auto-generated signatures, docstrings, enums, and class members straight from the Python package.</p>"
        "</a>"
        f"{agent_monkey_card}"
        f"{rust_card}"
        '<a class="mk-card" href="contracts/index.html">'
        "<h3>Output &amp; Wire Contracts</h3>"
        "<p>Unified JSON Schemas &amp; TypeSpec guide alongside Gerber, SVG, and Schematic JSON interoperability specs.</p>"
        "</a>"
        '<a class="mk-card" href="aod.html">'
        "<h3>AOD Register</h3>"
        "<p>Standalone interactive register of Altium output differences for Gerber, NC drill, IPC-2581, ODB++, SVG, and PnP/BOM.</p>"
        "</a>"
        "</div>"
    )

    subsystems = (
        "<h2>Domains</h2>"
        '<div class="mk-card-grid">'
        '<a class="mk-card" href="guides/pcbdoc.html"><h3>PCB Domain</h3><p>PcbDoc, PCB Layers &amp; Stackups, PcbLib, unified FabView (Gerber, NC drill, IPC-2581B, ODB++, SVG, PnP/BOM), experimental DRC &amp; semantic polygon repour, and Virtual Fab Layers.</p></a>'
        '<a class="mk-card" href="guides/schdoc.html"><h3>Schematic Domain</h3><p>SchDoc ObjectCollection authoring, SchLib symbol workflows, and Schematic Paint IR A0 SVG/PNG rendering.</p></a>'
        '<a class="mk-card" href="guides/altium_design.html"><h3>Projects, Design &amp; Multi-Board</h3><p>PrjPcb, compiled Design b0 &amp; C0 graphs, Multi-Board Systems (.PrjMbd/.MbsDoc/.MbaDoc), and IntLib extraction.</p></a>'
        '<a class="mk-card" href="guides/fab.html"><h3>Fabrication &amp; FabView</h3><p>One normalized board view for Gerber X2/X1, NC drill, IPC-2581B, ODB++, PCB SVG, PnP, BOM, and opt-in experimental semantic polygon repour.</p></a>'
        '<a class="mk-card" href="cli/index.html"><h3>CLI (altium-cruncher)</h3><p>Config-driven fabrication (fab.jsonc), PCB/schematic rendering, BOM/PnP, asset extraction, and desktop launch.</p></a>'
        '<a class="mk-card" href="guides/install.html"><h3>Installation &amp; Packages</h3><p>Install altium-monkey and altium-cruncher from PyPI across Python 3.12–3.14 with uv or pip.</p></a>'
        '<a class="mk-card" href="guides/patterns-assets.html"><h3>Asset &amp; Library Extraction</h3><p>High-level asset_inventory, single-item extraction, embedded 3D models/fonts, and library split/merge.</p></a>'
        '<a class="mk-card" href="guides/launcher_outjob.html"><h3>Draftsman &amp; Desktop</h3><p>Experimental .PCBDwf workflows plus Windows X2.EXE launcher and .OutJob automation boundaries.</p></a>'
        f'<a class="mk-card" href="releases/{html.escape(latest_ver, quote=True)}.html"><h3>Release Notes ({html.escape(latest_ver)})</h3><p>Per-version changelog archive.</p></a>'
        "</div>"
    )

    return "\n".join(
        [hero, "<h2>Quick Start</h2>", quick_install, quick_py, pillars, subsystems]
    )


def _render_examples_gallery(examples: list[ExampleRecord]) -> str:
    by_id = {ex.example_id: ex for ex in examples}
    all_areas = sorted({a for ex in examples for a in ex.areas})
    featured_cards: list[str] = []
    for ex_id in _FEATURED_EXAMPLES:
        ex = by_id.get(ex_id)
        if ex is None:
            continue
        featured_cards.append(_render_example_card(ex, featured=True))

    area_options = "".join(
        f'<option value="{html.escape(a, quote=True)}">{html.escape(a)}</option>'
        for a in all_areas
    )
    filter_bar = (
        '<div class="mk-filter-bar" data-filter-scope="examples">'
        '<input type="search" id="ex-search" placeholder="Search examples, tags, APIs..." aria-label="Search examples">'
        '<select id="ex-area" aria-label="Filter by area">'
        '<option value="">All areas</option>'
        f"{area_options}"
        "</select>"
        '<label><input type="checkbox" id="ex-preview-only"> With SVG preview</label>'
        f'<span class="mk-filter-count" id="ex-count">{len(examples)} / {len(examples)} shown</span>'
        "</div>"
    )

    all_cards = "".join(_render_example_card(ex, featured=False) for ex in examples)
    return (
        "<h1>Examples Showcase</h1>"
        "<p>Runnable Python workflows indexed from <code>examples/manifest.toml</code>.</p>"
        "<h2>Featured Showcase</h2>"
        f'<div class="mk-card-grid">{"".join(featured_cards)}</div>'
        "<h2>All Examples</h2>"
        f"{filter_bar}"
        f'<div class="mk-card-grid">{all_cards}</div>'
    )


def _render_example_card(ex: ExampleRecord, *, featured: bool) -> str:
    badges = "".join(
        f'<span class="mk-badge" data-kind="info">{html.escape(area)}</span>'
        for area in ex.areas[:3]
    )
    if ex.preview_svgs:
        badges += '<span class="mk-badge" data-kind="fixed">SVG</span>'
    cls = "mk-card" if featured else "mk-card mk-example-card"
    search_blob = f"{ex.example_id} {ex.title} {ex.summary} {' '.join(ex.areas)} {' '.join(ex.tags)}".lower()
    return (
        f'<a class="{cls}" href="{html.escape(ex.example_id, quote=True)}.html" '
        f'data-areas="{html.escape(",".join(ex.areas), quote=True)}" '
        f'data-has-preview="{"true" if ex.preview_svgs else "false"}" '
        f'data-search="{html.escape(search_blob, quote=True)}">'
        f"<h3>{html.escape(ex.title)}</h3>"
        f"<p>{html.escape(ex.summary)}</p>"
        f'<div class="mk-card-meta">{badges}</div>'
        "</a>"
    )


def _render_example_detail(
    repo_root: Path,
    out_dir: Path,
    ex: ExampleRecord,
    routes: dict[str, str],
    symbol_targets: dict[str, str],
) -> tuple[str, tuple[TocEntry, ...]]:
    parts: list[str] = [
        f'<p class="eyebrow"><a href="index.html">Examples Showcase</a> / {html.escape(ex.example_id)}</p>',
        f"<h1>{html.escape(ex.title)}</h1>",
        f"<p>{html.escape(ex.summary)}</p>",
    ]
    badges = [
        f'<span class="mk-badge" data-kind="info">{html.escape(area)}</span>'
        for area in ex.areas
    ]
    badges.extend(
        f'<span class="mk-badge" data-kind="recorded">{html.escape(tag)}</span>'
        for tag in ex.tags[:6]
    )
    parts.append(
        f'<div class="mk-card-meta" style="margin-bottom:1rem;">{"".join(badges)}</div>'
    )

    toc: list[TocEntry] = []
    if ex.preview_svgs:
        toc.append(TocEntry(2, "output-previews", "Output Previews"))
        parts.append('<h2 id="output-previews">Output Previews</h2>')
        preview_dir = out_dir / "examples" / "previews" / ex.example_id
        preview_dir.mkdir(parents=True, exist_ok=True)
        default_canvas = (
            "dark" if set(ex.areas) & {"pcbdoc", "pcblib", "fab"} else "paper"
        )
        by_name = {p.name: p for p in ex.preview_svgs}
        paired_dark_names: set[str] = set()
        for p in ex.preview_svgs:
            if p.stem.endswith("_dark") and f"{p.stem[:-5]}.svg" in by_name:
                paired_dark_names.add(p.name)

        for svg_path in ex.preview_svgs:
            if svg_path.name in paired_dark_names:
                continue
            rel_name = svg_path.name
            shutil.copy2(svg_path, preview_dir / rel_name)
            paper_url = f"previews/{ex.example_id}/{rel_name}"
            dark_name = f"{svg_path.stem}_dark.svg"
            dark_path = by_name.get(dark_name)
            if dark_path is not None:
                frame_canvas = "dark"
                shutil.copy2(dark_path, preview_dir / dark_name)
                dark_url = f"previews/{ex.example_id}/{dark_name}"
                active_url = dark_url
                active_name = dark_name
                ink_mode = _svg_ink_mode(dark_path)
                variant_attrs = (
                    f' data-paper-src="{html.escape(paper_url, quote=True)}"'
                    f' data-paper-name="{html.escape(rel_name, quote=True)}"'
                    f' data-dark-src="{html.escape(dark_url, quote=True)}"'
                    f' data-dark-name="{html.escape(dark_name, quote=True)}"'
                )
            else:
                frame_canvas = default_canvas
                active_url = paper_url
                active_name = rel_name
                ink_mode = _svg_ink_mode(svg_path)
                variant_attrs = ""
            paper_active = ' data-active="true"' if frame_canvas == "paper" else ""
            dark_active = ' data-active="true"' if frame_canvas == "dark" else ""
            parts.append(
                f'<div class="mk-svg-frame" data-canvas="{frame_canvas}" data-svg-ink="{ink_mode}"{variant_attrs}>'
                '<div class="mk-svg-bar">'
                f"<span>{html.escape(active_name)}</span>"
                "<div>"
                f'<button type="button" data-svg-canvas="paper"{paper_active}>Paper</button> '
                f'<button type="button" data-svg-canvas="dark"{dark_active}>Dark</button> '
                f'<a href="{html.escape(active_url, quote=True)}" target="_blank">Open SVG</a>'
                "</div></div>"
                f'<div class="mk-svg-canvas"><img src="{html.escape(active_url, quote=True)}" alt="{html.escape(active_name, quote=True)}"></div>'
                "</div>"
            )

    if ex.doc:
        doc_path = repo_root / "examples" / ex.doc
        if doc_path.is_file():
            rewrite = _make_link_rewriter(
                f"examples/{ex.doc}", f"examples/{ex.example_id}.html", routes
            )
            code_links = _make_code_link_resolver(
                f"examples/{ex.example_id}.html", symbol_targets
            )
            rendered = render_markdown(
                doc_path.read_text(encoding="utf-8"),
                rewrite_link=rewrite,  # type: ignore[arg-type]
                resolve_code_link=code_links,
                strip_first_h1=True,
            )
            toc.extend(rendered.toc)
            parts.append(rendered.html)

    if ex.entrypoint:
        src_path = repo_root / "examples" / ex.entrypoint
        if src_path.is_file():
            toc.append(TocEntry(2, "source-code", "Source Code"))
            parts.append('<h2 id="source-code">Source Code</h2>')
            parts.append(
                render_code_block(
                    src_path.read_text(encoding="utf-8"),
                    "python",
                    label=f"examples/{ex.entrypoint}",
                )
            )

    return "\n".join(parts), tuple(toc)


_HIGHLIGHT_BULLET_RE = re.compile(r"^- \*\*(.+?)\*\*:\s*(.*)$")


def _extract_highlight_titles(body: str, limit: int = 10) -> list[str]:
    """Extract concise highlight bullet headings from a release note's Highlights section."""
    in_highlights = False
    titles: list[str] = []
    for line in body.splitlines():
        stripped = line.strip()
        if stripped.startswith("## "):
            if in_highlights:
                break
            in_highlights = stripped.lower() == "## highlights"
            continue
        if not in_highlights:
            continue
        match = _HIGHLIGHT_BULLET_RE.match(stripped)
        if match is not None:
            titles.append(match.group(1).strip())
            if len(titles) >= limit:
                break
    return titles


def _render_releases_index_page(releases: list[ReleaseNoteEntry]) -> str:
    latest_block = ""
    if releases:
        latest = releases[0]
        highlights = _extract_highlight_titles(latest.body)
        bullet_html = ""
        if highlights:
            items = "".join(f"<li>{render_inline(item)}</li>" for item in highlights)
            bullet_html = f"<ul>{items}</ul>"
        latest_block = (
            '<section class="mk-panel">'
            f'<h2>Latest: <a href="{html.escape(latest.version, quote=True)}.html">'
            f"<code>{html.escape(latest.version)}</code></a></h2>"
            f"<p>{render_inline(latest.summary or latest.title)}</p>"
            f"{bullet_html}"
            f'<p><a href="{html.escape(latest.version, quote=True)}.html">'
            f"Read full {html.escape(latest.version)} release notes &rarr;</a></p>"
            "</section>"
        )

    rows = []
    for entry in releases:
        flag = (
            '<span class="mk-badge" data-kind="breaking">Breaking</span>'
            if entry.has_breaking
            else '<span class="mk-badge" data-kind="recorded">Release</span>'
        )
        rows.append(
            "<tr>"
            f'<td><a href="{html.escape(entry.version, quote=True)}.html"><code>{html.escape(entry.version)}</code></a></td>'
            f"<td>{flag}</td>"
            f"<td>{render_inline(entry.summary or entry.title)}</td>"
            "</tr>"
        )
    return (
        "<h1>Release Notes</h1>"
        "<p>Per-version changelog archive. "
        "Each release is authored in its own Markdown file under <code>docs/releases/</code>.</p>"
        f"{latest_block}"
        "<h2>All Releases</h2>"
        '<div class="mk-table-wrap"><table>'
        "<thead><tr><th>Version</th><th>Type</th><th>Summary</th></tr></thead>"
        f"<tbody>{''.join(rows)}</tbody>"
        "</table></div>"
    )


def _render_api_index_page(api_groups: tuple[ApiGroup, ...]) -> str:
    cards = "".join(
        f'<a class="mk-card" href="{html.escape(g.slug, quote=True)}.html">'
        f"<h3>{html.escape(g.title)}</h3>"
        f"<p>{html.escape(g.description)}</p>"
        "</a>"
        for g in api_groups
    )
    return (
        "<h1>Python API Reference</h1>"
        "<p>Auto-generated from the declared Python package surface. "
        "Use the Subsystem Guides for high-level "
        "mental models and workflows, and this reference for exact signatures and members.</p>"
        f'<div class="mk-card-grid">{cards}</div>'
    )


def _copy_static_assets(repo_root: Path, out_dir: Path) -> None:
    src_assets = repo_root / "assets"
    if src_assets.is_dir():
        examples_img_dir = (src_assets / "images" / "examples").resolve()

        def _ignore_example_previews(directory: str, names: list[str]) -> set[str]:
            # Example preview SVGs are copied per-example into site/examples/previews/<id>/
            # by _render_example_detail(); skip duplicating them under site/assets/.
            if (
                Path(directory).resolve() == examples_img_dir.parent
                and "examples" in names
            ):
                return {"examples"}
            return set()

        shutil.copytree(
            src_assets,
            out_dir / "assets",
            ignore=_ignore_example_previews,
            dirs_exist_ok=True,
        )
    schemas_src = repo_root / "docs" / "schemas" / "altium_monkey"
    if schemas_src.is_dir():
        dest_schemas = out_dir / "schemas" / "files"
        for ext in ("*.json", "*.tsp"):
            for path in schemas_src.rglob(ext):
                rel = path.relative_to(schemas_src)
                target = dest_schemas / rel
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(path, target)
    cruncher_schemas_src = repo_root / "docs" / "schemas" / "altium_cruncher"
    if cruncher_schemas_src.is_dir():
        dest_cruncher = out_dir / "schemas" / "files" / "altium_cruncher"
        for path in cruncher_schemas_src.rglob("*.json"):
            rel = path.relative_to(cruncher_schemas_src)
            target = dest_cruncher / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(path, target)


def _upgrade_paired_svg_figures(body_html: str, dest_rel: str, repo_root: Path) -> str:
    """Upgrade standalone Markdown SVG images that have a paired `*_dark.svg` sibling
    into interactive Paper/Dark `.mk-svg-frame` previews that also follow the page theme."""
    dest_dir = posixpath.dirname(dest_rel)

    def _replace(match: re.Match[str]) -> str:
        src_href = match.group(1)
        alt_text = match.group(2)
        if src_href.startswith(("http://", "https://", "data:", "//")):
            return match.group(0)
        resolved = posixpath.normpath(posixpath.join(dest_dir, src_href))
        if resolved.startswith("..") or not resolved.endswith(".svg"):
            return match.group(0)
        dark_resolved = f"{resolved[:-4]}_dark.svg"
        if not (repo_root / dark_resolved).is_file():
            return match.group(0)
        dark_href = f"{src_href[:-4]}_dark.svg"
        paper_name = posixpath.basename(src_href)
        dark_name = posixpath.basename(dark_href)
        return (
            '<div class="mk-svg-frame" data-canvas="dark" data-svg-ink="color"'
            f' data-paper-src="{src_href}" data-paper-name="{html.escape(paper_name, quote=True)}"'
            f' data-dark-src="{dark_href}" data-dark-name="{html.escape(dark_name, quote=True)}">'
            '<div class="mk-svg-bar">'
            f"<span>{html.escape(dark_name)}</span>"
            "<div>"
            '<button type="button" data-svg-canvas="paper">Paper</button> '
            '<button type="button" data-svg-canvas="dark" data-active="true">Dark</button> '
            f'<a href="{dark_href}" target="_blank">Open SVG</a>'
            "</div></div>"
            f'<div class="mk-svg-canvas"><img src="{dark_href}" alt="{alt_text}"></div>'
            "</div>"
        )

    return _STANDALONE_SVG_IMG_RE.sub(_replace, body_html)


_AUTO_SCHEMA_CATALOG_RE = re.compile(
    r"<!--\s*AUTO_SCHEMA_CATALOG:([a-z0-9_]+)\s*-->"
)


def _expand_schema_catalog_markers(body_html: str, repo_root: Path) -> str:
    """Replace <!-- AUTO_SCHEMA_CATALOG:<pkg> --> markers with an auto-generated
    table built directly from every *.schema.json file under docs/schemas/<pkg>/."""

    def _replace(match: re.Match[str]) -> str:
        pkg = match.group(1)
        schemas_dir = repo_root / "docs" / "schemas" / pkg
        if not schemas_dir.is_dir():
            return ""
        url_prefix = "files" if pkg == "altium_monkey" else f"files/{pkg}"
        rows: list[str] = []
        for schema_path in sorted(schemas_dir.rglob("*.schema.json")):
            rel = schema_path.relative_to(schemas_dir).as_posix()
            href = f"{url_prefix}/{rel}"
            schema_id = ""
            desc = ""
            try:
                payload = json.loads(schema_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                payload = {}
            if isinstance(payload, dict):
                props = payload.get("properties")
                schema_prop = props.get("schema") if isinstance(props, dict) else None
                if isinstance(schema_prop, dict) and isinstance(
                    schema_prop.get("const"), str
                ):
                    schema_id = schema_prop["const"]
                elif isinstance(payload.get("$id"), str):
                    schema_id = payload["$id"]
                if isinstance(payload.get("description"), str):
                    desc = payload["description"].strip()
            if not schema_id:
                schema_id = schema_path.name.removesuffix(".schema.json")
            rows.append(
                "<tr>"
                f"<td><code>{html.escape(schema_id)}</code></td>"
                f"<td>{html.escape(desc)}</td>"
                f'<td><a href="{html.escape(href, quote=True)}">'
                f"<code>{html.escape(rel)}</code></a></td>"
                "</tr>"
            )
        if not rows:
            return ""
        return (
            '<div class="mk-table-wrap"><table>'
            "<thead><tr><th>Schema ID</th><th>Description</th><th>JSON Schema</th></tr></thead>"
            f"<tbody>{''.join(rows)}</tbody>"
            "</table></div>"
        )

    return _AUTO_SCHEMA_CATALOG_RE.sub(_replace, body_html)


def _render_markdown_pages(
    repo_root: Path,
    out_dir: Path,
    version: str,
    codename: str,
    channel: str,
    routes: dict[str, str],
    sidebar: tuple[NavSection, ...],
    search_records: list[SearchRecord],
    symbol_targets: dict[str, str],
    *,
    rust_url: str | None = None,
    portal_links: tuple[tuple[str, str, bool], ...] = (),
) -> None:
    skip = {
        "README.md",
        "RELEASE_NOTES.md",
        "apps/altium_cruncher/README.md",
        "docs/altium_output_differences.md",
        "docs/examples/index.md",
        "docs/releases/index.md",
        "docs/schemas/altium_monkey/SPEC.md",
    }
    for src_rel, dest_rel in sorted(routes.items()):
        if src_rel in skip or src_rel.startswith(
            ("examples/", "docs/releases/", "assets/")
        ):
            continue
        src_path = repo_root / src_rel
        if not src_path.is_file():
            continue
        section_key = "guides"
        if dest_rel.startswith("cli/"):
            section_key = "cli"
        elif dest_rel.startswith(("contracts/", "schemas/")):
            section_key = "contracts"
        rewrite = _make_link_rewriter(src_rel, dest_rel, routes)
        code_links = _make_code_link_resolver(dest_rel, symbol_targets)
        rendered = render_markdown(
            src_path.read_text(encoding="utf-8"),
            rewrite_link=rewrite,  # type: ignore[arg-type]
            resolve_code_link=code_links,
        )
        body_html = _upgrade_paired_svg_figures(rendered.html, dest_rel, repo_root)
        if dest_rel == "schemas/index.html":
            body_html = _expand_schema_catalog_markers(body_html, repo_root)
        title = rendered.title or src_path.stem.replace("_", " ").title()
        page_html = render_page(
            title=title,
            version=version,
            codename=codename,
            channel=channel,
            page_rel_path=dest_rel,
            active_section=section_key,
            sidebar=sidebar,
            body_html=body_html,
            toc=rendered.toc,
            rust_url=rust_url,
            portal_links=portal_links,
        )
        _write_html(out_dir, dest_rel, page_html)
        search_section = section_key.title()
        toc_terms = " ".join(entry.title for entry in rendered.toc)
        search_keywords = f"{src_rel} {toc_terms}".strip()
        if dest_rel.startswith("cli/commands/"):
            search_section = "CLI Command"
            if title.startswith("x3 "):
                runtime_prefix = "x3"
            elif "Native (Rust)" in rendered.html:
                runtime_prefix = "acr x3"
            else:
                runtime_prefix = "acr"
            search_keywords = (
                f"{runtime_prefix} altium-cruncher {src_path.stem} {src_rel}"
            )
        search_records.append(
            SearchRecord(
                title=title,
                section=search_section,
                href=dest_rel,
                keywords=search_keywords,
            )
        )


def _render_license_page(
    repo_root: Path,
    out_dir: Path,
    version: str,
    codename: str,
    channel: str,
    sidebar: tuple[NavSection, ...],
    *,
    rust_url: str | None = None,
    portal_links: tuple[tuple[str, str, bool], ...] = (),
) -> None:
    lic = repo_root / "LICENSE"
    if not lic.is_file():
        return
    body = "<h1>License</h1>" + render_code_block(
        lic.read_text(encoding="utf-8"), "text", label="LICENSE"
    )
    _write_html(
        out_dir,
        "guides/license.html",
        render_page(
            title="License",
            version=version,
            codename=codename,
            channel=channel,
            page_rel_path="guides/license.html",
            active_section="guides",
            sidebar=sidebar,
            body_html=body,
            rust_url=rust_url,
            portal_links=portal_links,
        ),
    )


def _render_release_pages(
    out_dir: Path,
    version: str,
    codename: str,
    channel: str,
    releases: list[ReleaseNoteEntry],
    routes: dict[str, str],
    sidebar: tuple[NavSection, ...],
    search_records: list[SearchRecord],
    symbol_targets: dict[str, str],
    *,
    rust_url: str | None = None,
    portal_links: tuple[tuple[str, str, bool], ...] = (),
) -> None:
    _write_html(
        out_dir,
        "releases/index.html",
        render_page(
            title="Release Notes",
            version=version,
            codename=codename,
            channel=channel,
            page_rel_path="releases/index.html",
            active_section="releases",
            sidebar=sidebar,
            body_html=_render_releases_index_page(releases),
            rust_url=rust_url,
            portal_links=portal_links,
        ),
    )
    for idx, entry in enumerate(releases):
        dest_rel = f"releases/{entry.version}.html"
        rewrite = _make_link_rewriter(
            f"docs/releases/{entry.filename}", dest_rel, routes
        )
        code_links = _make_code_link_resolver(dest_rel, symbol_targets)
        rendered = render_markdown(
            entry.body,
            rewrite_link=rewrite,  # type: ignore[arg-type]
            resolve_code_link=code_links,
        )
        pager_parts: list[str] = []
        if idx > 0:
            newer = releases[idx - 1]
            pager_parts.append(
                f'<a href="{html.escape(newer.version, quote=True)}.html">&larr; Newer: {html.escape(newer.version)}</a>'
            )
        else:
            pager_parts.append("<span></span>")
        pager_parts.append('<a href="index.html">All Releases</a>')
        if idx + 1 < len(releases):
            older = releases[idx + 1]
            pager_parts.append(
                f'<a href="{html.escape(older.version, quote=True)}.html">Older: {html.escape(older.version)} &rarr;</a>'
            )
        else:
            pager_parts.append("<span></span>")
        body = rendered.html + f'<nav class="mk-pager">{"".join(pager_parts)}</nav>'
        _write_html(
            out_dir,
            dest_rel,
            render_page(
                title=f"Release {entry.version}",
                version=version,
                codename=codename,
                channel=channel,
                page_rel_path=dest_rel,
                active_section="releases",
                sidebar=sidebar,
                body_html=body,
                toc=rendered.toc,
                rust_url=rust_url,
                portal_links=portal_links,
            ),
        )
        search_records.append(
            SearchRecord(
                title=f"Release {entry.version}",
                section="Releases",
                href=dest_rel,
                keywords=entry.summary[:160],
            )
        )


def _package_stroke_fonts_zip(dest: Path) -> tuple[str | None, int]:
    """Bundle all stroke font assets + CSS into a single downloadable zip."""
    fonts_dir = dest / "assets" / "fonts"
    if not fonts_dir.is_dir():
        return None, 0
    files = sorted(
        p
        for p in fonts_dir.iterdir()
        if p.is_file()
        and (
            p.suffix.lower() in {".woff2", ".woff", ".ttf", ".otf"}
            or p.name == "altium-monkey-stroke-fonts.css"
        )
    )
    if not files:
        return None, 0
    zip_path = fonts_dir / "altium-monkey-stroke-fonts.zip"
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for item in files:
            zf.write(item, arcname=item.name)
    return "assets/fonts/altium-monkey-stroke-fonts.zip", len(files)


def _render_stroke_fonts_page(
    dest: Path,
    zip_rel: str | None,
    zip_file_count: int,
) -> tuple[str, tuple[TocEntry, ...]]:
    """Build the Stroke Fonts guide, live specimen, and direct download page."""
    fonts_dir = dest / "assets" / "fonts"
    families = (
        (
            "Altium Stroke",
            "Default",
            "altium-stroke",
            "Classic Altium PCB default stroke font — fixed-proportion geometric vectors ideal for silkscreen designators, tables, and retro CAD aesthetics.",
            (
                ("Light", 300, "60/5", "-light"),
                ("Regular", 400, "60/10", ""),
                ("Bold", 700, "60/15", "-bold"),
            ),
        ),
        (
            "Altium Stroke Sans",
            "Sans Serif",
            "altium-stroke-sans",
            "Altium's proportional Sans Serif stroke font — clean, slightly tighter advance widths suited for dense fab drawings, pinout notes, and UI prose.",
            (
                ("Light", 300, "60/3.5", "-light"),
                ("Regular", 400, "60/7", ""),
                ("Bold", 700, "60/11", "-bold"),
            ),
        ),
        (
            "Altium Stroke Serif",
            "Serif",
            "altium-stroke-serif",
            "Altium's technical Serif stroke font — crisp bracketed strokes for formal title blocks, schematic annotations, and engineering documentation.",
            (
                ("Light", 300, "60/2.5", "-light"),
                ("Regular", 400, "60/5", ""),
                ("Bold", 700, "60/7", "-bold"),
            ),
        ),
    )

    def _file_kb(name: str) -> str:
        p = fonts_dir / name
        if not p.is_file():
            return ""
        kb = max(1, round(p.stat().st_size / 1024))
        return f"{kb} KB"

    toc = (
        TocEntry(2, "overview", "Overview & Why These Fonts Exist"),
        TocEntry(2, "quick-download", "Quick Download"),
        TocEntry(2, "live-specimens", "Live Specimens"),
        TocEntry(2, "individual-downloads", "Individual Font Downloads"),
        TocEntry(2, "using-the-fonts", "Using The Fonts (Web & Desktop)"),
        TocEntry(2, "internal-rendering", "PCB & Schematic Font Rendering"),
    )

    parts: list[str] = [
        '<p class="eyebrow">Typography &amp; Assets</p>',
        "<h1>Altium Stroke Fonts &amp; Downloads</h1>",
        "<p><code>altium-monkey</code> ships installable desktop and webfont conversions of "
        "Altium Designer's three classic PCB vector stroke fonts — <strong>Altium Stroke</strong> "
        "(Default), <strong>Altium Stroke Sans</strong>, and <strong>Altium Stroke Serif</strong> — "
        "compiled in three calibrated stroke weights (<code>Light 300</code>, "
        "<code>Regular 400</code>, <code>Bold 700</code>) and four formats "
        "(<code>WOFF2</code>, <code>WOFF</code>, <code>TTF</code>, <code>OTF</code>).</p>",
        '<h2 id="overview">Overview &amp; Why These Fonts Exist</h2>',
        "<p>Inside Altium Designer, PCB silkscreen and fabrication drawings rely on single-line "
        "vector stroke fonts where every glyph is defined by centerlines stroked with a round pen "
        "(specified as a height-to-width ratio such as <code>60/10</code> mil). Standard operating "
        "systems and web browsers cannot render Altium's internal stroke format directly.</p>",
        "<p>These outline font assets expand the stroke centerlines with round caps and joins into "
        "standard OpenType/TrueType and webfont binaries so you can use authentic Altium PCB "
        "typography in engineering docs, web tools, SVG diagrams, KiCad/Draftsman sheets, and "
        "fabrication notes — including Greek letters and engineering math symbols "
        "(<code>Ω µ ± ° × ÷ ∂ ∆ ∇ √</code>). This documentation site itself is rendered using "
        "these fonts (switch between <strong>Stroke</strong>, <strong>Sans</strong>, and "
        "<strong>Serif</strong> in the top-right bar).</p>",
        '<h2 id="quick-download">Quick Download</h2>',
        '<p style="display:flex;flex-wrap:wrap;gap:0.65rem;align-items:center;">',
    ]
    if zip_rel is not None:
        zip_kb = _file_kb("altium-monkey-stroke-fonts.zip")
        parts.append(
            f'<a class="mk-download-btn" href="../{html.escape(zip_rel, quote=True)}" download>'
            f"Download All Fonts (.zip &middot; {zip_file_count} files &middot; {zip_kb})</a>"
        )
    parts.extend(
        [
            '<a class="mk-download-btn" href="../assets/fonts/altium-monkey-stroke-fonts.css" download>'
            "Download @font-face CSS</a>",
            '<a class="mk-download-btn" href="../assets/fonts/demo.html">'
            "Open Fullscreen Specimen Demo &rarr;</a>",
            "</p>",
            '<h2 id="live-specimens">Live Specimens</h2>',
            "<p>All three families render live below using the exact bundled WOFF2 webfonts:</p>",
        ]
    )

    for css_family, short_name, _slug, desc, weights in families:
        parts.append(f"<h3>{html.escape(css_family)} ({html.escape(short_name)})</h3>")
        parts.append(f"<p>{html.escape(desc)}</p>")
        parts.append('<div class="mk-font-specimen">')
        for w_label, w_num, ratio, _suffix in weights:
            parts.append(
                '<div class="mk-font-specimen-row">'
                f'<span class="mk-font-specimen-label">{html.escape(w_label)} ({w_num} &middot; {html.escape(ratio)})</span>'
                f'<span class="mk-font-specimen-sample" style="font-family:\'{html.escape(css_family)}\',monospace;font-weight:{w_num};">'
                "R7 4.7kΩ ±1% &middot; C2 0.1µF 25V &middot; V = I×R &middot; ∇×E = -∂B/∂t"
                "</span>"
                "</div>"
            )
        parts.append("</div>")

    parts.extend(
        [
            '<h2 id="individual-downloads">Individual Font Downloads</h2>',
            '<div class="mk-table-wrap"><table><thead><tr>'
            "<th>Family</th><th>Weight</th><th>Height/Width</th>"
            "<th>Desktop (TTF / OTF)</th><th>Web (WOFF2 / WOFF)</th>"
            "</tr></thead><tbody>",
        ]
    )
    for css_family, _short_name, slug, _desc, weights in families:
        for w_label, w_num, ratio, suffix in weights:
            base = f"{slug}{suffix}"
            desktop_chips = []
            for ext in ("ttf", "otf"):
                fname = f"{base}.{ext}"
                if (fonts_dir / fname).is_file():
                    desktop_chips.append(
                        f'<a class="mk-dl-chip" href="../assets/fonts/{html.escape(fname, quote=True)}" '
                        f'download title="{html.escape(fname)} ({_file_kb(fname)})">'
                        f"{ext.upper()} ({_file_kb(fname)})</a>"
                    )
            web_chips = []
            for ext in ("woff2", "woff"):
                fname = f"{base}.{ext}"
                if (fonts_dir / fname).is_file():
                    web_chips.append(
                        f'<a class="mk-dl-chip" href="../assets/fonts/{html.escape(fname, quote=True)}" '
                        f'download title="{html.escape(fname)} ({_file_kb(fname)})">'
                        f"{ext.upper()} ({_file_kb(fname)})</a>"
                    )
            parts.append(
                "<tr>"
                f"<td><code>{html.escape(css_family)}</code></td>"
                f"<td>{html.escape(w_label)} (<code>{w_num}</code>)</td>"
                f"<td><code>{html.escape(ratio)}</code></td>"
                f'<td><span class="mk-dl-links">{"".join(desktop_chips)}</span></td>'
                f'<td><span class="mk-dl-links">{"".join(web_chips)}</span></td>'
                "</tr>"
            )
    parts.append("</tbody></table></div>")

    css_snippet = (
        '<link rel="stylesheet" href="fonts/altium-monkey-stroke-fonts.css">\n'
        "<style>\n"
        "  body { font-family: 'Altium Stroke', monospace; font-weight: 400; }\n"
        "  h1   { font-family: 'Altium Stroke Sans', sans-serif; font-weight: 700; }\n"
        "</style>"
    )
    parts.extend(
        [
            '<h2 id="using-the-fonts">Using The Fonts (Web &amp; Desktop)</h2>',
            "<ul>"
            "<li><strong>Web apps &amp; HTML reports:</strong> Drop <code>altium-monkey-stroke-fonts.css</code> "
            "and the <code>.woff2</code> files into your static assets folder and reference "
            "<code>'Altium Stroke'</code>, <code>'Altium Stroke Sans'</code>, or "
            "<code>'Altium Stroke Serif'</code> in CSS.</li>"
            "<li><strong>Windows / macOS / Linux desktop:</strong> Download the <code>.ttf</code> "
            "(or <code>.otf</code>) files and install them into your OS font manager for use in "
            "Inkscape, Illustrator, Draftsman, KiCad, LibreOffice, or Matplotlib.</li>"
            "</ul>",
            render_code_block(css_snippet, "html"),
            '<h2 id="internal-rendering">PCB &amp; Schematic Font Rendering</h2>',
            "<p>Note that <code>altium-monkey</code>'s internal Gerber, IPC-2581, and PCB SVG "
            "pipelines stroke Altium's built-in stroke fonts directly from native vector tables "
            "(requiring zero installed OS fonts), and ship OFL-licensed Croscore TrueType stand-ins "
            "(Arimo, Tinos, Cousine) for Windows Arial / Times New Roman / Courier New parity on "
            "Linux and macOS. For full details on font policies, embedded <code>EmbeddedFonts6</code> "
            "extraction, and schematic Paint IR shaping, see "
            '<a href="../guides/fonts.html">Text &amp; Font Rendering</a>.</p>',
        ]
    )
    return "".join(parts), toc


def build_site(
    *,
    repo_root: Path = REPO_ROOT,
    out_dir: Path | None = None,
    include_api: bool = True,
    rust_url: str | None = None,
    agent_monkey_url: str | None = None,
    codename: str = RELEASE_CODENAME,
    channel: str = "auto",
) -> Path:
    dest = out_dir or (repo_root / "site")
    if dest.exists():
        shutil.rmtree(dest)
    dest.mkdir(parents=True, exist_ok=True)

    normalized_rust_url = rust_url.strip() if rust_url and rust_url.strip() else None
    normalized_agent_monkey_url = (
        agent_monkey_url.strip()
        if agent_monkey_url and agent_monkey_url.strip()
        else None
    )
    portal_links: tuple[tuple[str, str, bool], ...] = (
        (("Agent Monkey", normalized_agent_monkey_url, True),)
        if normalized_agent_monkey_url
        else ()
    )
    version = _read_version(repo_root)
    examples = _load_examples(repo_root)
    releases = load_release_notes(repo_root / "docs" / "releases")
    resolved_channel = resolve_release_channel(
        channel,
        version=version,
        releases=releases,
    )
    api_groups = collect_api_groups(repo_root) if include_api else ()
    routes = _build_route_map(repo_root, examples)
    sidebar = _build_sidebar(repo_root, api_groups, releases)
    search_records: list[SearchRecord] = []

    _copy_static_assets(repo_root, dest)
    fonts_zip_rel, fonts_zip_count = _package_stroke_fonts_zip(dest)
    fonts_html, fonts_toc = _render_stroke_fonts_page(
        dest, fonts_zip_rel, fonts_zip_count
    )
    _write_html(
        dest,
        "fonts/index.html",
        render_page(
            title="Altium Stroke Fonts & Downloads",
            version=version,
            codename=codename,
            channel=resolved_channel,
            page_rel_path="fonts/index.html",
            active_section="fonts",
            sidebar=sidebar,
            body_html=fonts_html,
            toc=fonts_toc,
            rust_url=normalized_rust_url,
            portal_links=portal_links,
        ),
    )
    search_records.append(
        SearchRecord(
            title="Altium Stroke Fonts & Downloads",
            section="Fonts",
            href="fonts/index.html",
            keywords="stroke font woff2 ttf otf download sans serif specimen demo",
        )
    )

    aod_path = repo_root / "docs" / "altium_output_differences.md"
    aod_count = 0
    aod_text = ""
    aod_doc: AodDocument | None = None
    if aod_path.is_file():
        aod_text = aod_path.read_text(encoding="utf-8")
        aod_doc = parse_aod_register(aod_text)
        aod_count = len(aod_doc.entries)

    symbol_targets = _build_symbol_targets(repo_root, api_groups, aod_doc)

    if aod_doc is not None:
        aod_rewrite = _make_link_rewriter(
            "docs/altium_output_differences.md", "aod.html", routes
        )
        aod_code_links = _make_code_link_resolver("aod.html", symbol_targets)
        aod_html, aod_toc = render_aod_page(
            aod_text,
            rewrite_link=aod_rewrite,  # type: ignore[arg-type]
            resolve_code_link=aod_code_links,
        )
        _write_html(
            dest,
            "aod.html",
            render_page(
                title="Altium Output Differences (AOD)",
                version=version,
                codename=codename,
                channel=resolved_channel,
                page_rel_path="aod.html",
                active_section="aod",
                sidebar=sidebar,
                body_html=aod_html,
                toc=aod_toc,
                rust_url=normalized_rust_url,
                portal_links=portal_links,
            ),
        )
        for entry in aod_doc.entries:
            search_records.append(
                SearchRecord(
                    title=f"{entry.aod_id}: {entry.title}",
                    section="AOD",
                    href=f"aod.html#{entry.anchor}",
                    keywords=f"{entry.kind_label} {' '.join(entry.outputs)} {entry.section}",
                )
            )

    _write_html(
        dest,
        "index.html",
        render_page(
            title="Home",
            version=version,
            codename=codename,
            channel=resolved_channel,
            page_rel_path="index.html",
            active_section="home",
            sidebar=sidebar,
            body_html=_render_home_body(
                version,
                examples,
                api_groups,
                releases,
                aod_count,
                rust_url=normalized_rust_url,
                agent_monkey_url=normalized_agent_monkey_url,
            ),
            rust_url=normalized_rust_url,
            portal_links=portal_links,
        ),
    )

    _render_markdown_pages(
        repo_root,
        dest,
        version,
        codename,
        resolved_channel,
        routes,
        sidebar,
        search_records,
        symbol_targets,
        rust_url=normalized_rust_url,
        portal_links=portal_links,
    )
    _render_license_page(
        repo_root,
        dest,
        version,
        codename,
        resolved_channel,
        sidebar,
        rust_url=normalized_rust_url,
        portal_links=portal_links,
    )
    _render_release_pages(
        dest,
        version,
        codename,
        resolved_channel,
        releases,
        routes,
        sidebar,
        search_records,
        symbol_targets,
        rust_url=normalized_rust_url,
        portal_links=portal_links,
    )

    _write_html(
        dest,
        "examples/index.html",
        render_page(
            title="Examples Showcase",
            version=version,
            codename=codename,
            channel=resolved_channel,
            page_rel_path="examples/index.html",
            active_section="examples",
            sidebar=sidebar,
            body_html=_render_examples_gallery(examples),
            rust_url=normalized_rust_url,
            portal_links=portal_links,
        ),
    )
    for ex in examples:
        detail_html, detail_toc = _render_example_detail(
            repo_root, dest, ex, routes, symbol_targets
        )
        dest_rel = f"examples/{ex.example_id}.html"
        _write_html(
            dest,
            dest_rel,
            render_page(
                title=ex.title,
                version=version,
                codename=codename,
                channel=resolved_channel,
                page_rel_path=dest_rel,
                active_section="examples",
                sidebar=sidebar,
                body_html=detail_html,
                toc=detail_toc,
                rust_url=normalized_rust_url,
                portal_links=portal_links,
            ),
        )
        search_records.append(
            SearchRecord(
                title=ex.title,
                section="Examples",
                href=dest_rel,
                keywords=f"{ex.example_id} {' '.join(ex.areas)} {' '.join(ex.tags)}",
            )
        )

    _write_html(
        dest,
        "api/index.html",
        render_page(
            title="Python API Reference",
            version=version,
            codename=codename,
            channel=resolved_channel,
            page_rel_path="api/index.html",
            active_section="api",
            sidebar=sidebar,
            body_html=_render_api_index_page(api_groups),
            rust_url=normalized_rust_url,
            portal_links=portal_links,
        ),
    )
    for group in api_groups:
        dest_rel = f"api/{group.slug}.html"
        group_html, group_toc = render_api_group_page(group)
        _write_html(
            dest,
            dest_rel,
            render_page(
                title=f"API: {group.title}",
                version=version,
                codename=codename,
                channel=resolved_channel,
                page_rel_path=dest_rel,
                active_section="api",
                sidebar=sidebar,
                body_html=group_html,
                toc=group_toc,
                rust_url=normalized_rust_url,
                portal_links=portal_links,
            ),
        )
        for sym in group.symbols:
            search_records.append(
                SearchRecord(
                    title=sym.name,
                    section=f"API · {group.title}",
                    href=f"{dest_rel}#sym-{sym.name.lower()}",
                    keywords=f"{sym.kind} {sym.import_path}",
                )
            )

    search_payload = [
        {
            "title": r.title,
            "section": r.section,
            "href": r.href,
            "keywords": r.keywords,
        }
        for r in search_records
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
    # rustdoc -D warnings already verifies all Rust API doc links.
    return rel.startswith("api/rust/")


def check_internal_links(site_dir: Path) -> list[str]:
    broken: list[str] = []
    root = site_dir.resolve()
    id_re = re.compile(r'\bid="([^"]+)"')
    ids_by_file: dict[Path, set[str]] = {}
    html_files = sorted(site_dir.rglob("*.html"))
    texts_by_file: dict[Path, str] = {}
    for html_file in html_files:
        if _is_skipped_link_check_html(site_dir, html_file):
            continue
        resolved_file = html_file.resolve()
        text = html_file.read_text(encoding="utf-8")
        texts_by_file[resolved_file] = text
        ids_by_file[resolved_file] = set(id_re.findall(text))

    for html_file in html_files:
        if _is_skipped_link_check_html(site_dir, html_file):
            continue
        resolved_self = html_file.resolve()
        text = texts_by_file[resolved_self]
        rel_self = html_file.relative_to(site_dir)
        for match in _HREF_RE.finditer(text):
            href = match.group(1).strip()
            if not href or href.startswith(
                ("http://", "https://", "mailto:", "javascript:")
            ):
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
                    target_ids = set(
                        id_re.findall(resolved.read_text(encoding="utf-8"))
                    )
                    ids_by_file[resolved] = target_ids
                if fragment not in target_ids:
                    broken.append(f"{rel_self} -> {href} (missing anchor #{fragment})")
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
        description="Build the Monkey-themed static HTML documentation site."
    )
    parser.add_argument(
        "--out", type=Path, default=None, help="Output directory (default: site/)."
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="Build into a temp folder and verify internal links.",
    )
    parser.add_argument(
        "--serve",
        action="store_true",
        help="Serve the built site locally after building.",
    )
    parser.add_argument(
        "--port", type=int, default=8765, help="Local server port when using --serve."
    )
    parser.add_argument(
        "--no-api", action="store_true", help="Skip Python API reference introspection."
    )
    parser.add_argument(
        "--rust-url",
        type=str,
        default=None,
        help="Optional URL (absolute or relative, e.g. ../site_rust/index.html) for the standalone Rust docs portal link.",
    )
    parser.add_argument(
        "--agent-monkey-url",
        type=str,
        default=None,
        help="Optional URL (absolute or relative, e.g. agent-monkey/index.html) for the Agent Monkey docs portal link.",
    )
    parser.add_argument(
        "--channel",
        choices=VALID_CLI_CHANNELS,
        default="auto",
        help="Release channel treatment: 'auto' (default), 'prerelease', or 'stable'.",
    )
    args = parser.parse_args(argv)

    if args.check:
        with tempfile.TemporaryDirectory(prefix="am_docs_check_") as tmp:
            built = build_site(
                out_dir=Path(tmp) / "site",
                include_api=not args.no_api,
                rust_url=args.rust_url,
                agent_monkey_url=args.agent_monkey_url,
                channel=args.channel,
            )
            broken = check_internal_links(built)
            if broken:
                print("Broken internal links found:", file=sys.stderr)
                for item in broken[:40]:
                    print(f"  - {item}", file=sys.stderr)
                return 1
            page_count = sum(1 for _ in built.rglob("*.html"))
            print(f"OK: built {page_count} HTML pages with 0 broken internal links.")
            return 0

    built = build_site(
        out_dir=args.out,
        include_api=not args.no_api,
        rust_url=args.rust_url,
        agent_monkey_url=args.agent_monkey_url,
        channel=args.channel,
    )
    page_count = sum(1 for _ in built.rglob("*.html"))
    print(f"Built {page_count} HTML pages into {built}")
    if args.serve:
        _serve_dir(built, args.port)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
