# Installation & Packages

`altium-monkey` and `altium-cruncher` are distributed from the same public
GitHub repository as **two separate PyPI wheels** so library consumers keep a
lean dependency footprint while CLI users get ready-to-run command-line workflows
without separate-repository version churn:

| Package | PyPI Name | Purpose | Recommended Install |
| --- | --- | --- | --- |
| **Core Python library** | `altium-monkey` | Programmatic reading, authoring, compilation, Paint IR, and `FabView` fabrication outputs | `pip install altium-monkey` or `uv add altium-monkey` |
| **Companion CLI** | `altium-cruncher` | Cross-platform command-line tools (`acr`, `altium-cruncher`, `ad`) built directly on `altium-monkey` | `uv tool install altium-cruncher` |

## Supported Python Versions & Platforms

- **Python:** Normal GIL-enabled CPython **3.12, 3.13, and 3.14**
  (`requires-python = ">=3.12,<3.15"`) for **both** `altium-monkey` and
  `altium-cruncher`. Free-threaded Python builds are not part of the current
  support contract.
- **Operating systems:** Windows (`amd64`), macOS (`arm64`), and Linux
  (`x86_64` and `aarch64`, `manylinux_2_35`), matching the required
  `wn-geometer` geometry dependency.
- **Desktop Altium commands:** Most library APIs and CLI commands run
  cross-platform without Altium Designer installed. Only desktop automation
  commands (`acr launch` / `ad`, `acr outjob`, `acr installs`, `acr profiles`,
  and `prj.outjob().run(...)`) require Altium Designer on Windows.

## Install `altium-monkey` (Python Library)

With `pip`:

```powershell
pip install altium-monkey
```

