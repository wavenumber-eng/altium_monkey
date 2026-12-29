# Shared build and install functions for an Altium extension.
#
# This file is the same in every extension made from this template. What differs
# comes from identity.json (names, registry text, packages) and from
# scripts\extension-hooks.ps1 (the extension's own build and install steps).
# Nothing outside the extension folder is read except the Altium installations,
# their profiles, the paths identity.json "source_paths" names, and the user's
# local application data.
#
# A package fits an Altium installation by that installation's own .NET runtime
# (X2.runtimeconfig.json) and DevExpress family (System\DotNet\DevExpress.Wpf),
# never by product name, version or folder name. altium-releases.json records
# which releases run what; an installation missing from it still installs.

Set-StrictMode -Version Latest
# A module does not see its caller's error preference. Set here, a failed copy
# stops the install however install.ps1 was started.
$ErrorActionPreference = 'Stop'

$script:ExtensionRoot = Split-Path -Parent $PSScriptRoot

function Get-ExtensionRoot { return $script:ExtensionRoot }

function Get-ExtensionProperty([object]$Object, [string]$Name, [object]$Default = '') {
    # Optional JSON fields, read under strict mode.
    if ($null -eq $Object) { return $Default }
    $property = $Object.PSObject.Properties[$Name]
    if ($null -eq $property -or $null -eq $property.Value) { return $Default }
    return $property.Value
}

function Read-ExtensionIdentity {
    $path = Join-Path $script:ExtensionRoot 'identity.json'
    $identity = Get-Content -LiteralPath $path -Raw -Encoding UTF8 | ConvertFrom-Json
    if ($identity.schema -ne 'altium_extension.identity.a0') { throw "Unsupported identity schema in '$path': $($identity.schema)" }
    $null = Test-ExtensionPackageList @($identity.packages)
    return $identity
}

function Test-ExtensionPackageList([object[]]$Packages) {
    # Each package is named once, and no host can fit two of them: packages on
    # the same runtime must each name a different DevExpress family.
    if ($Packages.Count -eq 0) { throw 'identity.json lists no packages.' }
    $names = @{}
    foreach ($package in $Packages) {
        foreach ($field in @('name', 'runtime', 'framework')) {
            if ([string]::IsNullOrWhiteSpace([string](Get-ExtensionProperty $package $field))) { throw "A package in identity.json has no '$field'." }
        }
        if ($names.ContainsKey([string]$package.name)) { throw "identity.json lists package '$($package.name)' twice." }
        $names[[string]$package.name] = $true
        foreach ($other in $Packages) {
            if ([object]::ReferenceEquals($other, $package) -or $other.runtime -ne $package.runtime) { continue }
            $mine = [string](Get-ExtensionProperty $package 'devexpress')
            $theirs = [string](Get-ExtensionProperty $other 'devexpress')
            if ($mine -eq '' -or $theirs -eq '' -or $mine -eq $theirs) { throw "Packages '$($package.name)' and '$($other.name)' would both fit a $($package.runtime) host." }
        }
    }
    return $true
}

function Get-ExtensionPackages { return @((Read-ExtensionIdentity).packages) }

function ConvertTo-ExtensionOptions([string[]]$Arguments, [string[]]$Names) {
    # The extension's own install.ps1 options, identity.json "install_options",
    # each passed as -Name value. Every declared name is present ('' when not
    # given); anything else is refused.
    $options = @{}
    foreach ($name in $Names) { $options[$name] = '' }
    $accepted = if ($Names.Count -eq 0) { 'no other options' } else { ($Names | ForEach-Object { "-$_" }) -join ', ' }
    for ($i = 0; $i -lt $Arguments.Count; $i++) {
        $argument = [string]$Arguments[$i]
        if ($argument -notmatch '^-([A-Za-z][A-Za-z0-9]*):?$') { throw "Unexpected argument '$argument'; this extension accepts $accepted." }
        $given = $Matches[1]
        $declared = @($Names | Where-Object { $_ -eq $given })
        if ($declared.Count -eq 0) { throw "Unknown option -$given; this extension accepts $accepted." }
        if ($i + 1 -ge $Arguments.Count) { throw "Option -$($declared[0]) needs a value." }
        $options[$declared[0]] = [string]$Arguments[$i + 1]
        $i++
    }
    return $options
}

function Get-ExtensionTemplateFiles {
    # The files every extension made from this template shares, byte for byte.
    return @('altium-releases.json', 'install.ps1', 'uninstall.ps1', 'status.ps1', 'scripts/AltiumExtension.psm1',
        'scripts/build/package.ps1', 'scripts/build/update-dist.ps1', 'tests/installer.tests.ps1')
}

function Compare-ExtensionTemplateFiles([string]$OtherRoot) {
    # The template files that differ from another extension's (line endings
    # ignored) or are missing from either folder.
    return @(foreach ($relative in Get-ExtensionTemplateFiles) {
            $mine = Join-Path $script:ExtensionRoot $relative
            $theirs = Join-Path $OtherRoot $relative
            if (-not (Test-Path -LiteralPath $mine -PathType Leaf) -or -not (Test-Path -LiteralPath $theirs -PathType Leaf) -or
                (Get-ExtensionLfSha256 $mine) -ne (Get-ExtensionLfSha256 $theirs)) { $relative }
        })
}

function Get-ExtensionDistDirectory { return Join-Path $script:ExtensionRoot 'dist' }

function Get-ExtensionDataDirectory {
    $identity = Read-ExtensionIdentity
    return Join-Path ([Environment]::GetFolderPath('LocalApplicationData')) $identity.local_appdata_directory
}

# --- Altium releases ------------------------------------------------------------

function ConvertTo-ExtensionReleaseVersion([string]$Version) {
    # 26.10.1.6 and 26.10.1 are both release 26.10.1; anything else is ''.
    $parsed = $null
    if (-not [version]::TryParse($Version, [ref]$parsed) -or $parsed.Build -lt 0) { return '' }
    return "$($parsed.Major).$($parsed.Minor).$($parsed.Build)"
}

