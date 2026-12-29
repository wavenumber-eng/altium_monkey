<#
.SYNOPSIS
Builds the extension against one Altium installation and stages its package.

.DESCRIPTION
The package is the identity.json "packages" entry that fits that installation's
.NET runtime and DevExpress. The package directory holds exactly what is copied
into an Altium profile: the module DLL and its dependencies, the .ins rendered
from src\<module>\<module>.ins.template, anything the extension's
Edit-ExtensionPackage hook adds, package.json (which package this is) and
build-provenance.json (what it was built from). Nothing is read except the
identity.json "source_paths" and the Altium installation named by -AltiumRoot.

.EXAMPLE
.\scripts\build\package.ps1 -AltiumRoot 'C:\Program Files\Altium\ADDevelop'
#>
param(
    [Parameter(Mandatory = $true)][string]$AltiumRoot,
    [string]$OutputDirectory = '',
    [ValidateSet('Release', 'Debug')][string]$Configuration = 'Release'
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$scripts = Split-Path -Parent $PSScriptRoot
Import-Module (Join-Path $scripts 'AltiumExtension.psm1') -Force
. (Join-Path $scripts 'extension-hooks.ps1')

$root = Get-ExtensionRoot
$identity = Read-ExtensionIdentity
$module = [string]$identity.module_name
$hostInfo = @(Select-ExtensionHosts @(Get-ExtensionHosts -ExtraRoots @($AltiumRoot)) $AltiumRoot -SupportedOnly)[0]
$package = $hostInfo.Package

$version = [string]$identity.version
if ($version -notmatch '^(\d{4})\.(\d{1,2})\.(\d{1,2})\.(\d+)$') { throw "identity.json version '$version' is not yyyy.m.d.n." }
$insDate = (Get-Date -Year ([int]$Matches[1]) -Month ([int]$Matches[2]) -Day ([int]$Matches[3])).ToString('dd-MMM-yyyy', [Globalization.CultureInfo]::InvariantCulture)

$label = "$($package.name)-$($hostInfo.Version)"
if ([string]::IsNullOrWhiteSpace($OutputDirectory)) { $OutputDirectory = Join-Path $root "artifacts\packages\$label" }
$OutputDirectory = [IO.Path]::GetFullPath($OutputDirectory)
$buildDirectory = Join-Path $root "artifacts\build\$label"
foreach ($directory in @($OutputDirectory, $buildDirectory)) {
    if (Test-Path -LiteralPath $directory) { Remove-Item -LiteralPath $directory -Recurse -Force }
}

# Source identity is scoped to this folder and optional: a plain copy without git still packages.
$commit = ''
$dirty = $null
function Invoke-GitQuietly([string[]]$Arguments) {
    # Windows PowerShell turns native stderr into an error record under Stop; a
    # folder outside any repository is a normal case here, not a failure.
    $previous = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        $output = @(& git -C $root @Arguments 2>$null)
        return [pscustomobject]@{ Ok = ($LASTEXITCODE -eq 0); Output = $output }
    }
    finally { $ErrorActionPreference = $previous }
}
if ($null -ne (Get-Command git -CommandType Application -ErrorAction SilentlyContinue)) {
    $inside = Invoke-GitQuietly @('rev-parse', '--is-inside-work-tree')
    if ($inside.Ok -and $inside.Output -contains 'true') {
        $head = Invoke-GitQuietly @('rev-parse', 'HEAD')
        if ($head.Ok) { $commit = [string]$head.Output[0] }
        $status = Invoke-GitQuietly @('status', '--porcelain', '--untracked-files=all', '--', '.')
        if ($status.Ok) { $dirty = $status.Output.Count -gt 0 }
    }
}

$dotnet = Resolve-ExtensionDotnet
# The hook may add arguments for the build below (for example -p:Name=value).
$buildArguments = New-Object System.Collections.Generic.List[string]
Invoke-BeforeExtensionBuild ([pscustomobject]@{ Host = $hostInfo; Package = $package; Dotnet = $dotnet; Configuration = $Configuration; Commit = $commit; BuildArguments = $buildArguments })
$project = Join-Path $root "src\$module\$module.csproj"
Write-Host "Building $module $version (package $($package.name), $($package.framework)) against $($hostInfo.Label) ($($hostInfo.Root))"
& $dotnet build $project -c $Configuration -f $package.framework -nologo -v:minimal -o $buildDirectory `
    "-p:AltiumRoot=$($hostInfo.Root)" "-p:Version=$version" "-p:InformationalVersion=$version" @($buildArguments)
if ($LASTEXITCODE -ne 0) { throw "Build failed against $($hostInfo.Label)." }

New-Item -ItemType Directory -Path $OutputDirectory | Out-Null
foreach ($item in Get-ChildItem -LiteralPath $buildDirectory -Force) {
    $skip = $false
    foreach ($pattern in @($identity.package_excludes)) { if ($item.Name -like $pattern) { $skip = $true } }
    if (-not $skip) { Copy-Item -LiteralPath $item.FullName -Destination $OutputDirectory -Recurse }
}

$template = Join-Path $root "src\$module\$module.ins.template"
if (Test-Path -LiteralPath $template -PathType Leaf) {
    $ins = (Get-Content -LiteralPath $template -Raw -Encoding UTF8).Replace('{{VERSION}}', $version).Replace('{{DATE}}', $insDate)
    [IO.File]::WriteAllText((Join-Path $OutputDirectory "$module.ins"), $ins.Replace("`r`n", "`n").Replace("`n", "`r`n"), (New-Object Text.UTF8Encoding($false)))
}
Edit-ExtensionPackage ([pscustomobject]@{ Output = $OutputDirectory; Build = $buildDirectory; Host = $hostInfo; Package = $package })

# Provenance: hash every source input so Test-ExtensionDist can tell whether a package is stale.
$devExpress = [string](Get-ExtensionProperty $package 'devexpress')
$provenance = [ordered]@{
    schema = 'altium_extension.build_provenance.a0'
    module_name = $module
    version = $version
    package = $package.name
    runtime = $package.runtime
    devexpress = $devExpress
    framework = $package.framework
    built_against = [ordered]@{ product = $hostInfo.Product; version = $hostInfo.Version; runtime = $hostInfo.RuntimeTfm; devexpress = $hostInfo.DevExpress }
    dotnet_sdk = (& $dotnet --version).Trim()
    configuration = $Configuration
    source_commit = $commit
    source_dirty = $dirty
    source_files = @(Get-ExtensionSourceFiles)
}
$utf8 = New-Object Text.UTF8Encoding($false)
[IO.File]::WriteAllText((Join-Path $OutputDirectory 'build-provenance.json'), (($provenance | ConvertTo-Json -Depth 6) + "`n"), $utf8)

# package.json says which package this is; the install and status.ps1 read it.
$manifest = [ordered]@{
    schema = 'altium_extension.package.a0'
    module_name = $module
    version = $version
    package = $package.name
    runtime = $package.runtime
    devexpress = $devExpress
}
[IO.File]::WriteAllText((Join-Path $OutputDirectory 'package.json'), (($manifest | ConvertTo-Json -Depth 6) + "`n"), $utf8)

$null = Test-ExtensionPackage $OutputDirectory
Assert-ExtensionPackageContents $OutputDirectory
Write-Host "Package: $OutputDirectory ($(@(Get-ChildItem -LiteralPath $OutputDirectory -Recurse -File -Force).Count) files)"
Write-Output $OutputDirectory
