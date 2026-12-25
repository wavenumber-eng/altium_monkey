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
    assert len(entries) >= 52
    assert versions[0] == "2026.12.25"
    assert versions[1] == "2026.11.26"
    assert versions[2] == "2026.9.22"
    assert versions[-1] == "2026.4.15"
    assert versions.index("2026.9.13.post1") < versions.index("2026.9.13")
    assert versions.index("2026.9.12.post2") < versions.index("2026.9.12.post1")
    assert versions.index("2026.9.12.post1") < versions.index("2026.9.12")


def test_release_notes_root_and_check() -> None:
    gen = _load_tool("generate_docs")
    entries = gen.load_release_notes(PUBLIC_ROOT / "docs" / "releases")
    root_md = gen.render_root_release_notes(entries)
    assert "Package version: `2026.12.25`" in root_md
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
        "releases/2026.12.25.html",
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
        'data-channel="stable">v2026.12.25 &middot; santy-claws<',
    ):
        assert token in home_html
    assert 'class="mk-prerelease-banner"' not in home_html
    assert '<meta name="robots" content="noindex, nofollow">' not in home_html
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
        assert by_id[feat_id].preview_svgs, (
            f"featured example {feat_id} has no preview SVGs"
        )

    mb_html = (built / "examples" / "multiboard_system_netlist_and_c0.html").read_text(
        encoding="utf-8"
    )
    assert 'id="output-previews"' in mb_html
    assert "previews/multiboard_system_netlist_and_c0/system_topology.svg" in mb_html
    assert (
        "previews/multiboard_system_netlist_and_c0/system_topology_dark.svg" in mb_html
    )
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
    search_js = (default_site / "assets" / "search-index.js").read_text(
        encoding="utf-8"
    )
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
    assert (
        'data-external-portal="true" href="../../site_rust/index.html"' in portal_odbpp
    )
    assert "virtual_layers" in portal_odbpp

    rust_blocks: list[str] = []
    for section in ("guides", "cli"):
        for page in sorted((portal_site / section).rglob("*.html")):
            if 'class="lang-rust"' in page.read_text(encoding="utf-8"):
                rust_blocks.append(page.relative_to(portal_site).as_posix())
    assert not rust_blocks, (
        f"unexpected Rust code blocks in Python/CLI docs: {rust_blocks}"
    )

    assert builder.check_internal_links(portal_site) == []

    # Verify Rust highlighter still handles char literals before lifetimes and balanced raw strings.
    from _docs_site._syntax import highlight_code

    highlighted = highlight_code(
        'let c: &\'a str = r#"a "b" c"#; let ch = \'x\';', "rust"
    )
    assert '<span class="tok-dec">&#x27;a</span>' in highlighted
    assert (
        '<span class="tok-str">r#&quot;a &quot;b&quot; c&quot;#</span>' in highlighted
    )
    assert '<span class="tok-str">&#x27;x&#x27;</span>' in highlighted

    cli_commands = (portal_site / "cli" / "commands.html").read_text(encoding="utf-8")
    assert "Native (Rust)" in cli_commands

    install_html = (portal_site / "guides" / "install.html").read_text(encoding="utf-8")
    assert "--build-info" in install_html


def test_agent_monkey_portal_link_resolves_across_depths(tmp_path: Path) -> None:
    builder = _load_tool("build_docs")

    # Enabling --agent-monkey-url adds a top-nav portal link and home card resolved per depth.
    portal_site = builder.build_site(
        repo_root=PUBLIC_ROOT,
        out_dir=tmp_path / "site_am_portal",
        include_api=False,
        agent_monkey_url="agent-monkey/index.html",
    )
    depth0 = (portal_site / "index.html").read_text(encoding="utf-8")
    assert 'data-external-portal="true" href="agent-monkey/index.html"' in depth0
    assert "Agent Monkey" in depth0

    depth1 = (portal_site / "guides" / "odbpp.html").read_text(encoding="utf-8")
    assert 'data-external-portal="true" href="../agent-monkey/index.html"' in depth1

    cmd_pages = sorted((portal_site / "cli" / "commands").glob("*.html"))
    assert cmd_pages, "expected depth-2 CLI command pages"
    depth2 = cmd_pages[0].read_text(encoding="utf-8")
    assert 'data-external-portal="true" href="../../agent-monkey/index.html"' in depth2

    assert builder.check_internal_links(portal_site) == []