function ConvertTo-ExtensionRuntime([string]$DotnetVersion) {
    # .NET 8.0.15 runs net8.0 modules.
    $parsed = $null
    if (-not [version]::TryParse($DotnetVersion, [ref]$parsed)) { return '' }
    return "net$($parsed.Major).$($parsed.Minor)"
}

function ConvertTo-ExtensionDevExpressFamily([string]$DevExpressVersion) {
    # DevExpress 24.1.7 is family 24.1, the vXX.Y in its file names.
    $parsed = $null
    if (-not [version]::TryParse($DevExpressVersion, [ref]$parsed)) { return '' }
    return "$($parsed.Major).$($parsed.Minor)"
}

function Read-ExtensionReleases {
    $path = Join-Path $script:ExtensionRoot 'altium-releases.json'
    $table = Get-Content -LiteralPath $path -Raw -Encoding UTF8 | ConvertFrom-Json
    if ($table.schema -ne 'altium_releases.a0') { throw "Unsupported release table schema in '$path': $($table.schema)" }
    return @($table.releases)
}

function Get-ExtensionRelease([string]$Version, [object[]]$Releases = $null) {
    # The release table's row for an installation's version, or $null.
    $release = ConvertTo-ExtensionReleaseVersion $Version
    if ($release -eq '') { return $null }
    if ($null -eq $Releases) { $Releases = @(Read-ExtensionReleases) }
    return @($Releases | Where-Object { $_.version -eq $release }) | Select-Object -First 1
}

function Get-ExtensionCoverage([object[]]$Packages = $null, [object[]]$Releases = $null) {
    # For each package, the releases in the table it fits.
    if ($null -eq $Packages) { $Packages = @(Get-ExtensionPackages) }
    if ($null -eq $Releases) { $Releases = @(Read-ExtensionReleases) }
    foreach ($package in $Packages) {
        $fits = @($Releases | Where-Object {
                $match = Select-ExtensionPackage $Packages (ConvertTo-ExtensionRuntime $_.dotnet) (ConvertTo-ExtensionDevExpressFamily $_.devexpress)
                $null -ne $match -and $match.name -eq $package.name
            } | ForEach-Object { [string]$_.version })
        [pscustomobject]@{ Package = $package; Releases = $fits }
    }
}

# --- .NET SDK -------------------------------------------------------------------

function Resolve-ExtensionDotnet {
    $identity = Read-ExtensionIdentity
    $minimum = [int]$identity.dotnet_sdk_major
    $candidates = New-Object System.Collections.Generic.List[string]
    $onPath = Get-Command dotnet -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($null -ne $onPath) { $candidates.Add($onPath.Source) }
    $candidates.Add((Join-Path $env:LOCALAPPDATA 'Microsoft\dotnet\dotnet.exe'))
    $candidates.Add((Join-Path $env:ProgramFiles 'dotnet\dotnet.exe'))
    foreach ($candidate in $candidates) {
        if (-not (Test-Path -LiteralPath $candidate -PathType Leaf)) { continue }
        foreach ($line in @(& $candidate --list-sdks 2>$null)) {
            if ($line -match '^(\d+)\.' -and [int]$Matches[1] -ge $minimum) { return $candidate }
        }
    }
    throw "$($identity.product) needs .NET SDK $minimum or newer to build. Install it from https://dotnet.microsoft.com/download and retry."
}

# --- Hosts and profiles ---------------------------------------------------------

function Get-ExtensionHostDevExpress([string]$AltiumRoot) {
    # The DevExpress family an installation ships, from its file names, or ''.
    $folder = Join-Path $AltiumRoot 'System\DotNet\DevExpress.Wpf'
    if (-not (Test-Path -LiteralPath $folder -PathType Container)) { return '' }
    $families = @(Get-ChildItem -LiteralPath $folder -Filter 'DevExpress.Data.v*.dll' -File -ErrorAction SilentlyContinue |
        ForEach-Object { if ($_.Name -match '^DevExpress\.Data\.v(\d+\.\d+)\.dll$') { $Matches[1] } } | Sort-Object -Unique)
    if ($families.Count -ne 1) { return '' }
    return [string]$families[0]
}

function Select-ExtensionPackage([object[]]$Packages, [string]$RuntimeTfm, [string]$DevExpress) {
    # The one package that fits a host on $RuntimeTfm with DevExpress $DevExpress, or $null.
    foreach ($package in $Packages) {
        if ($package.runtime -ne $RuntimeTfm) { continue }
        $family = [string](Get-ExtensionProperty $package 'devexpress')
        if ($family -eq '' -or $family -eq $DevExpress) { return $package }
    }
    return $null
}

function Test-ExtensionSupportedProduct([string]$Product, [object]$Identity = $null) {
    # True when $Product is listed in identity.json "supported_products" or belongs
    # to the Altium Designer / Altium Agile edition family (when the extension declares
    # Altium Designer / Agile family support). Rejects unrelated products (such as
    # CircuitStudio, Altium Nexus, CircuitMaker), path traversal tokens, and empty strings.
    if ([string]::IsNullOrWhiteSpace($Product)) { return $false }
    if ($null -eq $Identity) { $Identity = Read-ExtensionIdentity }
    $listed = @($Identity.supported_products)
    if ($Product -in $listed) { return $true }
    $declaresAltiumFamily = @($listed | Where-Object { $_ -match '^Altium (?:Designer|Agile)(?: |$)' }).Count -gt 0
    if ($declaresAltiumFamily -and $Product -notmatch '\.\.' -and
        $Product -match '^Altium (?:Designer|Agile)(?: [A-Za-z0-9][A-Za-z0-9 ._-]*)?$') {
        return $true
    }
    return $false
}

function Resolve-ExtensionHostPackage([string]$Product, [string]$Version, [string]$RuntimeTfm, [string]$DevExpress, [object]$Identity = $null) {
    # Which package an installation gets, or why it gets none.
    if ($null -eq $Identity) { $Identity = Read-ExtensionIdentity }
    if (-not (Test-ExtensionSupportedProduct $Product $Identity) -or (ConvertTo-ExtensionReleaseVersion $Version) -eq '') {
        return [pscustomobject]@{ Package = $null; Problem = "unsupported product ($Product $Version)" }
    }
    if ([string]::IsNullOrWhiteSpace($RuntimeTfm)) { return [pscustomobject]@{ Package = $null; Problem = 'no .NET runtime named in X2.runtimeconfig.json' } }
    $package = Select-ExtensionPackage @($Identity.packages) $RuntimeTfm $DevExpress
    if ($null -eq $package) {
        $facts = if ($DevExpress -eq '') { $RuntimeTfm } else { "$RuntimeTfm with DevExpress $DevExpress" }
        return [pscustomobject]@{ Package = $null; Problem = "no package for $facts" }
    }
    return [pscustomobject]@{ Package = $package; Problem = '' }
}

