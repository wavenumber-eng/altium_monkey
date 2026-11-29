"""Tests for split release notes generation and the static HTML docs builder."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import ModuleType


PUBLIC_ROOT = Path(__file__).resolve().parents[1]
TOOLS_DIR = PUBLIC_ROOT / "tools"


def _load_tool(name: str) -> ModuleType:
    tools_str = str(TOOLS_DIR)
    if tools_str not in sys.path:
        sys.path.insert(0, tools_str)
    path = TOOLS_DIR / f"{name}.py"
    spec = importlib.util.spec_from_file_location(f"docs_tool_{name}", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_release_notes_split_ordering() -> None:
    gen = _load_tool("generate_docs")
    entries = gen.load_release_notes(PUBLIC_ROOT / "docs" / "releases")
    versions = [entry.version for entry in entries]
    assert len(entries) >= 51
    assert versions[0] == "2026.11.26"
    assert versions[1] == "2026.9.22"
    assert versions[-1] == "2026.4.15"
    assert versions.index("2026.9.13.post1") < versions.index("2026.9.13")
    assert versions.index("2026.9.12.post2") < versions.index("2026.9.12.post1")
    assert versions.index("2026.9.12.post1") < versions.index("2026.9.12")


def test_release_notes_root_and_check() -> None:
    gen = _load_tool("generate_docs")
    entries = gen.load_release_notes(PUBLIC_ROOT / "docs" / "releases")
    root_md = gen.render_root_release_notes(entries)
    assert "Package version: `2026.11.26`" in root_md
    assert "docs/releases/2026.4.15.md" in root_md
    assert gen.write_docs(check=True) == 0


def test_build_docs_site_outputs_and_links(tmp_path: Path) -> None:
    builder = _load_tool("build_docs")
    built = builder.build_site(
        repo_root=PUBLIC_ROOT, out_dir=tmp_path / "site", include_api=True
    )
    required = (
        "index.html",
        "aod.html",
        "cli/index.html",
        "cli/fab.html",
        "cli/rendering.html",
        "cli/commands.html",
        "examples/index.html",
        "api/index.html",
        "releases/index.html",
        "releases/2026.11.26.html",
        "releases/2026.9.22.html",
        "schemas/index.html",
        "guides/install.html",
        "guides/patterns-assets.html",
        "guides/pcb_layer_stacks.html",
        "guides/launcher_outjob.html",
        "guides/fonts.html",
        "assets/altium-monkey-docs.css",
        "assets/docs-site.js",
        "assets/search-index.js",
    )
    missing = [rel for rel in required if not (built / rel).is_file()]
    assert not missing, missing
    broken = builder.check_internal_links(built)
    assert not broken, "\n".join(broken[:20])


def test_build_docs_site_theme_aod_and_api_controls(tmp_path: Path) -> None:
    builder = _load_tool("build_docs")
    built = builder.build_site(
        repo_root=PUBLIC_ROOT, out_dir=tmp_path / "site", include_api=True
    )
    home_html = (built / "index.html").read_text(encoding="utf-8")
    for token in (
        'data-theme="amber"',
        'data-set-theme="amber"',
        'data-set-theme="light"',
        'data-font="stroke"',
        'data-set-font="stroke-sans"',
        'data-set-font="stroke-serif"',
        'class="mk-brand-monkey"',
        "v2026.11.26 &middot; gobblerito",
    ):
        assert token in home_html
    assert 'data-set-font="system"' not in home_html

    aod_html = (built / "aod.html").read_text(encoding="utf-8")
    for token in (
        'id="aod-001"',
        'id="aod-076"',
        'data-filter-scope="aod"',
        "https://bugcrunch.live.altium.com/#/bug/1345",
        "https://forum.live.altium.com/#/posts/190484",
        "BC #1345",
        "Forum #190484",
    ):
        assert token in aod_html
    assert "Appz #" not in aod_html
    assert "Rack L6_" not in aod_html

    api_index = (built / "api" / "index.html").read_text(encoding="utf-8")
    for token in ("fab.html", "paint-ir.html", "schematics.html", "multiboard.html"):
        assert token in api_index

    mb_guide = (built / "guides" / "multiboard.html").read_text(encoding="utf-8")
    for token in (
        'class="mk-sym-link" href="../api/multiboard.html#sym-altiumsystem"><code>AltiumSystem</code></a>',
        'class="mk-sym-link" href="../api/multiboard.html#sym-mbssystemnetlist"><code>MbsSystemNetlist</code></a>',
        'class="mk-sym-link" href="../api/multiboard.html#sym-altiumprjmbd"><code>AltiumPrjMbd</code></a>',
    ):
        assert token in mb_guide

    fab_api = (built / "api" / "fab.html").read_text(encoding="utf-8")
    for token in ('id="sym-fabview"', 'id="sym-gerberoptions"', 'id="sym-svgoptions"'):
        assert token in fab_api

    fab_guide = (built / "guides" / "fab.html").read_text(encoding="utf-8")
    for token in (
        'class="mk-sym-link" href="../api/fab.html#sym-fabview"><code>FabView</code></a>',
        'class="mk-sym-link" href="../api/fab.html#sym-gerberoptions"><code>GerberOptions</code></a>',
        'class="mk-sym-link" href="../aod.html#aod-001"><code>AOD-001</code></a>',
        "ODB++",
        'class="mk-nav-group"',
        "<h3>Altium Output Differences</h3>",
        "<h3>CLI (altium-cruncher)</h3>",
    ):
        assert token in fab_guide

    schemas_page = (built / "schemas" / "index.html").read_text(encoding="utf-8")
    assert "Why TypeSpec?" in schemas_page
    assert "Revision Scheme" in schemas_page
    assert not (built / "schemas" / "why_typespec.html").exists()
    assert not (built / "schemas" / "spec.html").exists()

    css_text = (built / "assets" / "altium-monkey-docs.css").read_text(encoding="utf-8")
    for token in (
        "--mk-body-weight: 300;",
        "--mk-inline-code-font:",
        "--mk-radius: 0;",
        "a.mk-sym-link",
        "scrollbar-color:",
        "::-webkit-scrollbar-thumb",
    ):
        assert token in css_text
    assert '[data-theme="green"]' not in css_text
    assert '[data-theme="blue"]' not in css_text
    assert '[data-font="system"]' not in css_text


def test_svg_examples_and_featured_have_committed_previews(tmp_path: Path) -> None:
    builder = _load_tool("build_docs")
    refresh = _load_tool("refresh_example_previews")
    assert refresh.check_previews(PUBLIC_ROOT) == []

    built = builder.build_site(
        repo_root=PUBLIC_ROOT, out_dir=tmp_path / "site", include_api=False
    )
    examples = builder._load_examples(PUBLIC_ROOT)
    by_id = {ex.example_id: ex for ex in examples}
    for feat_id in builder._FEATURED_EXAMPLES:
        assert by_id[feat_id].preview_svgs, f"featured example {feat_id} has no preview SVGs"

    mb_html = (built / "examples" / "multiboard_system_netlist_and_c0.html").read_text(
        encoding="utf-8"
    )
    assert 'id="output-previews"' in mb_html
    assert "previews/multiboard_system_netlist_and_c0/system_topology.svg" in mb_html
    assert "previews/multiboard_system_netlist_and_c0/system_topology_dark.svg" in mb_html
    assert (
        built
        / "examples"
        / "previews"
        / "multiboard_system_netlist_and_c0"
        / "system_topology.svg"
    ).is_file()
    assert builder.check_internal_links(built) == []
    assert not (built / "assets" / "images" / "examples").exists()

    broken_svg = (
        built
        / "examples"
        / "previews"
        / "multiboard_system_netlist_and_c0"
        / "system_topology_dark.svg"
    )
    broken_svg.unlink()
    broken = builder.check_internal_links(built)
    assert any("system_topology_dark.svg" in item for item in broken), broken
