"""Tests for split release notes generation and the static HTML docs builder."""

from __future__ import annotations

import importlib.metadata
import importlib.util
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tomllib
import zipfile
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
        "guides/gerber.html",
        "guides/ipc2581.html",
        "guides/odbpp.html",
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
    assert not (built / "rust" / "index.html").exists()
    assert not (built / "rust" / "cookbook.html").exists()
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
        'data-channel="prerelease">v2026.12.3 &middot; santy-claws &middot; pre-release<',
        'class="mk-prerelease-banner"',
        '<meta name="robots" content="noindex, nofollow">',
    ):
        assert token in home_html
    assert 'data-set-font="system"' not in home_html

    aod_html = (built / "aod.html").read_text(encoding="utf-8")
    for token in (
        'id="aod-001"',
        'id="aod-076"',
        *(f'id="aod-{num:03d}"' for num in range(77, 91)),
        'data-filter-scope="aod"',
        "https://bugcrunch.live.altium.com/#/bug/1345",
        "https://forum.live.altium.com/#/posts/190484",
        "BC #1345",
        "Forum #190484",
    ):
        assert token in aod_html

    api_index = (built / "api" / "index.html").read_text(encoding="utf-8")
    for token in ("fab.html", "paint-ir.html", "schematics.html", "multiboard.html"):
        assert token in api_index

    mb_guide = (built / "guides" / "multiboard.html").read_text(encoding="utf-8")
    for token in (
        'class="mk-sym-link" href="../api/multiboard.html#sym-altiumsystem"><code>AltiumSystem</code></a>',
        'class="mk-sym-link" href="../api/multiboard.html#sym-mbssystemnetlist"><code>MbsSystemNetlist</code></a>',
        'class="mk-sym-link" href="../api/multiboard.html#sym-altiumprjmbd"><code>AltiumPrjMbd</code></a>',
        'class="mk-sym-link" href="../api/multiboard.html#sym-altiummbadoc"><code>AltiumMbaDoc</code></a>',
        'class="mk-sym-link" href="../api/multiboard.html#sym-mbatransform"><code>MbaTransform</code></a>',
        'class="mk-sym-link" href="../api/multiboard.html#sym-mbapart"><code>MbaPart</code></a>',
    ):
        assert token in mb_guide

    fab_api = (built / "api" / "fab.html").read_text(encoding="utf-8")
    for token in (
        'id="sym-fabview"',
        'id="sym-gerberoptions"',
        'id="sym-svgoptions"',
        'id="sym-odbppoptions"',
        'id="sym-fabodbppoptions"',
        'id="sym-boardodbppoptions"',
    ):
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
        ".mk-prerelease-banner",
        'data-channel="prerelease"',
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
    # Example preview SVGs must not be duplicated under site/assets/images/examples/.
    assert not (built / "assets" / "images" / "examples").exists()

    # Verify check_internal_links catches broken <img> / data-dark-src assets.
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


def test_rust_portal_link_and_syntax_highlighter(tmp_path: Path) -> None:
    builder = _load_tool("build_docs")

    # Default Python+CLI site ships with no embedded Rust pages and no Rust portal link.
    default_site = builder.build_site(
        repo_root=PUBLIC_ROOT,
        out_dir=tmp_path / "site_default",
        include_api=False,
    )
    assert not (default_site / "rust").exists()
    default_home = (default_site / "index.html").read_text(encoding="utf-8")
    assert 'data-external-portal="true"' not in default_home
    assert "Rust Docs" not in default_home
    search_js = (default_site / "assets" / "search-index.js").read_text(encoding="utf-8")
    assert '"section": "Rust"' not in search_js
    assert builder.check_internal_links(default_site) == []

    # Enabling --rust-url adds a conspicuous portal link in top-nav and home card.
    portal_site = builder.build_site(
        repo_root=PUBLIC_ROOT,
        out_dir=tmp_path / "site_portal",
        include_api=False,
        rust_url="../site_rust/index.html",
    )
    portal_home = (portal_site / "index.html").read_text(encoding="utf-8")
    assert 'data-external-portal="true" href="../site_rust/index.html"' in portal_home
    assert "Rust Docs" in portal_home

    portal_odbpp = (portal_site / "guides" / "odbpp.html").read_text(encoding="utf-8")
    assert 'data-external-portal="true" href="../../site_rust/index.html"' in portal_odbpp
    assert "virtual_layers" in portal_odbpp

    rust_blocks: list[str] = []
    for section in ("guides", "cli"):
        for page in sorted((portal_site / section).rglob("*.html")):
            if 'class="lang-rust"' in page.read_text(encoding="utf-8"):
                rust_blocks.append(page.relative_to(portal_site).as_posix())
    assert not rust_blocks, f"unexpected Rust code blocks in Python/CLI docs: {rust_blocks}"

    assert builder.check_internal_links(portal_site) == []

    # Verify Rust highlighter still handles char literals before lifetimes and balanced raw strings.
    from _docs_site._syntax import highlight_code

    highlighted = highlight_code("let c: &'a str = r#\"a \"b\" c\"#; let ch = 'x';", "rust")
    assert '<span class="tok-dec">&#x27;a</span>' in highlighted
    assert '<span class="tok-str">r#&quot;a &quot;b&quot; c&quot;#</span>' in highlighted
    assert '<span class="tok-str">&#x27;x&#x27;</span>' in highlighted

    cli_commands = (portal_site / "cli" / "commands.html").read_text(encoding="utf-8")
    assert "Native (Rust)" in cli_commands

    install_html = (portal_site / "guides" / "install.html").read_text(encoding="utf-8")
    assert "--build-info" in install_html