function Get-ExtensionBuildRegistrations {
    # Each Altium install is a key under HKLM\SOFTWARE\Altium\Builds, as Altium's
    # SDK extension template reads them. Keys can outlive an upgrade, so they
    # add candidate hosts but never choose a profile on their own.
    $buildsRoot = 'HKLM:\SOFTWARE\Altium\Builds'
    if (-not (Test-Path -LiteralPath $buildsRoot)) { return @() }
    return @(Get-ChildItem -LiteralPath $buildsRoot -ErrorAction SilentlyContinue | ForEach-Object {
        $properties = $null
        try { $properties = Get-ItemProperty -LiteralPath $_.PSPath -ErrorAction Stop } catch { }
        ConvertTo-ExtensionBuildRegistration $properties
    } | Where-Object { $null -ne $_ })
}

function ConvertTo-ExtensionBuildRegistration([object]$Properties) {
    # Keys may lack any value (partial installs, other products); a key
    # without an install path is not a host.
    if ($null -eq $Properties) { return $null }
    $installPath = [string](Get-ExtensionProperty $Properties 'ProgramsInstallPath')
    if ([string]::IsNullOrWhiteSpace($installPath)) { return $null }
    return [pscustomobject]@{ InstallPath = $installPath }
}

function Get-ExtensionHostProfile([string]$AltiumRoot) {
    # The profile is named by the install's own PrefFolder.ini; never guess it.
    $prefFile = Join-Path $AltiumRoot 'System\PrefFolder.ini'
    if (-not (Test-Path -LiteralPath $prefFile -PathType Leaf)) { throw "Missing '$prefFile'; cannot establish this host's profile." }
    $values = @{}
    $inSection = $false
    foreach ($line in Get-Content -LiteralPath $prefFile) {
        if ($line -match '^\s*\[(.+)\]\s*$') { $inSection = $Matches[1] -eq 'Preference Location'; continue }
        if ($inSection -and $line -match '^\s*(UniqueID|Application)\s*=(.*)$') { $values[$Matches[1]] = $Matches[2].Trim() }
    }
    $id = [guid]::Empty
    if (-not [guid]::TryParse([string]$values['UniqueID'], [ref]$id) -or $id -eq [guid]::Empty) { throw "Invalid profile UniqueID in '$prefFile'." }
    $application = [string]$values['Application']
    if ($application -match '\.\.' -or $application -match '_Security' -or
        $application -notmatch '^Altium\\((?:Altium (?:Designer|Agile)(?: [A-Za-z0-9][A-Za-z0-9 ._-]*)?) \{[0-9a-fA-F-]+\})$') {
        throw "Unsupported profile Application in '$prefFile': $application"
    }
    $name = $Matches[1]
    if ($name -notlike "*{$($id.ToString())}") { throw "Profile Application and UniqueID disagree in '$prefFile'." }
    $profileRoot = Join-Path $env:ProgramData "Altium\$name"
    return [pscustomobject]@{ Name = $name; Guid = $id.ToString().ToUpperInvariant(); Root = $profileRoot; Extensions = (Join-Path $profileRoot 'Extensions') }
}

