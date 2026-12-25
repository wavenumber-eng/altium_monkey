<#
.SYNOPSIS
Runs every Agent Monkey gate that needs no Altium installation.

.DESCRIPTION
1. Contracts: TypeSpec outputs, the tool list and the C# operation list are current.
2. The documentation build is current.
3. Host-free C# tests.
4. Installer tests.
It never installs SDKs or edits PATH. Whether dist/ was built from the current
source is a separate check (Test-ExtensionDist), run by update-dist.ps1 and by
the pull-request workflow.
#>
param([switch]$SkipNpmInstall)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
Import-Module (Join-Path (Split-Path -Parent $PSScriptRoot) 'AltiumExtension.psm1') -Force
$root = Get-ExtensionRoot

$contracts = Join-Path $root 'contracts'
Push-Location $contracts
try {
    if (-not $SkipNpmInstall -and -not (Test-Path -LiteralPath (Join-Path $contracts 'node_modules\@typespec\compiler'))) {
        & npm ci --no-audit --no-fund
        if ($LASTEXITCODE -ne 0) { throw 'npm ci failed in contracts/.' }
    }
    & npm run --silent check
    if ($LASTEXITCODE -ne 0) { throw 'Generated contract files are stale; run "npm run generate" in contracts/.' }
}
finally { Pop-Location }

& node (Join-Path $root 'docs\scripts\build-docs.mjs') --check
if ($LASTEXITCODE -ne 0) { throw 'Documentation build/check failed.' }

$dotnet = Resolve-ExtensionDotnet
& $dotnet build (Join-Path $root 'src\AgentMonkey.Core\AgentMonkey.Core.csproj') -c Release -nologo -v:minimal
if ($LASTEXITCODE -ne 0) { throw 'Multi-TFM build of AgentMonkey.Core failed.' }

& $dotnet build (Join-Path $root 'src\agent-monkey-bridge\agent-monkey-bridge.csproj') -c Release -nologo -v:minimal
if ($LASTEXITCODE -ne 0) { throw 'Multi-TFM build of agent-monkey-bridge failed.' }

& $dotnet test (Join-Path $root 'tests\AgentMonkey.Core.Tests\AgentMonkey.Core.Tests.csproj') -c Release -nologo -v:minimal
if ($LASTEXITCODE -ne 0) { throw 'Host-free C# tests failed.' }

$powershell = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
& $powershell -NoProfile -ExecutionPolicy Bypass -File (Join-Path $root 'tests\installer.tests.ps1')
if ($LASTEXITCODE -ne 0) { throw 'Installer tests failed.' }

& $powershell -NoProfile -ExecutionPolicy Bypass -File (Join-Path $root 'tests\release-bundle.tests.ps1')
if ($LASTEXITCODE -ne 0) { throw 'Release bundle tests failed.' }

Write-Host 'PASS: contracts, docs, host-free C# tests, installer tests and release bundle tests.'
