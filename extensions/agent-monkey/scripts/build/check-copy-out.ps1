<#
.SYNOPSIS
Proves the folder is self-contained: a plain copy, outside any repository, passes
every gate and packages, and no output names the original or copy location.

.DESCRIPTION
Copies the folder's tracked and unignored files to an empty temporary directory,
then runs scripts/build/check.ps1 there. Unless -SkipAltium is given, it also
packages against one detected Altium host. Finally it scans the copy's build
outputs and packages for either checkout path (UTF-8 and UTF-16). CI passes
-SkipAltium because its runners have no Altium.
#>
param(
    [switch]$SkipAltium,
    [switch]$Keep
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
Import-Module (Join-Path (Split-Path -Parent $PSScriptRoot) 'AltiumExtension.psm1') -Force
$root = Get-ExtensionRoot

$git = Get-Command git -CommandType Application -ErrorAction SilentlyContinue
if ($null -eq $git) { throw 'git is required to list the files a copy would contain.' }
$files = @(& git -C $root ls-files --cached --others --exclude-standard -- . | Where-Object { $_ })
if ($LASTEXITCODE -ne 0 -or $files.Count -eq 0) { throw 'Could not list the folder''s files with git.' }

$scratch = Join-Path ([IO.Path]::GetTempPath()) ('agent-monkey-copy-out-' + [guid]::NewGuid().ToString('N'))
$copy = Join-Path $scratch 'agent-monkey'
New-Item -ItemType Directory -Path $copy | Out-Null
$passed = $false
try {
    foreach ($relative in $files) {
        $source = Join-Path $root $relative
        if (-not (Test-Path -LiteralPath $source -PathType Leaf)) { continue }  # deleted but still tracked
        $target = Join-Path $copy $relative
        New-Item -ItemType Directory -Path (Split-Path -Parent $target) -Force | Out-Null
        Copy-Item -LiteralPath $source -Destination $target
    }
    Write-Host "Copied $($files.Count) files to $copy"

    $powershell = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
    & $powershell -NoProfile -ExecutionPolicy Bypass -File (Join-Path $copy 'scripts\build\check.ps1')
    if ($LASTEXITCODE -ne 0) { throw 'The copy failed its host-free gates.' }

    if (-not $SkipAltium) {
        $hostInfo = @(Get-ExtensionHosts | Where-Object { $_.Supported } | Select-Object -Last 1)
        if ($hostInfo.Count -eq 0) { throw 'No supported Altium installation to package against; pass -SkipAltium to skip packaging.' }
        & $powershell -NoProfile -ExecutionPolicy Bypass -File (Join-Path $copy 'scripts\build\package.ps1') -AltiumRoot $hostInfo[0].Root
        if ($LASTEXITCODE -ne 0) { throw 'The copy failed to package.' }
    }

    # No output may carry a machine path, from either location.
    $needles = @($root, $copy, $root.Replace('\', '/'), $copy.Replace('\', '/')) | Sort-Object -Unique
    $leaks = New-Object System.Collections.Generic.List[string]
    # Scan what ships: committed and built packages, the per-host build directories and the product assemblies (not test outputs).
    $shipped = @('dist', 'artifacts\packages', 'artifacts\build', 'artifacts\bin\ad-agent-monkey', 'artifacts\bin\AgentMonkey.Core', 'artifacts\bin\agent-monkey-bridge') |
        ForEach-Object { Join-Path $copy $_ } | Where-Object { Test-Path -LiteralPath $_ }
    $outputs = @($shipped | ForEach-Object { Get-ChildItem -LiteralPath $_ -Recurse -File } |
        Where-Object { $_.Extension -in @('.dll', '.exe', '.json', '.ins') })
    foreach ($file in $outputs) {
        $bytes = [IO.File]::ReadAllBytes($file.FullName)
        $utf8 = [Text.Encoding]::UTF8.GetString($bytes)
        $utf16 = [Text.Encoding]::Unicode.GetString($bytes)
        foreach ($needle in $needles) {
            if ($utf8.IndexOf($needle, [StringComparison]::OrdinalIgnoreCase) -ge 0 -or $utf16.IndexOf($needle, [StringComparison]::OrdinalIgnoreCase) -ge 0) {
                $leaks.Add("$($file.FullName.Substring($copy.Length + 1)) contains '$needle'")
            }
        }
    }
    if ($leaks.Count -gt 0) { $leaks | ForEach-Object { Write-Host "LEAK $_" }; throw "$($leaks.Count) output file(s) contain a checkout path." }
    Write-Host "Scanned $($outputs.Count) output files: no checkout paths."
    $passed = $true
}
finally {
    if ($Keep -or -not $passed) { Write-Host "Copy kept at $copy" }
    else { Remove-Item -LiteralPath $scratch -Recurse -Force -ErrorAction SilentlyContinue }
}
Write-Host 'PASS: the folder builds, tests and packages as a plain copy.'
