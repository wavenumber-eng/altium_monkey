<#
.SYNOPSIS
Installs the extension into every Altium installation it can.

.DESCRIPTION
For each detected Altium installation (or only -AltiumRoot), this picks the
committed package that fits that installation's own .NET runtime and DevExpress
(identity.json "packages", dist\<package>\), copies it into that installation's
own profile and registers it, in one transaction that rolls back on failure.
Altium must be closed. The extension's own steps are in
scripts\extension-hooks.ps1, and its own options are identity.json
"install_options", each passed as -Name value.

An installation is skipped, with a message, when no package fits it, when this
folder does not hold its package, or when that Altium has never been started.
When every installation is skipped the install fails, or succeeds with
-SkipIfUnavailable.

With -FromSource it builds and packages against each installation instead,
which needs the source (identity.json "source_paths") and the .NET SDK.

.EXAMPLE
.\install.ps1
.\install.ps1 -FromSource -AltiumRoot 'C:\Program Files\Altium\ADDevelop'
.\install.ps1 -DryRun
#>
param(
    [string]$AltiumRoot = '',
    [switch]$FromSource,
    # Succeed without installing when no Altium installation can be used.
    [switch]$SkipIfUnavailable,
    [switch]$DryRun,
    [Parameter(ValueFromRemainingArguments = $true)][string[]]$ExtensionArguments = @()
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
Import-Module (Join-Path $PSScriptRoot 'scripts\AltiumExtension.psm1') -Force
. (Join-Path $PSScriptRoot 'scripts\extension-hooks.ps1')

$identity = Read-ExtensionIdentity
$options = ConvertTo-ExtensionOptions $ExtensionArguments @(Get-ExtensionProperty $identity 'install_options' @())
if ($FromSource) {
    $missingSources = @(Get-ExtensionMissingSources)
    if ($missingSources.Count -gt 0) { throw "-FromSource needs the source, and this folder has no $($missingSources -join ', ')." }
}

$extraRoots = if ([string]::IsNullOrWhiteSpace($AltiumRoot)) { @() } else { @($AltiumRoot) }
$targets = @(Get-ExtensionInstallTargets @(Select-ExtensionHosts @(Get-ExtensionHosts -ExtraRoots $extraRoots) $AltiumRoot) -FromSource:$FromSource)
foreach ($target in $targets | Where-Object { $_.Skip -ne '' }) {
    Write-Host "Skipping $($target.Host.Label) at $($target.Host.Root): $($target.Skip)"
}
$selected = @($targets | Where-Object { $_.Skip -eq '' } | ForEach-Object { $_.Host })
if ($selected.Count -eq 0) {
    if ($SkipIfUnavailable) { Write-Host "No Altium installation that $($identity.product) can install into was found; nothing was installed."; return }
    if (-not [string]::IsNullOrWhiteSpace($AltiumRoot) -and $targets.Count -gt 0) {
        $target = $targets[0]
        $label = if ([string]::IsNullOrWhiteSpace([string]$target.Host.Label)) { 'Altium installation' } else { [string]$target.Host.Label }
        $reason = ([string]$target.Skip).TrimEnd('.')
        throw "Cannot install into $label at '$AltiumRoot': $reason."
    }
    throw "No Altium installation that $($identity.product) can install into was found."
}

foreach ($hostInfo in $selected) {
    $note = if ($null -eq $hostInfo.Release) { ' (not in altium-releases.json; fitted by its own runtime and DevExpress)' } else { '' }
    Write-Host "$($hostInfo.Label) at $($hostInfo.Root): package $($hostInfo.Package.name)$note -> $($hostInfo.Profile.Extensions)"
    Assert-ExtensionAltiumClosed $hostInfo.Root
}
if ($DryRun) { Write-Host 'Dry run: nothing built or installed.'; return }

Invoke-BeforeExtensionInstall ([pscustomobject]@{ Hosts = $selected; Options = $options })
$installed = foreach ($hostInfo in $selected) {
    if ($FromSource) {
        $package = & (Join-Path $PSScriptRoot 'scripts\build\package.ps1') -AltiumRoot $hostInfo.Root | Select-Object -Last 1
    }
    else {
        $package = Join-Path (Get-ExtensionDistDirectory) $hostInfo.Package.name
    }
    $destination = Install-ExtensionPackage -PackageDir $package -HostInfo $hostInfo -EditPayload ${function:Edit-ExtensionPayload} -Options $options
    $version = [string](Get-Content -LiteralPath (Join-Path $destination 'package.json') -Raw -Encoding UTF8 | ConvertFrom-Json).version
    Write-Host "Installed $version into $destination"
    [pscustomobject]@{ Host = $hostInfo; Destination = $destination; Version = $version }
}
Write-Host ''
Write-Host "$($identity.product) $((@($installed | ForEach-Object { $_.Version } | Sort-Object -Unique)) -join ', ') is installed."
# The extension is installed. A step after that warns; it never fails the install.
try { Invoke-AfterExtensionInstall ([pscustomobject]@{ Installed = @($installed); Options = $options }) }
catch { Write-Warning "$($identity.product) is installed, but a step after the install failed: $($_.Exception.Message) Fix that and run install.ps1 again; repeating the install is safe." }
