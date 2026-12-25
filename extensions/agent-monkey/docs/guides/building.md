# Building from Source & Toolchain Setup

This guide covers everything required to build, test, package, and release Agent
Monkey from source on Windows x64.

If you only want to install and use Agent Monkey in Altium Designer, download a
**prebuilt GitHub Release zip** and follow
[Install & Client Setup](install.md) — no SDK, compiler, or runtime installation
is required for prebuilt releases.

## Prebuilt Release Zip vs. Git Clone

Agent Monkey can be obtained in two ways, and they use different install commands:

| Source | Contains `dist\`? | Install Command | Extra Toolchains Needed |
| --- | --- | --- | --- |
| **GitHub Release zip** (`agent-monkey-<version>.zip` or per-runtime zip) | Yes — prebuilt packages for `.NET 6`, `.NET 8`, and `.NET 10` Altium with a standalone NativeAOT bridge, plus bundled `tools\x3\` (`x3.exe`, `/MT geometer.exe`, `licenses/`) installed to `%LOCALAPPDATA%\AgentMonkey\bin\` | `.\install.ps1` | None (only Windows x64 + Altium Designer 24.10.1+) |
| **Public git clone** (source checkout) | No — `dist\` is omitted from public git history | `.\install.ps1 -FromSource` | `.NET 10 SDK` + `Node.js 20+` (+ MSVC C++ Build Tools for NativeAOT bridge) |

> **Note:** Running plain `.\install.ps1` inside a public git clone without a
> populated `dist\` folder skips every Altium installation with a message that
> `dist\<runtime>` is missing. Use `.\install.ps1 -FromSource` when installing
> directly from a source checkout, or run `.\scripts\build\update-dist.ps1` if
> you have all three pinned Altium build hosts installed.

## Prerequisites Matrix

The toolchains you need depend on which workflow you are running:

| Tool / Component | (a) Host-Free Build, Unit & Docs Tests (`check.ps1`) | (b) Single-Host `-FromSource` / `package.ps1` | (c) NativeAOT `dist\` & Release Packaging (`update-dist.ps1`, `package-release.ps1`) | (d) Host Integration Tests (`tools/host-runner`) |
| --- | --- | --- | --- | --- |
| **Windows x64 + Windows PowerShell 5.1** (`powershell.exe`) | Required | Required | Required | Required |
| **`.NET 10 SDK`** (`10.0.100+` per `global.json`, rolls forward to newer majors) | Required | Required | Required | Required (to build/package) |
| **`.NET 8 Runtime` (or `.NET 8 SDK`)** | Required (`AgentMonkey.Core.Tests` targets `net8.0`) | Not required | Not required | Only if running `check.ps1` |
| **Node.js 20+ with `npm`** (CI uses Node 24) | Required (`contracts/` TypeSpec + `build-docs.mjs`) | **Required** (`package.ps1` runs `build-docs.mjs` to bundle offline HTML docs) | **Required** | Required (via packaging) |
| **Visual Studio Build Tools — Desktop development with C++** (`Microsoft.VisualStudio.Component.VC.Tools.x86.x64` or `$env:CppLinker`) | Not required | Optional (falls back with warning to framework-dependent bridge) | **Required** (fails without MSVC) | Optional (unless testing NativeAOT bridge) |
| **Altium Designer 24.10.1+** | Not required | Any 1 supported installation | **All 3 pinned build hosts** (`24.10.1`, `26.1.1`, `26.12.2`) | 1+ supported installation |
| **`git`** | Required (`tests/installer.tests.ps1` + `check-copy-out.ps1`) | Optional (records commit in build metadata if present) | Recommended (build metadata & dirty-tree check) | Optional |
| **`uv` + Python 3.12–3.14** (`>=3.12,<3.15`) | Not required | Not required | Not required | Required |

### Toolchain Details & Notes

- **Windows PowerShell 5.1 (`powershell.exe`):** All scripts run under stock
  Windows PowerShell 5.1. `tests\installer.tests.ps1` uses **zero external
  PowerShell modules** — Pester is not required (one build-metadata test case
  invokes `git`).
- **`.NET 10 SDK` + `.NET 8 Runtime`:** `global.json` pins SDK `10.0.100` with
  `rollForward: latestMajor`. When compiling multi-TFM projects
  (`net6.0`, `net8.0`, `net10.0`), NuGet automatically downloads the `net6.0`
  and `net8.0` targeting packs — you do **not** need `.NET 6` or `.NET 8` SDKs
  just to compile. However, executing `dotnet test` on
  `tests\AgentMonkey.Core.Tests\AgentMonkey.Core.Tests.csproj` requires the
  **`.NET 8` runtime** (or `.NET 8` SDK) on the machine because the test host
  targets `net8.0` (matching CI, which installs both `8.0.x` and `10.0.x`).
- **Node.js 20+ (`node` & `npm`):** Required for **every** `-FromSource`
  install and `package.ps1` build because `scripts\extension-hooks.ps1` invokes
  `node docs\scripts\build-docs.mjs --out <pkg>\docs` to bundle the offline
  HTML documentation site inside each extension package. The docs builder uses
  only Node.js built-ins and requires **zero npm packages**. `npm ci` is only
  needed inside `contracts\` when regenerating or checking TypeSpec outputs.
- **Visual Studio C++ Build Tools (NativeAOT bridge):**
  `scripts\extension-hooks.ps1` probes Visual Studio via `vswhere.exe` for
  `Microsoft.VisualStudio.Component.VC.Tools.x86.x64` (or checks
  `$env:CppLinker`).
  - When MSVC is available, `agent-monkey-bridge.exe` is published as a
    standalone `net10.0` `win-x64` NativeAOT binary (`PublishAot=true`) with
    zero runtime prerequisites on end-user machines.
  - When MSVC is **absent**, `install.ps1 -FromSource` and standalone
    `package.ps1` output a warning and **fall back** to a framework-dependent
    bridge (`agent-monkey-bridge.exe` + `.dll` + `.runtimeconfig.json` +
    `.deps.json`).
  - By contrast, `update-dist.ps1` (any package targeting `dist\`),
    `package-release.ps1`, and builds with
    `$env:AGENT_MONKEY_REQUIRE_NATIVE_AOT = '1'` **fail** if MSVC is
    missing or if a framework-dependent `agent-monkey-bridge.dll` is present.
- **Altium Designer discovery & `-AltiumRoot`:** `AltiumExtension.psm1`
  auto-discovers Altium installations from `%ProgramFiles%\Altium\*` and
  `HKLM:\SOFTWARE\Altium\Builds` (`ProgramsInstallPath`), reading each host's
  `.NET` runtime from `X2.runtimeconfig.json`. Pass `-AltiumRoot "<path>"` to
  target a specific installation. Direct `dotnet build` of `ad-agent-monkey`
  requires both `-f <net6.0-windows|net8.0-windows|net10.0-windows>` and
  `-p:AltiumRoot="<path>"`. Single-host `-FromSource` and `package.ps1` only
  need one installed Altium host; `update-dist.ps1` requires all three pinned
  build hosts (`24.10.1`, `26.1.1`, `26.12.2`, plain or Develop edition).
  Altium Designer `24.0`–`24.7` and `23.x` run `.NET Framework 4.8` and are
  automatically skipped by `install.ps1`; **`24.10.1+`** is the minimum
  supported `.NET 6` floor.
- **NuGet & npm feeds:** `NuGet.config` clears machine-level feeds and uses
  `https://api.nuget.org/v3/index.json` exclusively. `Directory.Build.props`
  enables deterministic builds (`Deterministic=true`, `PathMap`) and package
  lockfiles (`RestorePackagesWithLockFile=true`). During `PublishAot=true`, the
  bridge project redirects its RID-specific lockfile into `artifacts\obj\` so
  committed `packages.lock.json` files are never dirtied. `contracts\` uses
  `npm ci --no-audit --no-fund` against `contracts\package-lock.json`.

## Complete Command Reference

All commands below assume your working directory is the Agent Monkey root
folder.

### Host-Free Checks

```powershell
# Full host-free check suite: contracts check, docs check, multi-TFM Core + bridge build,
# Core xUnit tests (net8.0), and installer tests (no Altium needed)
powershell -ExecutionPolicy Bypass -File .\scripts\build\check.ps1