def test_built_docs_site_has_no_broken_markdown_links(tmp_path: Path) -> None:
    builder = _load_tool("build_docs")
    built = builder.build_site(
        repo_root=PUBLIC_ROOT,
        out_dir=tmp_path / "site",
        include_api=True,
    )
    roots = [built]
    if (PUBLIC_ROOT / "tools" / "build_rust_docs.py").is_file():
        rust_builder = _load_tool("build_rust_docs")
        roots.append(
            rust_builder.build_rust_site(
                repo_root=PUBLIC_ROOT,
                out_dir=tmp_path / "site_rust",
            )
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
    for root in roots:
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
    assert builder.RELEASE_CHANNEL == "stable"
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
        channel="prerelease",
    )
    stable_site = builder.build_site(
        repo_root=PUBLIC_ROOT,
        out_dir=tmp_path / "site_stable",
        include_api=False,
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
        assert (
            "<code>v2026.12.25</code> &middot; <code>santy-claws</code>" in pre_html
        ), rel
        assert (
            'data-channel="prerelease">v2026.12.25 &middot; santy-claws &middot; pre-release<'
            in pre_html
        ), rel

        stable_html = (stable_site / rel).read_text(encoding="utf-8")
        assert '<meta name="robots" content="noindex, nofollow">' not in stable_html, (
            rel
        )
        assert 'class="mk-prerelease-banner"' not in stable_html, rel
        assert "Pre-release / Bleeding-edge" not in stable_html, rel
        assert "&middot; pre-release" not in stable_html, rel
        assert (
            'data-channel="stable">v2026.12.25 &middot; santy-claws<' in stable_html
        ), rel

    docs_workflow = (PUBLIC_ROOT / ".github" / "workflows" / "docs.yml").read_text(
        encoding="utf-8"
    )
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
                matched = [name for name in sdist_names if name.endswith(f"/{rel}")]
                assert matched, f"{rel} missing from sdist"
                extracted = tf.extractfile(matched[0])
                assert extracted is not None
                assert extracted.read() == (PUBLIC_ROOT / rel).read_bytes()
    else:
        dist = importlib.metadata.distribution("altium-monkey")
        installed_files = {item.as_posix() for item in (dist.files or ())}
        for rel in required_licenses:
            assert any(
                path.endswith(f".dist-info/licenses/{rel}") for path in installed_files
            ), (rel, sorted(installed_files))


def test_katex_scoped_rendering_and_prose_dollar_safety() -> None:
    _load_tool("build_docs")
    from _docs_site._markdown import render_markdown
    from _docs_site._templates import render_page

    sample_md = "\n".join(
        [
            "# Math Test",
            "",
            "Prose prices $50 to $100 and $50-$100 and escaped \\$env:PATH and `$PATH` stay plain.",
            "",
            "Inline math $Z_0 = 50\\,\\Omega$ renders cleanly.",
            "",
            "$$",
            "\\nabla \\cdot (\\varepsilon \\nabla \\phi) = 0",
            "$$",
            "",
            "| Quantity | Formula |",
            "| --- | --- |",
            "| Impedance | $\\lvert Z_c \\rvert$ |",
            "",
            "- List display math:",
            "  $$R_{\\text{open}} = \\max(120 H, 40 x)$$",
            "  trailing prose.",
        ]
    )
    rendered = render_markdown(sample_md)
    assert '<span class="mk-math-inline">$Z_0 = 50\\,\\Omega$</span>' in rendered.html
    assert '<div class="mk-math-block">' in rendered.html
    assert "$50 to $100" in rendered.html
    assert "$50-$100" in rendered.html
    assert "escaped $env:PATH" in rendered.html
    assert "<code>$PATH</code>" in rendered.html
    assert '<span class="mk-math-inline">$50' not in rendered.html
    assert '<span class="mk-math-inline">$\\lvert Z_c \\rvert$</span>' in rendered.html
    assert '$<span class="mk-math-inline">' not in rendered.html
    assert (
        '<div class="mk-math-block">$$R_{\\text{open}} = \\max(120 H, 40 x)$$</div>'
        in rendered.html
    )

    math_page = render_page(
        title="Math Test",
        version="2026.12.25",
        page_rel_path="guides/math_test.html",
        active_section="guides",
        sidebar=(),
        body_html=rendered.html,
    )
    assert "katex@0.16.11/dist/katex.min.css" in math_page
    assert "katex@0.16.11/dist/contrib/auto-render.min.js" in math_page
    assert "querySelectorAll('.mk-math-inline, .mk-math-block')" in math_page
    assert "querySelector('.mk-document')" not in math_page

    plain_page = render_page(
        title="Plain Test",
        version="2026.12.25",
        page_rel_path="guides/plain_test.html",
        active_section="guides",
        sidebar=(),
        body_html="<p>Costs $50 to $100.</p>",
    )
    assert "katex" not in plain_page


def test_impedance_solver_guide_and_drc_tapeout_docs(tmp_path: Path) -> None:
    builder = _load_tool("build_docs")
    built = builder.build_site(
        repo_root=PUBLIC_ROOT,
        out_dir=tmp_path / "site_solver",
        include_api=False,
    )
    solver_html = (built / "guides" / "impedance_solver.html").read_text(
        encoding="utf-8"
    )
    assert "katex@0.16.11/dist/katex.min.css" in solver_html
    assert 'class="mk-math-block"' in solver_html
    assert 'class="mk-math-inline"' in solver_html
    assert 'class="lang-rust"' not in solver_html
    assert '$<span class="mk-math-inline">' not in solver_html
    assert "Djordjevic-Sarkar" in solver_html
    assert "Shortley-Weller" in solver_html
    assert "querySelectorAll('.mk-math-inline, .mk-math-block')" in solver_html

    for non_math in ("guides/install.html", "guides/drc_and_pour.html"):
        non_math_html = (built / non_math).read_text(encoding="utf-8")
        assert "katex" not in non_math_html, non_math

    drc_html = (built / "guides" / "drc_and_pour.html").read_text(encoding="utf-8")
    assert "Sign-Off &amp; Tapeout Guidance" in drc_html
    assert "built-in Design Rule Checker" in drc_html
    assert "Validation &amp; Testing Scope" in drc_html
    assert "field-solver" in drc_html
    assert "altium_monkey_fab::" not in drc_html

    search_js = (built / "assets" / "search-index.js").read_text(encoding="utf-8")
    assert "guides/impedance_solver.html" in search_js
    assert "Djordjevic-Sarkar" in search_js

    css_text = (built / "assets" / "altium-monkey-docs.css").read_text(encoding="utf-8")
    assert ".mk-math-block" in css_text
    assert ".mk-math-inline .katex" in css_text

    timing_ex_html = (
        built / "examples" / "pcbdoc_xsignals_zstack_timing.html"
    ).read_text(encoding="utf-8")
    assert "katex@0.16.11/dist/katex.min.css" in timing_ex_html
    assert timing_ex_html.count('class="mk-math-block"') == 4
    assert "querySelectorAll('.mk-math-inline, .mk-math-block')" in timing_ex_html

    assert builder.check_internal_links(built) == []


def test_native_x3_impedance_cli_page_and_sidebar(tmp_path: Path) -> None:
    builder = _load_tool("build_docs")
    built = builder.build_site(
        repo_root=PUBLIC_ROOT,
        out_dir=tmp_path / "site_cli",
        include_api=False,
    )
    imp_path = built / "cli" / "commands" / "impedance.html"
    assert imp_path.is_file(), "expected generated cli/commands/impedance.html"
    assert not (built / "cli" / "commands" / "viz.html").exists()

    imp_html = imp_path.read_text(encoding="utf-8")
    for token in (
        "x3 impedance",
        "Native (x3)",
        "--stackup",
        "--net",
        "--diff-pair",
        "--point",
        "--sweep-freq",
        "../../guides/impedance_solver.html",
    ):
        assert token in imp_html, token
    assert ">acr impedance<" not in imp_html
    assert ">x3 impedance<" in imp_html
    assert 'class="lang-rust"' not in imp_html
    assert "katex" not in imp_html
    assert "Dimension to vary when" in imp_html
    assert "<code>&lt;width|gap&gt;</code>" in imp_html

    timing_html = (built / "cli" / "commands" / "timing.html").read_text(
        encoding="utf-8"
    )
    assert "Native <code>x3</code>-Only Options" in timing_html
    assert "field-solver" in timing_html
    assert "../../guides/impedance_solver.html" in timing_html

    drc_html = (built / "cli" / "commands" / "drc.html").read_text(encoding="utf-8")
    assert "Native <code>x3</code>-Only Options" in drc_html
    assert "--velocity-source" in drc_html
    assert "built-in Design Rule Checker" in drc_html

    search_js = (built / "assets" / "search-index.js").read_text(encoding="utf-8")
    assert "cli/commands/impedance.html" in search_js
    assert '"acr altium-cruncher bom docs/cli/commands/bom.md"' in search_js
    assert '"acr x3 altium-cruncher drc docs/cli/commands/drc.md"' in search_js

    assert builder.check_internal_links(built) == []


def test_zstack_timing_guide_and_superscript_citations(tmp_path: Path) -> None:
    builder = _load_tool("build_docs")
    from _docs_site._markdown import render_inline

    # Single, comma-separated, in-bracket range, and adjacent range citations.
    assert (
        render_inline("See [[1](#ref-1)].")
        == 'See <sup class="mk-cite">[<a href="#ref-1">1</a>]</sup>.'
    )
    assert (
        render_inline("See [[1](#ref-1), [2](#ref-2)].")
        == 'See <sup class="mk-cite">[<a href="#ref-1">1</a>, <a href="#ref-2">2</a>]</sup>.'
    )
    assert (
        render_inline("See [[1](#ref-1)\u2013[3](#ref-3)].")
        == 'See <sup class="mk-cite">[<a href="#ref-1">1</a>\u2013<a href="#ref-3">3</a>]</sup>.'
    )
    assert (
        render_inline("See [[1](#ref-1) \u2013 [3](#ref-3)].")
        == 'See <sup class="mk-cite">[<a href="#ref-1">1</a> \u2013 <a href="#ref-3">3</a>]</sup>.'
    )
    assert (
        render_inline("See [[1](#ref-1)]\u2013[[3](#ref-3)].")
        == 'See <sup class="mk-cite">[<a href="#ref-1">1</a>]\u2013[<a href="#ref-3">3</a>]</sup>.'
    )
    # Inline code and normal links remain untouched.
    code_out = render_inline("Literal `[[1](#ref-1)]` stays code.")
    assert "<code>[[1](#ref-1)]</code>" in code_out
    assert "mk-cite" not in code_out
    normal_link = render_inline("[docs](https://example.com)")
    assert '<a href="https://example.com">docs</a>' in normal_link
    assert "mk-cite" not in normal_link

    built = builder.build_site(
        repo_root=PUBLIC_ROOT,
        out_dir=tmp_path / "site_zstack",
        include_api=False,
    )
    zstack_html = (built / "guides" / "zstack_timing.html").read_text(encoding="utf-8")
    solver_html = (built / "guides" / "impedance_solver.html").read_text(
        encoding="utf-8"
    )
    timing_ex_html = (
        built / "examples" / "pcbdoc_xsignals_zstack_timing.html"
    ).read_text(encoding="utf-8")

    # KaTeX, paired Light/Dark SVGs, superscript citations, and 14 reference targets.
    assert "katex@0.16.11/dist/katex.min.css" in zstack_html
    assert 'class="mk-math-block"' in zstack_html
    assert 'class="mk-math-inline"' in zstack_html
    assert '$<span class="mk-math-inline">' not in zstack_html
    assert 'class="lang-rust"' not in zstack_html
    assert '<sup class="mk-cite">' in zstack_html
    assert '<sup class="mk-cite">' in solver_html
    assert '<sup class="mk-cite">' in timing_ex_html
    assert re.search(r"<a\b[^>]*>\[", zstack_html) is None
    assert re.search(r"<a\b[^>]*>\[", solver_html) is None
    assert re.search(r"<a\b[^>]*>\[", timing_ex_html) is None
    assert "../guides/zstack_timing.html" in timing_ex_html

    # Desktop TOC must contain no raw LaTeX dollar delimiters.
    toc_match = re.search(r'<aside class="mk-toc">.*?</aside>', zstack_html, re.DOTALL)
    assert toc_match is not None
    assert "$" not in toc_match.group(0)

    # Four-tier velocity precedence must remain a single uninterrupted <ol>.
    tier_section = zstack_html.split(
        'id="four-tier-velocity-resolution-precedence"', 1
    )[1].split('id="closed-form-analytic-equations-tier-3"', 1)[0]
    assert tier_section.count("</ol><ol>") == 0
    assert "<strong>Tier 1" in tier_section and "<strong>Tier 4" in tier_section
    assert tier_section.find("<strong>Tier 2") < tier_section.find("<strong>Tier 3")
    assert "</ol>" not in tier_section.split("<strong>Tier 2", 1)[1].split(
        "<strong>Tier 3", 1
    )[0].replace("</ol>", "", 1)

    for stem in (
        "planar_er_eff_curves",
        "zstack_via_geometry",
        "via_stub_resonance",
        "xsignal_topology_and_modes",
    ):
        assert f"assets/images/zstack_timing/{stem}.svg" in zstack_html
        assert f"assets/images/zstack_timing/{stem}_dark.svg" in zstack_html
        assert (
            builder._svg_ink_mode(
                PUBLIC_ROOT / "assets" / "images" / "zstack_timing" / f"{stem}.svg"
            )
            == "color"
        )
        assert (
            builder._svg_ink_mode(
                PUBLIC_ROOT / "assets" / "images" / "zstack_timing" / f"{stem}_dark.svg"
            )
            == "color"
        )
    assert zstack_html.count('class="mk-svg-frame"') == 4

    for ref_num in range(1, 15):
        assert f'<p id="ref-{ref_num}">' in zstack_html

    search_js = (built / "assets" / "search-index.js").read_text(encoding="utf-8")
    assert "guides/zstack_timing.html" in search_js

    css_text = (built / "assets" / "altium-monkey-docs.css").read_text(encoding="utf-8")
    for token in (
        "--mk-cite: var(--mk-info);",
        ".mk-document sup.mk-cite",
        '.mk-document p[id^="ref-"]',
        "scroll-margin-top: 4.75rem;",
        "margin-left: calc(-0.6rem - 3px);",
    ):
        assert token in css_text, token

    assert builder.check_internal_links(built) == []