function Get-ExtensionHosts([object[]]$Registrations = $null, [string]$ProgramFilesAltium = '', [string[]]$ExtraRoots = @()) {
    # Every Altium install, under Program Files\Altium, registered under
    # HKLM\SOFTWARE\Altium\Builds, or explicitly named in $ExtraRoots, with the
    # package that fits it. Supported means a supported product whose runtime and
    # DevExpress fit a package and whose profile is known. Folder names are never
    # version evidence.
    $identity = Read-ExtensionIdentity
    $releases = @(Read-ExtensionReleases)
    if ($null -eq $Registrations) { $Registrations = @(Get-ExtensionBuildRegistrations) }
    if ([string]::IsNullOrWhiteSpace($ProgramFilesAltium)) { $ProgramFilesAltium = Join-Path $env:ProgramFiles 'Altium' }
    $roots = New-Object 'System.Collections.Generic.SortedDictionary[string,string]' ([StringComparer]::OrdinalIgnoreCase)
    if (Test-Path -LiteralPath $ProgramFilesAltium -PathType Container) {
        foreach ($child in Get-ChildItem -LiteralPath $ProgramFilesAltium -Directory) { $roots[$child.FullName.TrimEnd('\')] = $child.FullName }
    }
    foreach ($registration in @($Registrations)) {
        if ($null -eq $registration -or [string]::IsNullOrWhiteSpace([string]$registration.InstallPath)) { continue }
        try { $registered = [IO.Path]::GetFullPath([string]$registration.InstallPath).TrimEnd('\') } catch { continue }
        if (-not $roots.ContainsKey($registered)) { $roots[$registered] = $registered }
    }
    foreach ($extra in @($ExtraRoots)) {
        if ([string]::IsNullOrWhiteSpace($extra)) { continue }
        try { $resolved = [IO.Path]::GetFullPath($extra).TrimEnd('\') } catch { continue }
        if (-not $roots.ContainsKey($resolved)) { $roots[$resolved] = $resolved }
    }
    foreach ($root in $roots.Values) {
        $dir = Get-Item -LiteralPath $root -ErrorAction SilentlyContinue
        if ($null -eq $dir -or -not $dir.PSIsContainer) { continue }
        $x2 = Join-Path $dir.FullName 'X2.exe'
        if (-not (Test-Path -LiteralPath $x2 -PathType Leaf)) { continue }
        $info = [Diagnostics.FileVersionInfo]::GetVersionInfo($x2)
        $product = [string]$info.ProductName
        $version = [string]$info.FileVersion
        $runtimeTfm = ''
        try {
            $runtime = Get-Content -LiteralPath (Join-Path $dir.FullName 'X2.runtimeconfig.json') -Raw | ConvertFrom-Json
            $runtimeTfm = [string]$runtime.runtimeOptions.tfm
        } catch { }
        $devExpress = Get-ExtensionHostDevExpress $dir.FullName
        $fit = Resolve-ExtensionHostPackage $product $version $runtimeTfm $devExpress $identity
        $profile = $null
        $problem = $fit.Problem
        try { $profile = Get-ExtensionHostProfile $dir.FullName }
        catch { if ($problem -eq '') { $problem = $_.Exception.Message } }
        [pscustomobject]@{
            Label = "$product $version".Trim()
            Root = $dir.FullName
            Product = $product
            Version = $version
            RuntimeTfm = $runtimeTfm
            DevExpress = $devExpress
            Release = Get-ExtensionRelease $version $releases
            Package = $fit.Package
            Framework = if ($null -eq $fit.Package) { '' } else { [string]$fit.Package.framework }
            Profile = $profile
            Supported = [string]::IsNullOrEmpty($problem)
            Problem = $problem
        }
    }
}

function Select-ExtensionHosts([object[]]$Hosts, [string]$AltiumRoot = '', [switch]$SupportedOnly) {
    # Every host (or every supported one), or only the one at -AltiumRoot.
    if ([string]::IsNullOrWhiteSpace($AltiumRoot)) {
        if ($SupportedOnly) { return @($Hosts | Where-Object { $_.Supported }) }
        return @($Hosts)
    }
    $wanted = [IO.Path]::GetFullPath($AltiumRoot).TrimEnd('\')
    $match = @($Hosts | Where-Object { [string]::Equals([IO.Path]::GetFullPath($_.Root).TrimEnd('\'), $wanted, [StringComparison]::OrdinalIgnoreCase) })
    if ($match.Count -eq 0) { throw "No Altium installation with X2.exe at '$AltiumRoot'." }
    if ($SupportedOnly -and -not $match[0].Supported) { throw "Cannot use $($match[0].Label) at '$AltiumRoot': $($match[0].Problem)." }
    return @($match[0])
}

function Test-ExtensionProfileStarted([object]$HostInfo) {
    # Altium writes a profile's ExtensionsRegistry.xml the first time it runs.
    if ($null -eq $HostInfo.Profile) { return $false }
    return Test-Path -LiteralPath (Join-Path $HostInfo.Profile.Extensions 'ExtensionsRegistry.xml') -PathType Leaf
}

function Get-ExtensionInstallTargets([object[]]$Hosts, [switch]$FromSource, [string]$DistDirectory = '') {
    # Each host with why the install skips it, or '' when it installs. A host
    # is skipped when no package fits it, when this folder does not hold its
    # package, or when that Altium has never been started. This is decided
    # before anything is copied.
    if ($DistDirectory -eq '') { $DistDirectory = Get-ExtensionDistDirectory }
    foreach ($hostInfo in $Hosts) {
        $skip = ''
        if (-not $hostInfo.Supported) { $skip = [string]$hostInfo.Problem }
        elseif (-not $FromSource -and -not (Test-Path -LiteralPath (Join-Path $DistDirectory $hostInfo.Package.name) -PathType Container)) {
            $skip = "it needs dist\$($hostInfo.Package.name), which this folder does not hold"
        }
        elseif (-not (Test-ExtensionProfileStarted $hostInfo)) {
            $skip = "it has never been started (no $(Join-Path $hostInfo.Profile.Extensions 'ExtensionsRegistry.xml')). Start it once, close it, then run install.ps1 again"
        }
        [pscustomobject]@{ Host = $hostInfo; Skip = $skip }
    }
}

function Get-ExtensionBuildHost([object]$Package, [object[]]$Hosts) {
    # A package is built on exactly its pinned release (any supported Altium
    # Designer edition), so it calls nothing that release lacks.
    $pinned = @($Hosts | Where-Object { (ConvertTo-ExtensionReleaseVersion $_.Version) -eq $Package.build_host })
    if ($pinned.Count -eq 0) {
        throw "dist/$($Package.name) is built on Altium $($Package.build_host), which is not installed. Install Altium Designer $($Package.build_host) (any supported Altium Designer edition) beside the others and retry."
    }
    $fitting = @($pinned | Where-Object { $_.Supported -and $_.Package.name -eq $Package.name } | Sort-Object Product, Root)
    if ($fitting.Count -eq 0) {
        $first = $pinned[0]
        $why = if ($first.Problem -ne '') { $first.Problem } else { "it fits package '$($first.Package.name)'" }
        throw "Altium $($Package.build_host) at '$($first.Root)' cannot build dist/$($Package.name): $why. Check identity.json against altium-releases.json."
    }
    return $fitting[0]
}

function Get-ExtensionRunningAltium([string]$AltiumRoot) {
    $x2 = [IO.Path]::GetFullPath((Join-Path $AltiumRoot 'X2.exe'))
    foreach ($process in @(Get-Process -Name 'X2' -ErrorAction SilentlyContinue)) {
        $path = ''
        try { $path = $process.Path } catch { }
        # An unreadable path counts as running for this root: refuse rather than guess.
        if ([string]::IsNullOrWhiteSpace($path) -or [string]::Equals([IO.Path]::GetFullPath($path), $x2, [StringComparison]::OrdinalIgnoreCase)) {
            [pscustomobject]@{ Id = $process.Id; Path = $path }
        }
    }
}

function Assert-ExtensionAltiumClosed([string]$AltiumRoot) {
    $running = @(Get-ExtensionRunningAltium $AltiumRoot)
    if ($running.Count -gt 0) {
        $list = ($running | ForEach-Object { "PID $($_.Id)" }) -join ', '
        throw "Altium at '$AltiumRoot' is running ($list). Close it and retry; Altium locks extension files while it runs."
    }
}

function Assert-ExtensionPlainPath([string]$Path, [switch]$Tree) {
    # $Path is not a link (a reparse point) and, with -Tree, holds none, so it
    # is safe to move or delete whole. The folders above it are not checked: a
    # synced folder such as OneDrive is a reparse point.
    if (-not (Test-Path -LiteralPath $Path)) { return }
    if ((Get-Item -LiteralPath $Path -Force).Attributes -band [IO.FileAttributes]::ReparsePoint) { throw "Path is a reparse point: $Path" }
    if ($Tree -and (Test-Path -LiteralPath $Path -PathType Container)) {
        foreach ($child in Get-ChildItem -LiteralPath $Path -Recurse -Force) {
            if ($child.Attributes -band [IO.FileAttributes]::ReparsePoint) { throw "Tree contains a reparse point: $($child.FullName)" }
        }
    }
}

# --- Extension registry -----------------------------------------------------------

function Get-ExtensionProfilePlatform([string]$RegistryPath) {
    # The minimums the Altium Developer wizard writes, as in Altium's SDK
    # extension template (tools/deploy.ps1); MaxDXP/MaxEDP 0.0.0.0 mean no
    # upper limit. Other extensions' entries do not decide them. The profile
    # must still be initialized.
    if (-not (Test-Path -LiteralPath $RegistryPath -PathType Leaf)) {
        throw "Altium profile is not initialized: missing '$RegistryPath'. Start that Altium once, close it, then retry."
    }
    $doc = New-Object Xml.XmlDocument
    $doc.XmlResolver = $null
    $doc.Load($RegistryPath)
    if ($doc.DocumentElement.Name -ne 'Extensions') { throw "Invalid extension registry root: $RegistryPath" }
    return @{ Dxp = '1.0.6.0'; Edp = '10.0.6.0' }
}

function Read-ExtensionRegistry([string]$RegistryPath) {
    $doc = New-Object Xml.XmlDocument
    $doc.XmlResolver = $null
    $doc.PreserveWhitespace = $true
    $doc.Load($RegistryPath)
    return $doc
}

function Set-ExtensionXmlChild([Xml.XmlDocument]$Doc, [Xml.XmlNode]$Parent, [string]$Name, [string]$Value) {
    $node = $Parent.SelectSingleNode($Name)
    if ($null -eq $node) { $node = $Doc.CreateElement($Name); [void]$Parent.AppendChild($node) }
    $node.InnerText = $Value
}

function Save-ExtensionXml([Xml.XmlDocument]$Doc, [string]$Path) {
    $settings = New-Object Xml.XmlWriterSettings
    $settings.Encoding = New-Object Text.UTF8Encoding($false)
    $settings.Indent = $false
    # Keep the registry's own line endings so removing our item restores it byte for byte.
    $settings.NewLineHandling = [Xml.NewLineHandling]::None
    $writer = [Xml.XmlWriter]::Create($Path, $settings)
    try { $Doc.Save($writer) } finally { $writer.Dispose() }
}

function Remove-ExtensionRegistryItems([Xml.XmlDocument]$Doc, [string[]]$Hrids) {
    $removed = $false
    foreach ($hrid in $Hrids) {
        foreach ($item in @($Doc.DocumentElement.SelectNodes("Item[@HRID='$hrid']"))) {
            [void]$Doc.DocumentElement.RemoveChild($item)
            $removed = $true
        }
    }
    return $removed
}

function Update-ExtensionRegistry([string]$RegistryPath, [string]$ExtensionPath, [hashtable]$Platform, [string]$Version, [object]$Text = $null) {
    # One item, HRID = module name, with the fixed registration guid; items
    # under legacy names are removed. Updated in place on reinstall. The
    # title and descriptions come from $Text when given (the payload hook may
    # change them), otherwise from identity.json "registry".
    $identity = Read-ExtensionIdentity
    $hrid = [string]$identity.module_name
    $registration = $identity.registry
    if ($null -eq $Text) { $Text = $registration }
    $doc = Read-ExtensionRegistry $RegistryPath
    $root = $doc.DocumentElement
    $null = Remove-ExtensionRegistryItems $doc @($identity.legacy_names)
    $item = $root.SelectSingleNode("Item[@HRID='$hrid']")
    $oaDate = [DateTime]::Now.ToOADate().ToString([Globalization.CultureInfo]::InvariantCulture)
    if ($null -eq $item) {
        $item = $doc.CreateElement('Item')
        $item.SetAttribute('HRID', $hrid)
        $item.SetAttribute('Guid', $registration.guid)
        foreach ($pair in @(
                @('VaultGuid', ''), @('CreatedBy', $registration.created_by), @('CategoryGuid', $registration.category_guid),
                @('CategoryName', ''), @('ReadMe', ''), @('Help', ''), @('Requirements', ''))) {
            Set-ExtensionXmlChild $doc $item $pair[0] $pair[1]
        }
        [void]$root.AppendChild($item)
    }
    $item.SetAttribute('Guid', $registration.guid)
    Set-ExtensionXmlChild $doc $item 'CreatedBy' $registration.created_by
    $previous = $item.SelectSingleNode('Version')
    $versionChanged = ($null -eq $previous) -or ($previous.InnerText -ne $Version)
    Set-ExtensionXmlChild $doc $item 'Title' $Text.title
    Set-ExtensionXmlChild $doc $item 'ShortDescription' $Text.short_description
    Set-ExtensionXmlChild $doc $item 'LongDescription' $Text.long_description
    Set-ExtensionXmlChild $doc $item 'SmallImage' ''
    Set-ExtensionXmlChild $doc $item 'LargeImage' ''
    Set-ExtensionXmlChild $doc $item 'Version' $Version
    if ($versionChanged -or $null -eq $item.SelectSingleNode('VersionGuid')) {
        Set-ExtensionXmlChild $doc $item 'VersionGuid' ([guid]::NewGuid().ToString().ToUpperInvariant())
        Set-ExtensionXmlChild $doc $item 'ReleasedDate' $oaDate
        Set-ExtensionXmlChild $doc $item 'DateInstalled' $oaDate
    }
    Set-ExtensionXmlChild $doc $item 'ReleaseNotes' ''
    Set-ExtensionXmlChild $doc $item 'Path' $ExtensionPath
    Set-ExtensionXmlChild $doc $item 'Status' '0'
    $platformNode = $item.SelectSingleNode('PlatformVersions')
    if ($null -eq $platformNode) { $platformNode = $doc.CreateElement('PlatformVersions'); [void]$item.AppendChild($platformNode) }
    foreach ($pair in @(@('DXP', $Platform.Dxp), @('EDP', $Platform.Edp), @('MaxDXP', '0.0.0.0'), @('MaxEDP', '0.0.0.0'))) {
        $node = $platformNode.SelectSingleNode($pair[0])
        if ($null -eq $node) { $node = $doc.CreateElement($pair[0]); [void]$platformNode.AppendChild($node) }
        $node.SetAttribute('BuildNumber', $pair[1])
    }
    Save-ExtensionXml $doc $RegistryPath
}

function Remove-ExtensionRegistryItem([string]$RegistryPath) {
    # Removes this extension's item and any under its legacy names; saves only when one was there.
    $identity = Read-ExtensionIdentity
    $doc = Read-ExtensionRegistry $RegistryPath
    if (-not (Remove-ExtensionRegistryItems $doc (@([string]$identity.module_name) + @($identity.legacy_names)))) { return $false }
    Save-ExtensionXml $doc $RegistryPath
    return $true
}

# --- Packages -------------------------------------------------------------------

function Get-ExtensionSha256([string]$Path) {
    return (Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash.ToLowerInvariant()
}

function Test-ExtensionPackage([string]$PackageDir) {
    # A package of this extension: package.json names it, and the module DLL
    # is there. Returns package.json, which says what the package fits.
    $manifestPath = Join-Path $PackageDir 'package.json'
    if (-not (Test-Path -LiteralPath $manifestPath -PathType Leaf)) { throw "Not a package (no package.json): $PackageDir" }
    $manifest = Get-Content -LiteralPath $manifestPath -Raw -Encoding UTF8 | ConvertFrom-Json
    $identity = Read-ExtensionIdentity
    if ($manifest.schema -ne 'altium_extension.package.a0' -or $manifest.module_name -ne $identity.module_name) { throw "Package identity does not match this folder: $PackageDir" }
    if (-not (Test-Path -LiteralPath (Join-Path $PackageDir "$($identity.module_name).dll") -PathType Leaf)) { throw "Package has no $($identity.module_name).dll: $PackageDir" }
    return $manifest
}

function Assert-ExtensionPackageContents([string]$PackageDir) {
    # Checked once, when package.ps1 builds a package: it holds no link that
    # leaves it, and no Altium or other vendor assembly that the host provides.
    $identity = Read-ExtensionIdentity
    $prefix = [IO.Path]::GetFullPath($PackageDir).TrimEnd('\') + '\'
    foreach ($item in Get-ChildItem -LiteralPath $PackageDir -Recurse -Force) {
        $relative = $item.FullName.Substring($prefix.Length)
        if ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) { throw "Package holds a link that leaves the package: $relative" }
        if ($item.PSIsContainer) { continue }
        foreach ($pattern in @($identity.vendor_assemblies)) {
            if ($item.Name -like $pattern) { throw "Package ships a vendor assembly that the host provides: $relative" }
        }
    }
}

# --- Source provenance and committed packages ------------------------------------

function Get-ExtensionLfSha256([string]$Path) {
    # Hash with LF line endings: Git stores these files with LF, but a Windows
    # checkout or a dotnet restore may write CRLF. Latin-1 maps bytes 1:1.
    $latin1 = [Text.Encoding]::GetEncoding(28591)
    $bytes = $latin1.GetBytes($latin1.GetString([IO.File]::ReadAllBytes($Path)).Replace("`r`n", "`n"))
    $sha = [Security.Cryptography.SHA256]::Create()
    try { return -join ($sha.ComputeHash($bytes) | ForEach-Object { $_.ToString('x2') }) } finally { $sha.Dispose() }
}

function Get-ExtensionRelativePath([string]$Path) {
    # Forward-slash path relative to the extension folder; ../ for sources beside it.
    $base = New-Object Uri ([IO.Path]::GetFullPath($script:ExtensionRoot).TrimEnd('\') + '\')
    return [Uri]::UnescapeDataString($base.MakeRelativeUri((New-Object Uri ([IO.Path]::GetFullPath($Path)))).ToString())
}

function Get-ExtensionMissingSources {
    # identity.json "source_paths" this folder lacks. A copy without them still
    # installs its committed packages, but cannot build them (-FromSource).
    $identity = Read-ExtensionIdentity
    return @(@($identity.source_paths) | Where-Object { -not (Test-Path -LiteralPath (Join-Path $script:ExtensionRoot $_)) })
}

function Get-ExtensionSourceItems([string]$Root, [string[]]$SourcePaths) {
    # The full paths of the files under $SourcePaths (relative to $Root). In a
    # git work tree these are the files git tracks or would track, so what it
    # ignores (editor state, virtual environments, caches) never counts; outside
    # one, every file counts.
    foreach ($relative in $SourcePaths) {
        if (-not (Test-Path -LiteralPath (Join-Path $Root $relative))) { throw "identity.json source path '$relative' does not exist." }
    }
    $git = Get-Command git -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($null -ne $git) {
        # Git writes paths as UTF-8 and reports "not a work tree" on stderr.
        $ErrorActionPreference = 'Continue'
        $encoding = [Console]::OutputEncoding
        Push-Location -LiteralPath $Root
        try {
            try { [Console]::OutputEncoding = New-Object Text.UTF8Encoding($false) } catch { }
            $inside = [string](& $git.Source rev-parse --is-inside-work-tree 2>$null)
            if ($LASTEXITCODE -eq 0 -and $inside.Trim() -eq 'true') {
                $listed = & $git.Source --no-optional-locks ls-files -z --cached --others --exclude-standard -- @SourcePaths
                if ($LASTEXITCODE -ne 0) { throw "git ls-files failed in $Root." }
                # Tracked files deleted from the work tree are listed too; they are not sources.
                return @((@($listed) -join '') -split "`0" | Where-Object { $_ -ne '' } |
                    ForEach-Object { Join-Path $Root $_ } | Where-Object { Test-Path -LiteralPath $_ -PathType Leaf })
            }
        }
        finally {
            Pop-Location
            try { [Console]::OutputEncoding = $encoding } catch { }
        }
    }
    return @(foreach ($relative in $SourcePaths) {
        $path = Join-Path $Root $relative
        if (Test-Path -LiteralPath $path -PathType Container) { Get-ChildItem -LiteralPath $path -Recurse -File -Force | ForEach-Object { $_.FullName } }
        else { (Get-Item -LiteralPath $path -Force).FullName }
    })
}

function Get-ExtensionSourceFiles {
    # Everything a package is built from (identity.json "source_paths"). A
    # package records these hashes, so a change to any of them makes it stale.
    $identity = Read-ExtensionIdentity
    $byPath = @{}
    foreach ($file in Get-ExtensionSourceItems $script:ExtensionRoot ([string[]]@($identity.source_paths))) {
        $rel = Get-ExtensionRelativePath $file
        if ($rel -match '(^|/)(bin|obj)/') { continue }
        $byPath[$rel] = Get-ExtensionLfSha256 $file
    }
    $paths = [string[]]@($byPath.Keys)
    [Array]::Sort($paths, [StringComparer]::Ordinal)
    return @($paths | ForEach-Object { [ordered]@{ path = $_; sha256 = $byPath[$_] } })
}

function Test-ExtensionDist {
    # The committed packages: one per identity.json package, each at this
    # folder's version, built on its pinned release ("build_host") from exactly
    # the current source files. This is a build check: update-dist.ps1 and the
    # pull-request workflow run it.
    $identity = Read-ExtensionIdentity
    $dist = Get-ExtensionDistDirectory
    $packages = @($identity.packages)
    $names = @($packages | ForEach-Object { [string]$_.name })
    foreach ($package in $packages) {
        $pinned = [string](Get-ExtensionProperty $package 'build_host')
        if ($pinned -eq '') { throw "Package '$($package.name)' in identity.json has no 'build_host'." }
        if ((ConvertTo-ExtensionReleaseVersion $pinned) -ne $pinned) { throw "Package '$($package.name)' build_host '$pinned' is not major.minor.patch." }
    }
    $current = @{}
    foreach ($file in Get-ExtensionSourceFiles) { $current[$file.path] = $file.sha256 }
    $problems = New-Object System.Collections.Generic.List[string]
    if (Test-Path -LiteralPath $dist -PathType Container) {
        foreach ($extra in Get-ChildItem -LiteralPath $dist -Force | Where-Object { $_.Name -notin $names }) { $problems.Add("dist/$($extra.Name) is not a package in identity.json") }
    }
    foreach ($package in $packages) {
        $name = [string]$package.name
        $directory = Join-Path $dist $name
        if (-not (Test-Path -LiteralPath $directory -PathType Container)) { $problems.Add("dist/$name is missing"); continue }
        try { $manifest = Test-ExtensionPackage $directory }
        catch { $problems.Add("dist/${name}: $($_.Exception.Message)"); continue }
        if ($manifest.package -ne $name -or $manifest.runtime -ne $package.runtime -or [string]$manifest.devexpress -ne [string](Get-ExtensionProperty $package 'devexpress')) { $problems.Add("dist/$name holds package '$($manifest.package)' ($($manifest.runtime))"); continue }
        if ($manifest.version -ne $identity.version) { $problems.Add("dist/$name is version $($manifest.version); identity.json says $($identity.version)"); continue }
        $provenance = Get-Content -LiteralPath (Join-Path $directory 'build-provenance.json') -Raw -Encoding UTF8 | ConvertFrom-Json
        $builtOn = ConvertTo-ExtensionReleaseVersion ([string]$provenance.built_against.version)
        if ($builtOn -ne $package.build_host) { $problems.Add("dist/$name was built on Altium $builtOn; identity.json pins $($package.build_host)"); continue }
        $built = @{}
        foreach ($file in $provenance.source_files) { $built[[string]$file.path] = [string]$file.sha256 }
        $changed = @($current.Keys | Where-Object { -not $built.ContainsKey($_) -or $built[$_] -ne $current[$_] }) + @($built.Keys | Where-Object { -not $current.ContainsKey($_) })
        if ($changed.Count -gt 0) {
            $sorted = [string[]]$changed
            [Array]::Sort($sorted, [StringComparer]::Ordinal)
            $problems.Add("dist/$name is stale: $($changed.Count) source file(s) differ, first $(($sorted | Select-Object -First 3) -join ', ')")
        }
    }
    if ($problems.Count -gt 0) {
        throw "Committed packages are not current ($($problems -join '; ')). Run scripts\build\update-dist.ps1 with every pinned Altium installed."
    }
}

# --- Deployment -----------------------------------------------------------------

function Install-ExtensionPackage {
    # One transaction per host profile: stage the package (and the
    # extension's payload edits) and the registry beside Extensions, swap them
    # in, verify, and roll everything back on any failure. A lock keeps two
    # installs out of one profile. The recovery folder is removed on success
    # and kept, with its path in the error, only when rollback itself fails.
    param(
        [Parameter(Mandatory = $true)][string]$PackageDir,
        [Parameter(Mandatory = $true)][object]$HostInfo,
        [scriptblock]$EditPayload = $null,
        [hashtable]$Options = @{}
    )
    $identity = Read-ExtensionIdentity
    $module = [string]$identity.module_name
    $manifest = Test-ExtensionPackage $PackageDir
    if ($null -eq $HostInfo.Package -or $manifest.package -ne $HostInfo.Package.name) {
        throw "Package '$($manifest.package)' does not fit $($HostInfo.Label) ($($HostInfo.RuntimeTfm), DevExpress '$($HostInfo.DevExpress)')."
    }
    Assert-ExtensionAltiumClosed $HostInfo.Root

    $extensions = [IO.Path]::GetFullPath($HostInfo.Profile.Extensions)
    if (-not (Test-Path -LiteralPath $extensions -PathType Container)) { throw "Profile not initialized: $extensions. Start that Altium once, close it, then retry." }
    $registry = Join-Path $extensions 'ExtensionsRegistry.xml'
    $platform = Get-ExtensionProfilePlatform $registry
    # The installed and legacy folders are moved and deleted whole, so they must hold no links.
    $destination = Join-Path $extensions $module
    Assert-ExtensionPlainPath $destination -Tree
    $legacy = @(@($identity.legacy_names) | Where-Object { $_ -and (Test-Path -LiteralPath (Join-Path $extensions $_)) })
    foreach ($name in $legacy) { Assert-ExtensionPlainPath (Join-Path $extensions $name) -Tree }

    # Lock and recovery live beside Extensions so Altium never discovers them as plugins.
    $profileRoot = Split-Path -Parent $extensions
    $lockPath = Join-Path $profileRoot ".$module.install.lock"
    try { $lock = [IO.File]::Open($lockPath, [IO.FileMode]::OpenOrCreate, [IO.FileAccess]::ReadWrite, [IO.FileShare]::None) }
    catch { throw "Another $($identity.product) install into '$profileRoot' is running ($lockPath is locked)." }
    try {
        $registryHash = Get-ExtensionSha256 $registry
        $recovery = Join-Path $profileRoot (".$module-recovery-" + [guid]::NewGuid().ToString('N'))
        New-Item -ItemType Directory -Path $recovery | Out-Null
        $staged = Join-Path $recovery 'new-extension'
        $stagedRegistry = Join-Path $recovery 'registry.new.xml'
        $previousRegistry = Join-Path $recovery 'registry.before.xml'
        $backup = Join-Path $recovery 'previous-extension'
        $movedLegacy = New-Object System.Collections.Generic.List[string]
        $movedOld = $false; $installedNew = $false; $installedRegistry = $false
        try {
            Copy-Item -LiteralPath $registry -Destination $previousRegistry
            Copy-Item -LiteralPath $registry -Destination $stagedRegistry
            Copy-Item -LiteralPath $PackageDir -Destination $staged -Recurse
            $text = [pscustomobject]@{ title = $identity.registry.title; short_description = $identity.registry.short_description; long_description = $identity.registry.long_description }
            if ($null -ne $EditPayload) {
                $previous = if (Test-Path -LiteralPath $destination) { $destination } else { '' }
                & $EditPayload ([pscustomobject]@{ Package = $PackageDir; Manifest = $manifest; Staged = $staged; Previous = $previous; Host = $HostInfo; Registry = $text; Options = $Options })
            }
            Update-ExtensionRegistry $stagedRegistry $destination $platform $manifest.version $text
            Assert-ExtensionAltiumClosed $HostInfo.Root
            if ((Get-ExtensionSha256 $registry) -ne $registryHash) { throw 'The Altium extension registry changed during install. Close Altium and retry.' }
            foreach ($name in $legacy) { Move-Item -LiteralPath (Join-Path $extensions $name) -Destination (Join-Path $recovery "legacy-$name"); $movedLegacy.Add($name) }
            if (Test-Path -LiteralPath $destination) { Move-Item -LiteralPath $destination -Destination $backup; $movedOld = $true }
            Move-Item -LiteralPath $staged -Destination $destination; $installedNew = $true
            [IO.File]::Replace($stagedRegistry, $registry, (Join-Path $recovery 'registry.replaced.xml')); $installedRegistry = $true
            if (-not (Test-Path -LiteralPath (Join-Path $destination "$module.dll") -PathType Leaf)) { throw 'Installed extension is missing its DLL.' }
            $check = New-Object Xml.XmlDocument; $check.XmlResolver = $null; $check.Load($registry)
            $entry = $check.SelectSingleNode("/Extensions/Item[@HRID='$module']")
            if ($null -eq $entry -or $entry.SelectSingleNode('Path').InnerText -ne $destination) { throw 'Installed registry entry does not point at the extension.' }
        }
        catch {
            $failure = $_
            try {
                if ($installedRegistry) {
                    $restore = Join-Path $recovery 'registry.restore.xml'
                    Copy-Item -LiteralPath $previousRegistry -Destination $restore
                    [IO.File]::Replace($restore, $registry, (Join-Path $recovery 'registry.failed.xml'))
                }
                if ($installedNew) { Move-Item -LiteralPath $destination -Destination (Join-Path $recovery 'failed-extension') }
                if ($movedOld) { Move-Item -LiteralPath $backup -Destination $destination }
                foreach ($name in $movedLegacy) { Move-Item -LiteralPath (Join-Path $recovery "legacy-$name") -Destination (Join-Path $extensions $name) }
            }
            catch {
                throw "Install failed: $($failure.Exception.Message). AUTOMATIC RECOVERY ALSO FAILED: $($_.Exception.Message). Recover by hand from '$recovery'."
            }
            Remove-Item -LiteralPath $recovery -Recurse -Force -ErrorAction SilentlyContinue
            throw "Install failed and was rolled back: $($failure.Exception.Message)"
        }
        # The install is complete; a recovery folder something still holds open is only left over.
        try { Remove-Item -LiteralPath $recovery -Recurse -Force }
        catch { Write-Warning "Installed, but the recovery folder '$recovery' could not be removed ($($_.Exception.Message)); delete it by hand." }
    }
    finally {
        $lock.Dispose()
        Remove-Item -LiteralPath $lockPath -Force -ErrorAction SilentlyContinue
    }
    return $destination
}

function Uninstall-Extension([object]$HostInfo) {
    # Removes the extension folder and registry item, and any under legacy names.
    $identity = Read-ExtensionIdentity
    Assert-ExtensionAltiumClosed $HostInfo.Root
    $extensions = $HostInfo.Profile.Extensions
    $registry = Join-Path $extensions 'ExtensionsRegistry.xml'
    $removedEntry = $false
    if (Test-Path -LiteralPath $registry -PathType Leaf) { $removedEntry = Remove-ExtensionRegistryItem $registry }
    $removedFiles = $false
    foreach ($name in @([string]$identity.module_name) + @($identity.legacy_names)) {
        if (-not $name) { continue }
        $folder = Join-Path $extensions $name
        if (Test-Path -LiteralPath $folder) {
            Assert-ExtensionPlainPath $folder -Tree
            Remove-Item -LiteralPath $folder -Recurse -Force
            $removedFiles = $true
        }
    }
    return [pscustomobject]@{ Registry = $removedEntry; Files = $removedFiles }
}

Export-ModuleMember -Function *-Extension*
