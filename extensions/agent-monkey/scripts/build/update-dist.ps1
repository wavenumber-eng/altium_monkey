<#
.SYNOPSIS
Rebuilds the committed packages in dist/, one per identity.json package.

.DESCRIPTION
Each dist/<package>/ is a package from scripts/build/package.ps1, built on
exactly the Altium release its "build_host" names (any supported Altium
Designer edition), so it calls nothing that the oldest release it fits lacks. Every pinned
release must be installed; this names any that are missing. Run this last,
after every source change, and commit dist/ with the change; the pull-request
workflow fails while a committed package is stale or was built elsewhere.

.EXAMPLE
.\scripts\build\update-dist.ps1
#>
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
Import-Module (Join-Path (Split-Path -Parent $PSScriptRoot) 'AltiumExtension.psm1') -Force

$identity = Read-ExtensionIdentity
$dist = Get-ExtensionDistDirectory
$hosts = @(Get-ExtensionHosts)
$missing = New-Object System.Collections.Generic.List[string]
$plan = foreach ($package in @($identity.packages)) {
    try { [pscustomobject]@{ Package = $package; Host = (Get-ExtensionBuildHost $package $hosts) } }
    catch { $missing.Add($_.Exception.Message) }
}
if ($missing.Count -gt 0) { throw ($missing -join ' ') }

if (Test-Path -LiteralPath $dist) {
    $names = @($plan | ForEach-Object { [string]$_.Package.name })
    foreach ($stray in Get-ChildItem -LiteralPath $dist -Force | Where-Object { $_.Name -notin $names }) {
        Remove-Item -LiteralPath $stray.FullName -Recurse -Force
    }
}

$powershell = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
foreach ($item in $plan) {
    $output = Join-Path $dist $item.Package.name
    Write-Host "dist/$($item.Package.name) <- $($item.Host.Label)"
    & $powershell -NoProfile -ExecutionPolicy Bypass -File (Join-Path $PSScriptRoot 'package.ps1') -AltiumRoot $item.Host.Root -OutputDirectory $output
    if ($LASTEXITCODE -ne 0) { throw "Packaging dist/$($item.Package.name) failed." }
}

Test-ExtensionDist
Write-Host "PASS: dist/ holds current $($identity.version) packages: $(($plan | ForEach-Object { "$($_.Package.name) on $($_.Package.build_host)" }) -join ', ')."