# Skip automatic `npm ci` in contracts/ when node_modules is already installed
powershell -ExecutionPolicy Bypass -File .\scripts\build\check.ps1 -SkipNpmInstall

# Run the standalone installer test suite directly (zero external PowerShell modules; no Pester)
powershell -NoProfile -ExecutionPolicy Bypass -File .\tests\installer.tests.ps1
```

### Direct `dotnet build` & `dotnet test`

```powershell
# Host-free Core (net6.0, net8.0) and bridge (net6.0, net8.0, net10.0)
dotnet build .\src\AgentMonkey.Core\AgentMonkey.Core.csproj -c Release
dotnet build .\src\agent-monkey-bridge\agent-monkey-bridge.csproj -c Release

# Host-free unit tests (targets net8.0 — requires .NET 8 Runtime/SDK)
dotnet test .\tests\AgentMonkey.Core.Tests\AgentMonkey.Core.Tests.csproj -c Release

# Build the Altium module directly (must match the target Altium's .NET runtime!)
#   Altium 24.10.1–25.x  -> -f net6.0-windows
#   Altium 26.1.1–26.11  -> -f net8.0-windows
#   Altium 26.12.2+      -> -f net10.0-windows
dotnet build .\src\ad-agent-monkey\ad-agent-monkey.csproj -c Release `
  -f net10.0-windows `
  -p:AltiumRoot="C:\Program Files\Altium\<install-folder>"
