# Installation & Packages

`altium-monkey` and `altium-cruncher` are distributed from the same public
GitHub repository as **two separate PyPI wheels** so library consumers keep a
lean dependency footprint while CLI users get turnkey command-line workflows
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
  (`x86_64` and `aarch64`, `manylinux_2_35`), governed by the required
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

In addition to the Python `altium-cruncher` wheel (`acr`, `altium-cruncher`, `ad`), a standalone
native Rust CLI archive (`x3` / `x3.exe`) is built for **Windows (`windows-x64`)** and
**macOS (`macos-arm64`)** with **zero Python runtime required**. It shares the same command flags,
JSONC config files (`fab.jsonc`, `vdoc.jsonc`, `pcb-layer-step.jsonc`, `board-3d.jsonc`, `mate.a0.jsonc`), and
`CruncherUI` terminal formatting (progress/diagnostics on `stderr`, machine-readable JSON on
`stdout`).

### Verify Archive Checksum & Build Provenance

Every native release archive ships with a sibling `.sha256` checksum file and a `licenses/`
directory containing complete third-party notices for every compiled Rust crate:

```powershell
# Windows (PowerShell): verify SHA-256 against the sibling .sha256 file
Get-FileHash .\altium-cruncher-<version>-windows-x64-<commit>-<hash>.zip -Algorithm SHA256
Get-Content  .\altium-cruncher-<version>-windows-x64-<commit>-<hash>.zip.sha256

# Inspect embedded version, commit, target triple, and lockfile provenance
.\x3.exe --version
.\x3.exe --build-info
```

```bash
# macOS (arm64): verify SHA-256 and inspect provenance
shasum -a 256 -c altium-cruncher-<version>-macos-arm64-<commit>-<hash>.zip.sha256
./x3 --version
./x3 --build-info
```

Check the **Runtime** column in the [Full Command Reference](cli/commands.md) to see which
commands are already available in both `Python (acr)` and the native binary.

## Next Steps

- [Overview & Domain Map](index.md) — understand the domain layout and API tiers
- [Core API Patterns](api_patterns/index.md) — low-level data access vs. high-level workflows
- [CLI Quick Start & Configuration](cli/index.md) — get started with `acr`, `fab.jsonc`, and `pcb.svg.jsonc`
