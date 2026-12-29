<#
.SYNOPSIS
Removes the extension from every Altium profile it is installed in.

.DESCRIPTION
Removes the extension folder and its ExtensionsRegistry.xml item, and any left
under identity.json "legacy_names", from each detected installation's profile
(or only -AltiumRoot's). Altium must be closed. -RemoveUserData also deletes the
extension's per-user folder under %LOCALAPPDATA%.
#>
param(
    [string]$AltiumRoot = '',
    [switch]$RemoveUserData
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
Import-Module (Join-Path $PSScriptRoot 'scripts\AltiumExtension.psm1') -Force

$extraRoots = if ([string]::IsNullOrWhiteSpace($AltiumRoot)) { @() } else { @($AltiumRoot) }
$hosts = @(Select-ExtensionHosts @(Get-ExtensionHosts -ExtraRoots $extraRoots) $AltiumRoot | Where-Object { $null -ne $_.Profile })
foreach ($hostInfo in $hosts) {
    $result = Uninstall-Extension $hostInfo
    if ($result.Registry -or $result.Files) { Write-Host "Removed from $($hostInfo.Profile.Extensions)" }
}
if ($RemoveUserData) {
    $setupClients = Join-Path $PSScriptRoot 'scripts\install\setup-clients.ps1'
    if (Test-Path -LiteralPath $setupClients -PathType Leaf) {
        try {
            & $setupClients -Remove
        }
        catch {
            Write-Warning "Could not remove MCP client registrations: $($_.Exception.Message)"
        }
    }
    $data = Get-ExtensionDataDirectory
    if (Test-Path -LiteralPath $data) {
        Assert-ExtensionPlainPath $data -Tree
        try {
            Remove-Item -LiteralPath $data -Recurse -Force -ErrorAction Stop
            Write-Host "Removed $data"
        }
        catch {
            Write-Warning "Could not fully remove $data because one or more files are in use ($($_.Exception.Message)). Close any running AI clients or companion tools and rerun uninstall.ps1 -RemoveUserData."
        }
    }
}
