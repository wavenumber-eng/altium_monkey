"""Tests for the standalone Rust documentation portal builder (altium-monkey.rs)."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import ModuleType


SITE_ROOT = Path(__file__).resolve().parents[1]
TOOLS_DIR = SITE_ROOT / "tools"


def _load_tool(name: str) -> ModuleType:
    tools_str = str(TOOLS_DIR)
    if tools_str not in sys.path:
        sys.path.insert(0, tools_str)
    path = TOOLS_DIR / f"{name}.py"
    spec = importlib.util.spec_from_file_location(f"rust_docs_tool_{name}", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_build_rust_docs_site_outputs_highlighting_and_links(tmp_path: Path) -> None:
    builder = _load_tool("build_rust_docs")
    built = builder.build_rust_site(
        repo_root=SITE_ROOT,
        out_dir=tmp_path / "site_rust",
    )

    required_pages = (
        "index.html",
        "crates.html",
        "fab.html",
        "multiboard.html",
        "cookbook.html",
    )
    required_assets = (
        "assets/altium-monkey-docs.css",
        "assets/docs-site.js",
        "assets/search-index.js",
    )
    missing = [
        rel
        for rel in (*required_pages, *required_assets)
        if not (built / rel).is_file()
    ]
    assert not missing, missing

    broken = builder.check_internal_links(built)
    assert not broken, "\n".join(broken[:20])

    # Every content page renders with Rust portal branding and Rust syntax highlighting.
    for rel in required_pages:
        page_html = (built / rel).read_text(encoding="utf-8")
        assert "altium-monkey.rs" in page_html, rel
        assert "Rust Power-User Docs" in page_html, rel
        assert 'data-theme="amber"' in page_html, rel
        assert 'data-font="stroke"' in page_html, rel

    home_html = (built / "index.html").read_text(encoding="utf-8")
    for token in (
        "Pre-Release / Binaries-First Distribution",
        "altium-cruncher",
        "crates.io",
        'class="mk-callout" data-kind="warning"',
        'class="lang-rust"',
        "altium-monkey-fab",
        "altium-monkey-multiboard",
    ):
        assert token in home_html, token
    assert 'data-external-portal="true"' not in home_html
    assert "Crate API (rustdoc)" not in home_html

    fab_html = (built / "fab.html").read_text(encoding="utf-8")
    for token in (
        'class="lang-rust"',
        "Fab::new",
        "to_gerbers",
        "to_nc_drill",
        "to_ipc2581",
        "to_odbpp",
        "to_odbpp_with_virtual",
        "to_svg",
        "to_pnp",
        "to_bom",
        "OdbppOptions",
        "VirtualLayerOptions",
    ):
        assert token in fab_html, token

    mb_html = (built / "multiboard.html").read_text(encoding="utf-8")
    for token in (
        'class="lang-rust"',
        "MultiboardProject",
        "AltiumSystem",
        "MbaDoc",
        "with_poses",
        "Transform",
    ):
        assert token in mb_html, token

    cookbook_html = (built / "cookbook.html").read_text(encoding="utf-8")
    for token in (
        'class="lang-rust"',
        "PcbDocOwned",
        "SchDoc",
        "PrjPcb",
        "to_odbpp_with_virtual",
        "bake_virtual_layers_to_pcbdoc",
    ):
        assert token in cookbook_html, token

    # CLI --check mode succeeds cleanly.
    assert builder.main(["--check"]) == 0


def test_rust_docs_main_portal_backlink_and_rustdoc_mount(tmp_path: Path) -> None:
    builder = _load_tool("build_rust_docs")

    # Simulate a prebuilt cargo doc directory containing crate subdirectories (no top index.html).
    fake_rustdoc = tmp_path / "target_doc"
    (fake_rustdoc / "altium_monkey_fab").mkdir(parents=True)
    (fake_rustdoc / "altium_monkey_fab" / "index.html").write_text(
        "<!DOCTYPE html><html><body><h1>altium_monkey_fab</h1></body></html>\n",
        encoding="utf-8",
    )
    (fake_rustdoc / "altium_monkey_pcb").mkdir(parents=True)
    (fake_rustdoc / "altium_monkey_pcb" / "index.html").write_text(
        "<!DOCTYPE html><html><body><h1>altium_monkey_pcb</h1></body></html>\n",
        encoding="utf-8",
    )

    built = builder.build_rust_site(
        repo_root=SITE_ROOT,
        out_dir=tmp_path / "site_rust",
        main_docs_url="../site/index.html",
        rustdoc_dir=fake_rustdoc,
    )

    assert (built / "api" / "index.html").is_file()
    assert (built / "api" / "altium_monkey_fab" / "index.html").is_file()
    assert (built / "api" / "altium_monkey_pcb" / "index.html").is_file()

    api_index = (built / "api" / "index.html").read_text(encoding="utf-8")
    assert "altium_monkey_fab/index.html" in api_index
    assert "altium_monkey_pcb/index.html" in api_index

    for rel in ("index.html", "crates.html", "fab.html", "multiboard.html", "cookbook.html"):
        page_html = (built / rel).read_text(encoding="utf-8")
        assert 'data-external-portal="true" href="../site/index.html"' in page_html, rel
        assert 'href="api/index.html">Crate API (rustdoc) &#8599;</a>' in page_html, rel

    assert builder.check_internal_links(built) == []
    assert builder.main(["--main-docs-url", "../site/index.html", "--check"]) == 0


def test_main_and_rust_sites_link_side_by_side(tmp_path: Path) -> None:
    main_builder = _load_tool("build_docs")
    rust_builder = _load_tool("build_rust_docs")

    main_site = main_builder.build_site(
        repo_root=SITE_ROOT,
        out_dir=tmp_path / "site",
        include_api=False,
        rust_url="../site_rust/index.html",
    )
    rust_site = rust_builder.build_rust_site(
        repo_root=SITE_ROOT,
        out_dir=tmp_path / "site_rust",
        main_docs_url="../site/index.html",
    )

    assert main_builder.check_internal_links(main_site) == []
    assert rust_builder.check_internal_links(rust_site) == []

    # Main site links cleanly to Rust site from root and nested guides.
    main_home = (main_site / "index.html").read_text(encoding="utf-8")
    assert 'data-external-portal="true" href="../site_rust/index.html"' in main_home
    assert ((main_site / "index.html").parent / "../site_rust/index.html").resolve() == (
        rust_site / "index.html"
    ).resolve()

    main_odbpp = (main_site / "guides" / "odbpp.html").read_text(encoding="utf-8")
    assert 'data-external-portal="true" href="../../site_rust/index.html"' in main_odbpp
    assert (
        (main_site / "guides" / "odbpp.html").parent / "../../site_rust/index.html"
    ).resolve() == (rust_site / "index.html").resolve()

    # Rust site links cleanly back to Main site from root and guide pages.
    for rel in ("index.html", "fab.html", "cookbook.html"):
        rust_page = (rust_site / rel).read_text(encoding="utf-8")
        assert 'data-external-portal="true" href="../site/index.html"' in rust_page, rel
        assert ((rust_site / rel).parent / "../site/index.html").resolve() == (
            main_site / "index.html"
        ).resolve()


def test_rust_docs_prerelease_and_stable_channels(tmp_path: Path) -> None:
    builder = _load_tool("build_rust_docs")

    assert builder.RELEASE_CODENAME == "santy-claws"
    assert builder.RELEASE_CHANNEL == "prerelease"

    pre_site = builder.build_rust_site(
        repo_root=SITE_ROOT,
        out_dir=tmp_path / "site_rust_pre",
    )
    stable_site = builder.build_rust_site(
        repo_root=SITE_ROOT,
        out_dir=tmp_path / "site_rust_stable",
        channel="stable",
    )

    pages = ("index.html", "crates.html", "fab.html", "multiboard.html", "cookbook.html")
    for rel in pages:
        pre_html = (pre_site / rel).read_text(encoding="utf-8")
        assert '<meta name="robots" content="noindex, nofollow">' in pre_html, rel
        assert 'class="mk-prerelease-banner"' in pre_html, rel
        assert "Pre-release / Bleeding-edge" in pre_html, rel
        assert "<code>v2026.12.3</code> &middot; <code>santy-claws</code>" in pre_html, rel
        assert (
            'data-channel="prerelease">v2026.12.3 &middot; santy-claws &middot; pre-release<'
            in pre_html
        ), rel

        stable_html = (stable_site / rel).read_text(encoding="utf-8")
        assert '<meta name="robots" content="noindex, nofollow">' not in stable_html, rel
        assert 'class="mk-prerelease-banner"' not in stable_html, rel
        assert "Pre-release / Bleeding-edge" not in stable_html, rel
        assert "&middot; pre-release" not in stable_html, rel
        assert (
            'data-channel="stable">v2026.12.3 &middot; santy-claws<' in stable_html
        ), rel

    assert builder.main(["--channel", "prerelease", "--check"]) == 0
    assert builder.main(["--channel", "stable", "--check"]) == 0