With [uv](https://docs.astral.sh/uv/) in a Python project:

```powershell
uv add altium-monkey
```

### Optional Extras

Install the `examples` extra when running examples that synthesize new 3D STEP
models with CadQuery:

```powershell
pip install "altium-monkey[examples]"
# or with uv
uv run --extra examples python examples/pcbdoc_add_free_3d_step/pcbdoc_add_free_3d_step.py
```

STEP bounds inspection on existing boards and footprints uses the core
`wn-geometer` dependency and does **not** require the `examples` extra.

## Install `altium-cruncher` (CLI: `acr` / `altium-cruncher` / `ad`)

### 1. Install `uv` (recommended)

On Windows (PowerShell):

```powershell
powershell -ExecutionPolicy Bypass -c "irm https://astral.sh/uv/install.ps1 | iex"
```

On macOS or Linux:

```bash
curl -LsSf https://astral.sh/uv/install.sh | sh
```

Restart your terminal after installing `uv`.

### 2. Install `altium-cruncher`

```powershell
uv tool install altium-cruncher
uv tool update-shell
acr version
acr --help
```

Alternatively, install into an existing virtual environment with `pip`:

```powershell
pip install altium-cruncher
acr version
```

Installing `altium-cruncher` installs three console entry points:

- `acr` — short primary CLI alias (`acr fab`, `acr pcb-svg`, `acr bom`, ...)
- `altium-cruncher` — full CLI name (identical to `acr`)
- `ad` — quick shortcut for `acr launch` (Windows Altium Designer launcher)

### 3. Update Or Uninstall

```powershell
uv tool upgrade altium-cruncher
uv tool uninstall altium-cruncher
```

## Install From Git (Bleeding Edge, Release Tag, Or Commit)

Both packages live in the same public GitHub repository
(`https://github.com/wavenumber-eng/altium_monkey`): `altium-monkey` at the
repository root and `altium-cruncher` under `apps/altium_cruncher`.

### When to Use PyPI / Release Tags vs. `main`

| Channel | Source | Use When | Trade-Offs |
| --- | --- | --- | --- |
| **PyPI release (recommended)** | `pip install altium-monkey` / `uv tool install altium-cruncher` | Production automation, team environments, CI pipelines, and repeatable scripts | Versioned, immutable wheels with published release notes; waits for the next release cut |
| **Pinned release tag** | `git+https://...@v2026.11.26` | Auditing a release from source or matching a tagged release outside PyPI | Same stability as PyPI, requires `git` |
| **Bleeding edge (`main`)** | `git+https://...@main` | Testing an unreleased fix or verifying a pre-release feature before the next PyPI cut | Receives fixes ahead of PyPI; may move between runs unless you pin a commit SHA |
| **Pinned commit SHA** | `git+https://...@<commit-sha>` | Temporarily adopting a specific fix from `main` inside CI or a team project | Reproducible while waiting for the next PyPI release |

For day-to-day work and CI, prefer **PyPI releases** (or a **pinned release
tag**). Switch to **`main`** (or a **pinned commit SHA** on `main`) when you
need an unreleased fix immediately or want to test a change before the next
release is published.

### Bleeding Edge (`main` Branch)

When testing unreleased `altium-cruncher` changes on `main`, include
`--with` so `uv` also pulls the matching `altium-monkey` commit instead of an
older PyPI release:

```powershell
# Install bleeding-edge altium-cruncher (acr) + matching altium-monkey from main
uv tool install --force `
  --with "altium-monkey @ git+https://github.com/wavenumber-eng/altium_monkey.git@main" `
  "altium-cruncher @ git+https://github.com/wavenumber-eng/altium_monkey.git@main#subdirectory=apps/altium_cruncher"
```

Or with `pip` into an active virtual environment:

```powershell
pip install ^
  "git+https://github.com/wavenumber-eng/altium_monkey.git@main" ^
  "git+https://github.com/wavenumber-eng/altium_monkey.git@main#subdirectory=apps/altium_cruncher"
```

### Pinned Release Tag (e.g. `v2026.11.26`)

```powershell
# Install a specific release tag with uv tool
uv tool install --force `
  --with "altium-monkey @ git+https://github.com/wavenumber-eng/altium_monkey.git@v2026.11.26" `
  "altium-cruncher @ git+https://github.com/wavenumber-eng/altium_monkey.git@v2026.11.26#subdirectory=apps/altium_cruncher"

# Or install only the altium-monkey Python library from a tag
pip install "git+https://github.com/wavenumber-eng/altium_monkey.git@v2026.11.26"
```

### Pinned Commit SHA

Replace `<commit-sha>` with any full or abbreviated commit hash:

```powershell
uv tool install --force `
  --with "altium-monkey @ git+https://github.com/wavenumber-eng/altium_monkey.git@<commit-sha>" `
  "altium-cruncher @ git+https://github.com/wavenumber-eng/altium_monkey.git@<commit-sha>#subdirectory=apps/altium_cruncher"
```

## Standalone Native CLI (`x3`)

In addition to the cross-platform Python `altium-cruncher` wheel (`acr`, `altium-cruncher`, `ad`),
the standalone native Rust CLI (`x3.exe` + statically linked `/MT` `geometer.exe`) is distributed
for **Windows (`windows-x64`)** inside `tools\x3\` of the prebuilt
**[Agent Monkey](https://wavenumber-eng.github.io/altium_monkey/agent-monkey/)** release `.zip`
(and as a standalone `x3` release `.zip`) with **zero Python runtime required**. Running Agent
Monkey's `install.ps1` copies `x3.exe`, `geometer.exe`, and `licenses\` into
`%LOCALAPPDATA%\AgentMonkey\bin\` automatically — or you can copy `tools\x3\` out of the zip to
use `x3` standalone on any Windows x64 machine. It closely mirrors `acr` command flags, JSONC config files
(`fab.jsonc`, `vdoc.jsonc`, `pcb-layer-step.jsonc`, `board-3d.jsonc`, `mate.a0.jsonc`), and
`CruncherUI` terminal formatting (progress/diagnostics on `stderr`, machine-readable JSON on
`stdout`), and adds native-only `x3 impedance`, `x3 inspect mba`, and `--velocity-source field-solver`
on `timing` and `drc`.

### What Is Bundled & Checksum Verification

Every Windows native release archive ships with a sibling `.sha256` checksum file and contains:

- `x3.exe` — standalone native CLI executable
- `geometer.exe` — statically linked (`/MT`) companion geometry engine powering `step`, `glb`, `pcb-layer-step`, and `pcb-svg --preset toon`
- `native-build-receipt.json` — embedded version, commit, and artifact SHA-256 receipt
- `licenses/` — complete third-party notices for all compiled Rust crates and Geometer/OCCT (LGPL-2.1)

```powershell
# Windows (PowerShell): verify SHA-256 against the sibling .sha256 file
Get-FileHash .\x3-<version>-windows-x64-<commit>-<hash>.zip -Algorithm SHA256
Get-Content  .\x3-<version>-windows-x64-<commit>-<hash>.zip.sha256

# Inspect embedded version, commit, target triple, and build metadata
.\x3.exe --version
.\x3.exe --build-info
```

For full `x3` command usage, root flags, impedance examples, and Agent Monkey integration, see the
**[Agent Monkey `x3` Companion CLI Guide](https://wavenumber-eng.github.io/altium_monkey/agent-monkey/guides/x3-cli.html)**.
Check the **Runtime** column in the [Full Command Reference](cli/commands.md) to see which
commands are available in `Python (acr)`, `Native (x3)`, or both.

## Next Steps

- [Overview & Domain Map](index.md) — understand the domain layout and API tiers
- [Core API Patterns](api_patterns/index.md) — low-level data access vs. high-level workflows
- [CLI Quick Start & Configuration](cli/index.md) — get started with `acr`, `fab.jsonc`, and `pcb.svg.jsonc`
