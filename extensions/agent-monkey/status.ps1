<#
.SYNOPSIS
Reports the extension's packages, which Altium releases each fits, and where it is installed.
#>
param(
    [string]$AltiumRoot = ''
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
Import-Module (Join-Path $PSScriptRoot 'scripts\AltiumExtension.psm1') -Force
. (Join-Path $PSScriptRoot 'scripts\extension-hooks.ps1')

$identity = Read-ExtensionIdentity
Write-Host "$($identity.product) $($identity.version)"
Write-Host 'Packages (releases from altium-releases.json):'
foreach ($coverage in Get-ExtensionCoverage) {
    $package = $coverage.Package
    $devExpress = [string](Get-ExtensionProperty $package 'devexpress')
    $facts = if ($devExpress -eq '') { "$($package.runtime) hosts" } else { "$($package.runtime) hosts with DevExpress $devExpress" }
    $fits = switch ($coverage.Releases.Count) { 0 { 'no listed release' } 1 { $coverage.Releases[0] } default { "$($coverage.Releases[0]) to $($coverage.Releases[-1])" } }
    $builtOn = [string](Get-ExtensionProperty $package 'build_host')
    if ($builtOn -ne '') { $facts += "; built on $builtOn" }
    Write-Host "  $($package.name): for $facts; fits $fits"
}

$extraRoots = if ([string]::IsNullOrWhiteSpace($AltiumRoot)) { @() } else { @($AltiumRoot) }
$hosts = @(Select-ExtensionHosts @(Get-ExtensionHosts -ExtraRoots $extraRoots) $AltiumRoot)
Write-Host 'Altium installations:'
foreach ($target in Get-ExtensionInstallTargets $hosts) {
    $hostInfo = $target.Host
    $line = "  $($hostInfo.Label) at $($hostInfo.Root): "
    if ($null -eq $hostInfo.Profile) { Write-Host ($line + "no profile ($($hostInfo.Problem))"); continue }
    $manifest = Join-Path (Join-Path $hostInfo.Profile.Extensions $identity.module_name) 'package.json'
    if (Test-Path -LiteralPath $manifest) {
        $installed = Get-Content -LiteralPath $manifest -Raw | ConvertFrom-Json
        $name = [string](Get-ExtensionProperty $installed 'package' (Get-ExtensionProperty $installed 'runtime'))
        $state = if ($name -eq '') { "installed $($installed.version)" } else { "installed $($installed.version) ($name)" }
    }
    else { $state = 'not installed' }
    if ($hostInfo.Supported) { $state = "fits $($hostInfo.Package.name); $state" }
    # What install.ps1 would say about this installation.
    if ($target.Skip -ne '') { $state += "; install.ps1 skips it: $($target.Skip)" }
    if ($null -eq $hostInfo.Release) { $state += '; not in altium-releases.json' }
    $running = @(Get-ExtensionRunningAltium $hostInfo.Root)
    if ($running.Count -gt 0) { $state += "; running (PID $(($running | ForEach-Object { $_.Id }) -join ', '))" }
    Write-Host ($line + $state)
    Write-Host "    profile $($hostInfo.Profile.Root)"
}

Write-ExtensionStatus ([pscustomobject]@{ Hosts = $hosts })