def test_built_docs_site_has_no_broken_markdown_links(tmp_path: Path) -> None:
    builder = _load_tool("build_docs")
    rust_builder = _load_tool("build_rust_docs")
    built = builder.build_site(
        repo_root=PUBLIC_ROOT,
        out_dir=tmp_path / "site",
        include_api=True,
    )
    rust_built = rust_builder.build_rust_site(
        repo_root=PUBLIC_ROOT,
        out_dir=tmp_path / "site_rust",
    )

    odbpp_html = (built / "guides" / "odbpp.html").read_text(encoding="utf-8")
    assert "How the ODB++ Exporter Works Under the Hood" in odbpp_html
    assert "Conformance, Read-Back" in odbpp_html
    assert "donut_r" in odbpp_html

    broken_markdown_tokens = (
        "](http",
        "BugCrunch [BugCrunch",
    )
    broken_links: list[str] = []
    for root in (built, rust_built):
        for page in sorted(root.rglob("*.html")):
            rel = page.relative_to(root).as_posix()
            body = page.read_text(encoding="utf-8")
            for token in broken_markdown_tokens:
                if token in body:
                    broken_links.append(f"{root.name}/{rel}: {token}")
    assert not broken_links, "\n".join(broken_links)


def test_docs_prerelease_and_stable_channels_and_workflow_gate(tmp_path: Path) -> None:
    builder = _load_tool("build_docs")
    gen = _load_tool("generate_docs")
    releases = gen.load_release_notes(PUBLIC_ROOT / "docs" / "releases")

    assert builder.RELEASE_CODENAME == "santy-claws"
    assert builder.RELEASE_CHANNEL == "prerelease"
    assert (
        builder.resolve_release_channel(
            "auto",
            version="2026.12.3",
            releases=releases,
            default_channel="prerelease",
        )
        == "prerelease"
    )
    assert (
        builder.resolve_release_channel(
            "auto",
            version="2026.12.3",
            releases=releases,
            default_channel="stable",
        )
        == "prerelease"
    )
    assert (
        builder.resolve_release_channel(
            "auto",
            version="2026.11.26",
            releases=releases,
            default_channel="stable",
        )
        == "stable"
    )
    assert (
        builder.resolve_release_channel(
            "stable",
            version="2026.12.3",
            releases=releases,
            default_channel="prerelease",
        )
        == "stable"
    )
    assert (
        builder.resolve_release_channel(
            "prerelease",
            version="2026.11.26",
            releases=releases,
            default_channel="stable",
        )
        == "prerelease"
    )

    pre_site = builder.build_site(
        repo_root=PUBLIC_ROOT,
        out_dir=tmp_path / "site_prerelease",
        include_api=False,
    )
    stable_site = builder.build_site(
        repo_root=PUBLIC_ROOT,
        out_dir=tmp_path / "site_stable",
        include_api=False,
        channel="stable",
    )

    sample_pages = (
        "index.html",
        "guides/fab.html",
        "aod.html",
        "releases/index.html",
        "fonts/index.html",
    )
    for rel in sample_pages:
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

    docs_workflow = (
        PUBLIC_ROOT / ".github" / "workflows" / "docs.yml"
    ).read_text(encoding="utf-8")
    assert not re.search(r"^\s+push:", docs_workflow, re.MULTILINE)
    assert "release:" in docs_workflow
    assert "types: [published]" in docs_workflow
    assert "workflow_dispatch:" in docs_workflow
    assert "default: prerelease" in docs_workflow
    assert "--channel" in docs_workflow
    assert "github.event_name == 'release' && 'stable'" in docs_workflow