```

### TypeSpec Contracts (`contracts/`)

```powershell
Push-Location .\contracts
npm ci --no-audit --no-fund   # install TypeSpec compiler & emitters
npm run generate              # regenerate JSON Schemas, OpenAPI, tools.json, C# ops
npm run check                 # verify generated files are up to date
Pop-Location
```

Never hand-edit generated files under `contracts\generated\`,
`src\AgentMonkey.Core\Schemas\`, or `src\AgentMonkey.Core\Generated\`.

### Offline HTML Documentation (`docs/scripts/build-docs.mjs`)

Requires Node.js 20+ only (no `npm install` needed):

```powershell
# Verify all guides, tool cards, links, anchors, assets, and path checks
node .\docs\scripts\build-docs.mjs --check

# Build static HTML site to a custom directory
node .\docs\scripts\build-docs.mjs --out .\artifacts\docs

# Build and serve locally for interactive preview (default port 8779)
node .\docs\scripts\build-docs.mjs --serve --port 8779
```

### Copy-Out Self-Containment Check

Verifies that a plain copy of the folder outside any git repository builds,
passes all checks, and leaks zero local checkout paths into built outputs:

```powershell
# Host-free copy-out check (skips Altium packaging, matches CI)
powershell -ExecutionPolicy Bypass -File .\scripts\build\check-copy-out.ps1 -SkipAltium

# Full copy-out check including packaging against a detected Altium installation
powershell -ExecutionPolicy Bypass -File .\scripts\build\check-copy-out.ps1
```

### Packaging, `dist/`, and Release Zips

```powershell
# Build and stage a package against one Altium installation
powershell -ExecutionPolicy Bypass -File .\scripts\build\package.ps1 `
  -AltiumRoot "C:\Program Files\Altium\<install-folder>" `
  -Configuration Release

# Optional: force NativeAOT failure instead of framework-dependent fallback
$env:AGENT_MONKEY_REQUIRE_NATIVE_AOT = '1'
powershell -ExecutionPolicy Bypass -File .\scripts\build\package.ps1 `
  -AltiumRoot "C:\Program Files\Altium\<install-folder>"

# Build from source and install directly into local Altium profile(s)
powershell -ExecutionPolicy Bypass -File .\install.ps1 -FromSource
powershell -ExecutionPolicy Bypass -File .\install.ps1 -FromSource -AltiumRoot "C:\Program Files\Altium\<install-folder>"

# Rebuild all prebuilt dist/<runtime>/ packages (shipped in GitHub Release zips; requires MSVC + pinned Altium 24.10.1, 26.1.1, 26.12.2)
powershell -ExecutionPolicy Bypass -File .\scripts\build\update-dist.ps1

# Build and sign end-user release zip bundles (combined + per-runtime) and SHA256SUMS.txt.
# Pass -X3Zip <path> (or -X3Dir <dir>) to bundle x3.exe + /MT geometer.exe + licenses under tools\x3\.
# Pass -Sign with -SigningScript <path> (or $env:WINDOWS_SIGNING_SCRIPT) to Authenticode-sign.
powershell -ExecutionPolicy Bypass -File .\scripts\build\package-release.ps1 `
  -OutputDirectory .\artifacts\release `
  -ReleaseRef v<version> `
  -X3Zip "C:\path\to\x3-<version>-windows-x64.zip" `
  -Sign -SigningScript "C:\path\to\sign.ps1"

# Dry-run unsigned release zip packaging with uncommitted working-tree edits or without dist check
powershell -ExecutionPolicy Bypass -File .\scripts\build\package-release.ps1 -AllowDirty -SkipDistCheck
```