def _prepare_public_distribution_source(build_root: Path, src_pkg: Path) -> None:
    build_root.mkdir(parents=True, exist_ok=True)
    for rel in ("pyproject.toml", "README.md", "LICENSE", "NOTICE.md"):
        shutil.copy2(PUBLIC_ROOT / rel, build_root / rel)
    shutil.copytree(PUBLIC_ROOT / "licenses", build_root / "licenses")
    shutil.copytree(
        src_pkg,
        build_root / "src" / "py" / "altium_monkey",
        ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
    )


def _build_wheel_and_sdist(build_root: Path, dist_dir: Path) -> tuple[Path, Path]:
    dist_dir.mkdir(parents=True, exist_ok=True)
    if importlib.util.find_spec("hatchling") is not None:
        from hatchling import build as hatch_build  # type: ignore[import-not-found]

        prev_cwd = Path.cwd()
        try:
            os.chdir(build_root)
            wheel_name = hatch_build.build_wheel(str(dist_dir))
            sdist_name = hatch_build.build_sdist(str(dist_dir))
        finally:
            os.chdir(prev_cwd)
        return dist_dir / wheel_name, dist_dir / sdist_name

    uv_exe = shutil.which("uv")
    assert uv_exe is not None, "Neither hatchling nor uv is available to build archives"
    subprocess.run(
        [
            uv_exe,
            "build",
            "--wheel",
            "--sdist",
            "--out-dir",
            str(dist_dir),
            str(build_root),
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    wheels = sorted(dist_dir.glob("*.whl"))
    sdists = sorted(dist_dir.glob("*.tar.gz"))
    assert len(wheels) == 1, wheels
    assert len(sdists) == 1, sdists
    return wheels[0], sdists[0]


def test_public_distribution_ships_all_required_license_files(tmp_path: Path) -> None:
    required_licenses = (
        "LICENSE",
        "NOTICE.md",
        "licenses/freetype/FTL.TXT",
        "licenses/arimo/OFL.txt",
        "licenses/tinos/OFL.txt",
        "licenses/cousine/OFL.txt",
    )
    pyproject = tomllib.loads(
        (PUBLIC_ROOT / "pyproject.toml").read_text(encoding="utf-8")
    )
    declared_license_files = pyproject["project"]["license-files"]
    sdist_includes = pyproject["tool"]["hatch"]["build"]["targets"]["sdist"]["include"]

    for rel in required_licenses:
        assert rel in declared_license_files, f"missing from license-files: {rel}"
        assert rel in sdist_includes, f"missing from sdist.include: {rel}"
        disk_path = PUBLIC_ROOT / rel
        assert disk_path.is_file() and disk_path.stat().st_size > 0, disk_path

    src_candidates = (
        PUBLIC_ROOT / "src" / "py" / "altium_monkey",
        PUBLIC_ROOT.parent / "src" / "py" / "altium_monkey",
    )
    src_pkg = next((cand for cand in src_candidates if cand.is_dir()), None)

    can_build = src_pkg is not None and (
        importlib.util.find_spec("hatchling") is not None
        or shutil.which("uv") is not None
    )
    if can_build and src_pkg is not None:
        build_root = tmp_path / "pkg_build"
        dist_dir = tmp_path / "dist"
        _prepare_public_distribution_source(build_root, src_pkg)
        wheel_path, sdist_path = _build_wheel_and_sdist(build_root, dist_dir)

        validator = _load_tool("validate_wheel")
        wheel_licenses = validator.verify_wheel_licenses(wheel_path)
        for rel in required_licenses:
            assert any(
                member.endswith(f".dist-info/licenses/{rel}")
                for member in wheel_licenses
            ), (rel, wheel_licenses)

        with zipfile.ZipFile(wheel_path) as zf:
            wheel_names = set(zf.namelist())
            for rel in required_licenses:
                matched = [
                    name
                    for name in wheel_names
                    if name.endswith(f".dist-info/licenses/{rel}")
                ]
                assert matched, f"{rel} missing from wheel"
                assert zf.read(matched[0]) == (PUBLIC_ROOT / rel).read_bytes()

        with tarfile.open(sdist_path, "r:gz") as tf:
            sdist_names = set(tf.getnames())
            for rel in required_licenses:
                matched = [
                    name for name in sdist_names if name.endswith(f"/{rel}")
                ]
                assert matched, f"{rel} missing from sdist"
                extracted = tf.extractfile(matched[0])
                assert extracted is not None
                assert extracted.read() == (PUBLIC_ROOT / rel).read_bytes()
    else:
        dist = importlib.metadata.distribution("altium-monkey")
        installed_files = {
            item.as_posix() for item in (dist.files or ())
        }
        for rel in required_licenses:
            assert any(
                path.endswith(f".dist-info/licenses/{rel}")
                for path in installed_files
            ), (rel, sorted(installed_files))