When `-Sign` is enabled, `package-release.ps1` extracts `-X3Zip` into `tools\x3\`
first, runs `<signer> -SkipSigned -Jobs 6` across every staged `.dll`, `.exe`,
`.ps1`, and `.psm1` file (including `tools\x3\x3.exe` and
`tools\x3\geometer.exe`), and verifies `Get-AuthenticodeSignature` reports
`Status == Valid` with an RFC 3161 timestamp before creating the zip archives.
Passing a pre-signed `x3` zip keeps its `native-build-receipt.json` hashes
matching (because `-SkipSigned` leaves already-signed binaries untouched).

### Host Integration Tests (`tools/host-runner`)

Requires `uv` and Python 3.12–3.14, with all Altium Designer instances closed:

```powershell
Push-Location .\tools\host-runner
uv run --no-project python -m agent_monkey_host smoke --altium-root "C:\Program Files\Altium\<install-folder>"
uv run --no-project python -m agent_monkey_host read-tools --altium-root "C:\Program Files\Altium\<install-folder>"
uv run --no-project python -m agent_monkey_host mcp --altium-root "C:\Program Files\Altium\<install-folder>"
Pop-Location
```

## Troubleshooting

### `dotnet test` fails: missing `.NET 8` runtime (`Microsoft.NETCore.App 8.0.x`)

`AgentMonkey.Core.Tests` targets `net8.0`. Having only the `.NET 10 SDK`
installed is enough to *compile* multi-TFM projects, but `testhost` needs a
`.NET 8` runtime to execute tests. Install the **`.NET 8.0` Runtime (x64)** or
**`.NET 8.0` SDK** alongside the `.NET 10` SDK and re-run `check.ps1`.

### Missing Visual Studio C++ Build Tools (NativeAOT fallback or error)

- During `install.ps1 -FromSource` or standalone `package.ps1`, a missing MSVC
  toolchain prints a warning and falls back to a framework-dependent
  `agent-monkey-bridge.exe` (which requires a matching `.NET` runtime on the
  host).
- During `update-dist.ps1`, `package-release.ps1`, or when
  `$env:AGENT_MONKEY_REQUIRE_NATIVE_AOT = '1'`, packaging fails explicitly.
- **Fix:** Install **Visual Studio Build Tools** with the **Desktop development
  with C++** workload (`Microsoft.VisualStudio.Component.VC.Tools.x86.x64`), or
  point `$env:CppLinker` at your MSVC `link.exe`. (Do not rely on `link.exe` on
  `PATH`, which often resolves to GNU coreutils `link.exe`.)

### `install.ps1` skips every host because `dist\<runtime>` is missing

Public git clones do not ship prebuilt binaries under `dist\`. Either:
- Run `.\install.ps1 -FromSource` to compile and install against your local
  Altium installation(s), or
- Download a prebuilt release zip (`agent-monkey-<version>.zip`) and run
  `.\install.ps1` from the extracted release folder.

### `Altium assemblies not found` or assembly load/compile errors on `dotnet build`

- Pass `-p:AltiumRoot="C:\Program Files\Altium\<folder>"` pointing to an
  installation containing `System\Altium.Dxp.Classes.dll`.
- Always pass `-f` matching that Altium installation's runtime in
  `X2.runtimeconfig.json` (`net6.0-windows`, `net8.0-windows`, or
  `net10.0-windows`). A `.NET 10` Altium's assemblies cannot compile against
  `-f net6.0-windows` or `-f net8.0-windows`.

### Locked `X2.exe` or `agent-monkey-bridge.exe` during install

- Close every running **Altium Designer (`X2.exe`)** instance before running
  `install.ps1` or `uninstall.ps1`; Altium locks its loaded extension DLLs and
  overwrites `ExtensionsRegistry.xml` on shutdown.
- If an AI client holds `%LOCALAPPDATA%\AgentMonkey\bin\agent-monkey-bridge.exe`
  open, `install.ps1` attempts to rename the running file aside to `.old`. If
  the copy still warns, close the AI client(s) using the bridge and re-run
  `install.ps1`.

### Host skipped: missing `ExtensionsRegistry.xml`

Altium creates its profile directory and `Extensions\ExtensionsRegistry.xml`
under `%ProgramData%\Altium\<profile>\` the **first time that installation is
launched**. Start that Altium Designer version once, let it finish loading,
close it completely, and re-run `.\install.ps1` (or `.\install.ps1 -FromSource`).
