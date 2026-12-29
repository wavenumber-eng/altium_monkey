<#
.SYNOPSIS
Host-free tests for the shared install functions: package choice, the release
table, pinned build hosts, packages, the extension registry, host profiles,
the install transaction and the build check of the committed packages. No real
Altium installation or profile is read or changed; fake ones live in a
temporary folder.
#>
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$extensionModule = Import-Module (Join-Path (Split-Path -Parent $PSScriptRoot) 'scripts\AltiumExtension.psm1') -Force -PassThru

$failures = New-Object System.Collections.Generic.List[string]
$passed = 0
function Test-Case([string]$Name, [scriptblock]$Body) {
    try { & $Body; $script:passed++ }
    catch { $script:failures.Add("$Name : $($_.Exception.Message)") }
}
function Assert-True([bool]$Condition, [string]$Message) { if (-not $Condition) { throw $Message } }
function Assert-Throws([scriptblock]$Body, [string]$Pattern) {
    try { & $Body } catch { if ($_.Exception.Message -match $Pattern) { return }; throw "Wrong error: $($_.Exception.Message)" }
    throw "Expected an error matching '$Pattern'."
}

$scratch = Join-Path ([IO.Path]::GetTempPath()) ('altium-extension-installer-tests-' + [guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $scratch | Out-Null
$identity = Read-ExtensionIdentity
$module = [string]$identity.module_name
$utf8 = New-Object Text.UTF8Encoding($false)

# Package sets shaped like the two kinds of extension: runtime only, and runtime plus DevExpress.
$byRuntime = @(
    [pscustomobject]@{ name = 'net8.0'; runtime = 'net8.0'; framework = 'net8.0-windows'; build_host = '26.1.1' },
    [pscustomobject]@{ name = 'net10.0'; runtime = 'net10.0'; framework = 'net10.0-windows'; build_host = '26.12.2' })
$byDevExpress = @(
    [pscustomobject]@{ name = 'net6.0-dx24.1'; runtime = 'net6.0'; framework = 'net6.0-windows'; devexpress = '24.1'; build_host = '25.8.1' },
    [pscustomobject]@{ name = 'net8.0-dx24.1'; runtime = 'net8.0'; framework = 'net8.0-windows'; devexpress = '24.1'; build_host = '26.1.1' },
    [pscustomobject]@{ name = 'net8.0-dx25.2'; runtime = 'net8.0'; framework = 'net8.0-windows'; devexpress = '25.2'; build_host = '26.9.1' },
    [pscustomobject]@{ name = 'net10.0-dx25.2'; runtime = 'net10.0'; framework = 'net10.0-windows'; devexpress = '25.2'; build_host = '26.12.2' })
function New-TestIdentity([object[]]$Packages) {
    return [pscustomobject]@{ supported_products = @('Altium Designer', 'Altium Designer Develop'); packages = $Packages }
}

# An Altium-style registry: indented items, as Altium writes them, plus one single-line item.
$registryText = @"
<?xml version="1.0" encoding="utf-8"?>
<Extensions>
  <Item HRID="Draftsman" Guid="11111111-1111-1111-1111-111111111111">
    <Version>1.0</Version>
    <PlatformVersions>
      <DXP BuildNumber="1.0.16.66" />
      <EDP BuildNumber="10.0.16.66" />
    </PlatformVersions>
  </Item>
  <Item HRID="IPC2581" Guid="22222222-2222-2222-2222-222222222222">
    <Version>1.0</Version>
    <PlatformVersions>
      <DXP BuildNumber="1.0.16.66" />
      <EDP BuildNumber="10.0.16.66" />
    </PlatformVersions>
  </Item>
<Item HRID="Other" Guid="33333333-3333-3333-3333-333333333333"><PlatformVersions><DXP BuildNumber="9.9.9.9" /><EDP BuildNumber="9.9.9.9" /></PlatformVersions></Item></Extensions>
"@

function New-FixtureRegistry([string]$Path = '') {
    if ($Path -eq '') { $Path = Join-Path $scratch ('registry-' + [guid]::NewGuid().ToString('N') + '.xml') }
    [IO.File]::WriteAllText($Path, $registryText, $utf8)
    return $Path
}

function New-FixturePackage([string]$Package = 'net10.0') {
    $dir = Join-Path $scratch ('package-' + [guid]::NewGuid().ToString('N'))
    New-Item -ItemType Directory -Path (Join-Path $dir 'sub') | Out-Null
    [IO.File]::WriteAllText((Join-Path $dir "$module.dll"), 'dll', $utf8)
    [IO.File]::WriteAllText((Join-Path $dir 'sub\data.txt'), 'data', $utf8)
    $manifest = [ordered]@{ schema = 'altium_extension.package.a0'; module_name = $module; version = '2026.1.1.0'; package = $Package; runtime = 'net10.0'; devexpress = '' }
    [IO.File]::WriteAllText((Join-Path $dir 'package.json'), ($manifest | ConvertTo-Json -Depth 5), $utf8)
    return $dir
}

function Remove-FixtureLink([string]$Path) {
    # Removes a junction itself, never what it points at.
    if ($Path -and (Test-Path -LiteralPath $Path)) { [IO.Directory]::Delete($Path, $false) }
}

try {
    # --- Package choice ----------------------------------------------------------
    Test-Case "a host's runtime alone picks a runtime-only package" {
        $id = New-TestIdentity $byRuntime
        Assert-True ((Resolve-ExtensionHostPackage 'Altium Designer' '26.3.0.6' 'net8.0' '24.1' $id).Package.name -eq 'net8.0') '26.3'
        Assert-True ((Resolve-ExtensionHostPackage 'Altium Designer Develop' '26.10.1.6' 'net8.0' '25.2' $id).Package.name -eq 'net8.0') 'Develop 26.10.1'
        Assert-True ((Resolve-ExtensionHostPackage 'Altium Designer Develop' '26.12.2.8' 'net10.0' '25.2' $id).Package.name -eq 'net10.0') 'Develop 26.12.2'
        Assert-True ((Resolve-ExtensionHostPackage 'Altium Designer' '25.8.1.18' 'net6.0' '24.1' $id).Problem -eq 'no package for net6.0 with DevExpress 24.1') 'AD25'
    }
    Test-Case "a host's runtime and DevExpress family pick the package" {
        $id = New-TestIdentity $byDevExpress
        foreach ($case in @(
                @('25.8.1.18', 'net6.0', '24.1', 'net6.0-dx24.1'), @('26.1.1.7', 'net8.0', '24.1', 'net8.0-dx24.1'), @('26.8.1.31', 'net8.0', '24.1', 'net8.0-dx24.1'),
                @('26.9.1.10', 'net8.0', '25.2', 'net8.0-dx25.2'), @('26.12.2.9', 'net10.0', '25.2', 'net10.0-dx25.2'))) {
            $fit = Resolve-ExtensionHostPackage 'Altium Designer' $case[0] $case[1] $case[2] $id
            Assert-True ($null -ne $fit.Package -and $fit.Package.name -eq $case[3]) "$($case[0]) got '$($fit.Problem)'"
        }
        Assert-True ((Resolve-ExtensionHostPackage 'Altium Designer' '26.9.1.10' 'net8.0' '' $id).Problem -eq 'no package for net8.0') 'a host without DevExpress'
        Assert-True ((Resolve-ExtensionHostPackage 'Altium Designer' '26.9.1.10' 'net8.0' '23.2' $id).Problem -match 'DevExpress 23.2') 'an unknown family'
    }
    Test-Case 'a release missing from the table installs by its own runtime and DevExpress' {
        $fit = Resolve-ExtensionHostPackage 'Altium Designer' '27.1.0.3' 'net10.0' '25.2' (New-TestIdentity $byDevExpress)
        Assert-True ($fit.Package.name -eq 'net10.0-dx25.2') "got '$($fit.Problem)'"
        Assert-True ($null -eq (Get-ExtensionRelease '27.1.0.3')) 'release 27.1.0 is in the table'
    }
    Test-Case 'Altium Designer Agile, Altium Agile, and Altium Designer Enterprise resolve packages' {
        $id = New-TestIdentity $byRuntime
        $dxId = New-TestIdentity $byDevExpress
        foreach ($edition in @('Altium Designer', 'Altium Designer Develop', 'Altium Designer Agile', 'Altium Agile', 'Altium Designer Enterprise', 'Altium Agile Pro')) {
            Assert-True (Test-ExtensionSupportedProduct $edition $id) "expected '$edition' to be supported"
            $fit = Resolve-ExtensionHostPackage $edition '26.12.2.8' 'net10.0' '25.2' $id
            Assert-True ($null -ne $fit.Package -and $fit.Package.name -eq 'net10.0') "$edition net10.0 got '$($fit.Problem)'"
            $dxFit = Resolve-ExtensionHostPackage $edition '26.9.1.10' 'net8.0' '25.2' $dxId
            Assert-True ($null -ne $dxFit.Package -and $dxFit.Package.name -eq 'net8.0-dx25.2') "$edition net8.0-dx25.2 got '$($dxFit.Problem)'"
        }
    }
    Test-Case 'other products, bad versions and missing runtimes get no package' {
        $id = New-TestIdentity $byRuntime
        foreach ($rejected in @('Something Else', 'CircuitStudio', 'Altium Nexus', 'CircuitMaker', '', '   ', 'Altium Designer/Evil', 'Altium Designer\Evil', 'Altium Designer ..')) {
            Assert-True (-not (Test-ExtensionSupportedProduct $rejected $id)) "expected '$rejected' to be rejected"
            Assert-True ((Resolve-ExtensionHostPackage $rejected '26.0.0.0' 'net8.0' '' $id).Problem -match 'unsupported product') "rejected product '$rejected'"
        }
        Assert-True ((Resolve-ExtensionHostPackage 'Altium Designer' '' 'net8.0' '' $id).Problem -match 'unsupported product') 'no version'
        Assert-True ((Resolve-ExtensionHostPackage 'Altium Designer' '26.5.0.11' '' '' $id).Problem -match 'runtimeconfig') 'no runtime'
        Assert-True ((Resolve-ExtensionHostPackage 'Altium Designer' '26.5.0.11' 'net9.0' '' $id).Problem -eq 'no package for net9.0') 'a runtime we do not build for'
    }
    Test-Case 'package lists that could fit one host twice are refused' {
        Assert-True (Test-ExtensionPackageList $byRuntime) 'runtime-only list'
        Assert-True (Test-ExtensionPackageList $byDevExpress) 'DevExpress list'
        $twice = @($byDevExpress[1], [pscustomobject]@{ name = 'net8.0'; runtime = 'net8.0'; framework = 'net8.0-windows'; build_host = '26.1.1' })
        Assert-Throws { Test-ExtensionPackageList $twice } 'would both fit'
        Assert-Throws { Test-ExtensionPackageList @($byRuntime[0], $byRuntime[0]) } 'twice'
        Assert-Throws { Test-ExtensionPackageList @([pscustomobject]@{ name = 'x'; runtime = 'net8.0'; build_host = '26.1.1' }) } "no 'framework'"
        # The pinned build host is a build fact; the install does not read it.
        Assert-True (Test-ExtensionPackageList @([pscustomobject]@{ name = 'x'; runtime = 'net8.0'; framework = 'net8.0-windows' })) 'a package without a build host'
    }

    # --- Release table -------------------------------------------------------------
    Test-Case 'release table rows are unique and in release order' {
        $releases = @(Read-ExtensionReleases)
        Assert-True ($releases.Count -gt 0) 'no rows'
        for ($i = 1; $i -lt $releases.Count; $i++) {
            Assert-True ([version]$releases[$i - 1].version -lt [version]$releases[$i].version) "$($releases[$i - 1].version) before $($releases[$i].version)"
        }
        foreach ($row in $releases) {
            Assert-True ((ConvertTo-ExtensionRuntime $row.dotnet) -match '^net\d+\.\d+$') "$($row.version) dotnet '$($row.dotnet)'"
            Assert-True ((ConvertTo-ExtensionDevExpressFamily $row.devexpress) -match '^\d+\.\d+$') "$($row.version) devexpress '$($row.devexpress)'"
        }
    }
    Test-Case "each package's pinned build host is a release the package fits" {
        $releases = @(Read-ExtensionReleases)
        foreach ($package in @($identity.packages)) {
            $row = Get-ExtensionRelease $package.build_host $releases
            Assert-True ($null -ne $row) "build_host $($package.build_host) of $($package.name) is not in altium-releases.json"
            $fit = Select-ExtensionPackage @($identity.packages) (ConvertTo-ExtensionRuntime $row.dotnet) (ConvertTo-ExtensionDevExpressFamily $row.devexpress)
            Assert-True ($null -ne $fit -and $fit.name -eq $package.name) "release $($row.version) does not fit $($package.name)"
        }
    }
    Test-Case 'release versions and facts convert as the hosts report them' {
        Assert-True ((ConvertTo-ExtensionReleaseVersion '26.10.1.6') -eq '26.10.1') '4-part'
        Assert-True ((ConvertTo-ExtensionReleaseVersion '26.10.1') -eq '26.10.1') '3-part'
        Assert-True ((ConvertTo-ExtensionReleaseVersion '26.10') -eq '') '2-part'
        Assert-True ((ConvertTo-ExtensionReleaseVersion 'x') -eq '') 'text'
        Assert-True ((ConvertTo-ExtensionRuntime '10.0.10') -eq 'net10.0') 'runtime'
        Assert-True ((ConvertTo-ExtensionDevExpressFamily '24.1.7') -eq '24.1') 'DevExpress'
        Assert-True ((Get-ExtensionRelease '26.12.2.8').dotnet -eq '10.0.10') 'Develop build of 26.12.2'
    }
    Test-Case 'coverage lists the releases each package fits' {
        $releases = @(
            [pscustomobject]@{ version = '25.8.1'; dotnet = '6.0.30'; devexpress = '24.1.5' },
            [pscustomobject]@{ version = '26.1.1'; dotnet = '8.0.15'; devexpress = '24.1.5' },
            [pscustomobject]@{ version = '26.9.1'; dotnet = '8.0.15'; devexpress = '25.2.7' },
            [pscustomobject]@{ version = '26.12.2'; dotnet = '10.0.10'; devexpress = '25.2.7' })
        $runtime = @(Get-ExtensionCoverage $byRuntime $releases)
        Assert-True (($runtime[0].Releases -join ',') -eq '26.1.1,26.9.1' -and ($runtime[1].Releases -join ',') -eq '26.12.2') 'runtime-only coverage'
        $dx = @(Get-ExtensionCoverage $byDevExpress $releases)
        Assert-True ((@($dx | ForEach-Object { $_.Releases -join ',' }) -join '|') -eq '25.8.1|26.1.1|26.9.1|26.12.2') 'DevExpress coverage'
    }

    # --- Build hosts ---------------------------------------------------------------
    function New-HostFact([string]$Version, [object]$Package, [string]$Product = 'Altium Designer', [string]$Problem = '') {
        return [pscustomobject]@{ Version = $Version; Product = $Product; Root = "C:\Altium\$Product $Version"; Package = $Package; Supported = ($Problem -eq ''); Problem = $Problem }
    }
    Test-Case 'a package builds on exactly its pinned release' {
        $hosts = @((New-HostFact '26.3.0.6' $byRuntime[0]), (New-HostFact '26.1.1.7' $byRuntime[0]), (New-HostFact '26.12.2.8' $byRuntime[1] 'Altium Designer Develop'))
        Assert-True ((Get-ExtensionBuildHost $byRuntime[0] $hosts).Version -eq '26.1.1.7') 'net8.0 not on 26.1.1'
        Assert-True ((Get-ExtensionBuildHost $byRuntime[1] $hosts).Version -eq '26.12.2.8') 'net10.0 not on Develop 26.12.2'
        $both = $hosts + @(New-HostFact '26.12.2.9' $byRuntime[1])
        Assert-True ((Get-ExtensionBuildHost $byRuntime[1] $both).Product -eq 'Altium Designer') 'two editions of one release do not choose the same way every time'
    }
    Test-Case 'a missing or mismatched build host fails and says why' {
        $hosts = @((New-HostFact '26.3.0.6' $byRuntime[0]))
        Assert-Throws { Get-ExtensionBuildHost $byRuntime[0] $hosts } 'Altium 26\.1\.1, which is not installed'
        $wrong = @((New-HostFact '26.9.1.10' $byDevExpress[1]))
        Assert-Throws { Get-ExtensionBuildHost $byDevExpress[2] $wrong } "cannot build dist/net8.0-dx25.2: it fits package 'net8.0-dx24.1'"
        $broken = @((New-HostFact '26.1.1.7' $null 'Altium Designer' 'no profile'))
        Assert-Throws { Get-ExtensionBuildHost $byRuntime[0] $broken } 'no profile'
    }

    # --- Packages ------------------------------------------------------------------
    Test-Case 'a well-formed package verifies' {
        $manifest = Test-ExtensionPackage (New-FixturePackage)
        Assert-True ($manifest.package -eq 'net10.0') 'package not read'
    }
    Test-Case 'a folder without package.json, or for another extension, is not a package' {
        $dir = New-FixturePackage
        $manifestPath = Join-Path $dir 'package.json'
        $other = Get-Content -LiteralPath $manifestPath -Raw | ConvertFrom-Json
        $other.module_name = 'another-module'
        [IO.File]::WriteAllText($manifestPath, ($other | ConvertTo-Json -Depth 5), $utf8)
        Assert-Throws { Test-ExtensionPackage $dir } 'does not match this folder'
        Remove-Item -LiteralPath $manifestPath
        Assert-Throws { Test-ExtensionPackage $dir } 'Not a package'
    }
    Test-Case 'a package without the module DLL is refused' {
        $dir = New-FixturePackage
        Remove-Item -LiteralPath (Join-Path $dir "$module.dll")
        Assert-Throws { Test-ExtensionPackage $dir } "no $([regex]::Escape($module)).dll"
    }
    Test-Case 'a built package that ships a vendor assembly is refused' {
        Assert-ExtensionPackageContents (New-FixturePackage)
        foreach ($pattern in @($identity.vendor_assemblies)) {
            $dir = New-FixturePackage
            [IO.File]::WriteAllText((Join-Path $dir ('sub\' + $pattern.Replace('*', 'Fixture'))), 'vendor', $utf8)
            Assert-Throws { Assert-ExtensionPackageContents $dir } 'vendor assembly'
        }
    }
    Test-Case 'a built package that holds a link is refused' {
        $dir = New-FixturePackage
        $elsewhere = Join-Path $scratch ('elsewhere-' + [guid]::NewGuid().ToString('N'))
        New-Item -ItemType Directory -Path $elsewhere | Out-Null
        $link = Join-Path $dir 'sub\linked'
        New-Item -ItemType Junction -Path $link -Target $elsewhere | Out-Null
        try { Assert-Throws { Assert-ExtensionPackageContents $dir } 'link that leaves the package' }
        finally { Remove-FixtureLink $link }
    }

    # --- Extension registry ----------------------------------------------------------
    Test-Case "the platform versions are Altium's extension-template minimums" {
        $platform = Get-ExtensionProfilePlatform (New-FixtureRegistry)
        Assert-True ($platform.Dxp -eq '1.0.6.0' -and $platform.Edp -eq '10.0.6.0') "got $($platform.Dxp)/$($platform.Edp)"
    }
    Test-Case 'a profile with no majority pair, or no other extensions, still installs' {
        $path = Join-Path $scratch 'mixed.xml'
        foreach ($body in @('<?xml version="1.0" encoding="utf-8"?><Extensions><Item HRID="A"><PlatformVersions><DXP BuildNumber="1.0.0.1" /><EDP BuildNumber="1.0.0.1" /></PlatformVersions></Item><Item HRID="B"><PlatformVersions><DXP BuildNumber="1.0.0.2" /><EDP BuildNumber="1.0.0.2" /></PlatformVersions></Item></Extensions>',
                '<?xml version="1.0" encoding="utf-8"?><Extensions></Extensions>')) {
            [IO.File]::WriteAllText($path, $body, $utf8)
            $platform = Get-ExtensionProfilePlatform $path
            Assert-True ($platform.Dxp -eq '1.0.6.0' -and $platform.Edp -eq '10.0.6.0') "got $($platform.Dxp)/$($platform.Edp)"
        }
    }
    Test-Case 'an uninitialized profile is still refused' {
        Assert-Throws { Get-ExtensionProfilePlatform (Join-Path $scratch 'missing.xml') } 'not initialized'
        $path = Join-Path $scratch 'wrong-root.xml'
        [IO.File]::WriteAllText($path, '<?xml version="1.0" encoding="utf-8"?><Wrong />', $utf8)
        Assert-Throws { Get-ExtensionProfilePlatform $path } 'Invalid extension registry root'
    }
    Test-Case 'install then uninstall leaves the registry byte-identical' {
        $path = New-FixtureRegistry
        $before = Get-ExtensionSha256 $path
        $platform = Get-ExtensionProfilePlatform $path
        Update-ExtensionRegistry $path "C:\Profile\Extensions\$module" $platform '2026.1.1.0'
        $doc = New-Object Xml.XmlDocument; $doc.Load($path)
        $item = $doc.SelectSingleNode("/Extensions/Item[@HRID='$module']")
        Assert-True ($null -ne $item) 'item not added'
        Assert-True ($item.GetAttribute('Guid') -eq $identity.registry.guid) 'wrong registration guid'
        $platformValues = @('DXP', 'EDP', 'MaxDXP', 'MaxEDP' | ForEach-Object { $item.SelectSingleNode("PlatformVersions/$_").GetAttribute('BuildNumber') }) -join ','
        Assert-True ($platformValues -eq '1.0.6.0,10.0.6.0,0.0.0.0,0.0.0.0') "wrong platform versions $platformValues"
        Assert-True ($item.SelectSingleNode('Version').InnerText -eq '2026.1.1.0') 'wrong version'
        Assert-True (Remove-ExtensionRegistryItem $path) 'item not removed'
        Assert-True ((Get-ExtensionSha256 $path) -eq $before) 'registry bytes changed'
        Assert-True (-not (Remove-ExtensionRegistryItem $path)) 'removing an absent item reported a removal'
    }
    Test-Case 'reinstalling keeps one item with the fixed guid, and a new version gets a new version guid' {
        $path = New-FixtureRegistry
        $platform = Get-ExtensionProfilePlatform $path
        $read = { $d = [xml](Get-Content -LiteralPath $path -Raw); @($d.SelectNodes("//Item[@HRID='$module']")) }
        Update-ExtensionRegistry $path 'C:\x' $platform '2026.1.1.0'
        $first = @(& $read)[0].VersionGuid
        # An older install wrote a random guid; reinstalling updates it in place.
        $doc = New-Object Xml.XmlDocument; $doc.PreserveWhitespace = $true; $doc.Load($path)
        $doc.SelectSingleNode("//Item[@HRID='$module']").SetAttribute('Guid', [guid]::NewGuid().ToString())
        $doc.Save($path)
        Update-ExtensionRegistry $path 'C:\x' $platform '2026.1.1.0'
        $items = @(& $read)
        Assert-True ($items.Count -eq 1 -and $items[0].Guid -eq $identity.registry.guid) 'reinstall did not restore the fixed guid in place'
        Assert-True ($items[0].VersionGuid -eq $first) 'same version changed the version guid'
        Update-ExtensionRegistry $path 'C:\x' $platform '2026.1.2.0'
        Assert-True (@(& $read)[0].VersionGuid -ne $first) 'new version kept the version guid'
    }
    Test-Case 'items under legacy names are removed on install and uninstall' {
        foreach ($legacy in @($identity.legacy_names)) {
            $path = New-FixtureRegistry
            $doc = New-Object Xml.XmlDocument; $doc.PreserveWhitespace = $true; $doc.Load($path)
            $old = $doc.CreateElement('Item'); $old.SetAttribute('HRID', $legacy); [void]$doc.DocumentElement.AppendChild($old); $doc.Save($path)
            Update-ExtensionRegistry $path 'C:\x' (Get-ExtensionProfilePlatform $path) '2026.1.1.0'
            Assert-True ($null -eq ([xml](Get-Content -LiteralPath $path -Raw)).SelectSingleNode("//Item[@HRID='$legacy']")) "legacy item $legacy kept"
        }
    }

    # --- Hosts and profiles --------------------------------------------------------
    # Fake installs: an X2.exe without version metadata is listed but unsupported.
    function New-FixtureHost([string]$Parent, [string]$Name, [string]$Application, [string]$Id) {
        $root = Join-Path $Parent $Name
        New-Item -ItemType Directory -Path (Join-Path $root 'System\DotNet\DevExpress.Wpf') -Force | Out-Null
        [IO.File]::WriteAllText((Join-Path $root 'X2.exe'), 'not a real executable', $utf8)
        [IO.File]::WriteAllText((Join-Path $root 'System\PrefFolder.ini'), "[Preference Location]`r`nUniqueID={$Id}`r`nApplication=$Application`r`n", $utf8)
        return $root
    }
    Test-Case 'hosts registered outside Program Files are found once' {
        $programFiles = Join-Path $scratch 'program files altium'
        $elsewhere = Join-Path $scratch 'elsewhere'
        $idA = '00000000-0000-0000-0000-00000000000a'
        $idB = '00000000-0000-0000-0000-00000000000b'
        $inside = New-FixtureHost $programFiles 'Altium26' "Altium\Altium Designer {$idA}" $idA
        $outside = New-FixtureHost $elsewhere 'Altium Designer' "Altium\Altium Designer Develop {$idB}" $idB
        $registrations = @(
            [pscustomobject]@{ InstallPath = $inside.ToUpperInvariant() },
            [pscustomobject]@{ InstallPath = "$outside\" },
            [pscustomobject]@{ InstallPath = (Join-Path $scratch 'removed install') })
        $hosts = @(Get-ExtensionHosts $registrations $programFiles)
        $roots = @($hosts | ForEach-Object { $_.Root.TrimEnd('\') })
        Assert-True ($hosts.Count -eq 2) "expected 2 hosts, got $($hosts.Count): $($roots -join '; ')"
        Assert-True ($roots -contains $outside) 'registered host outside Program Files missing'
        Assert-True (@($hosts | Where-Object { $_.Supported }).Count -eq 0) 'a fake X2.exe was treated as supported'
        $outsideHost = @($hosts | Where-Object { $_.Root.TrimEnd('\') -eq $outside })[0]
        Assert-True ($outsideHost.Profile.Name -eq "Altium Designer Develop {$idB}") 'profile not read for the registered host'
        Assert-True (@(Select-ExtensionHosts $hosts $outside).Count -eq 1) '-AltiumRoot did not select the host'
        Assert-Throws { Select-ExtensionHosts $hosts $outside -SupportedOnly } 'unsupported product'
        Assert-Throws { Select-ExtensionHosts $hosts (Join-Path $scratch 'nowhere') } 'No Altium installation'
    }
    Test-Case 'PrefFolder.ini accepts Altium Designer/Agile tier profiles and rejects unsafe Application values' {
        $prefParent = Join-Path $scratch 'pref-editions'
        $idGood = '00000000-0000-0000-0000-0000000000c1'
        $idOther = '00000000-0000-0000-0000-0000000000c2'
        foreach ($edition in @('Altium Designer', 'Altium Designer Develop', 'Altium Designer Agile', 'Altium Agile', 'Altium Designer Enterprise')) {
            $app = "Altium\$edition {$idGood}"
            $hostDir = New-FixtureHost $prefParent ($edition -replace ' ', '_') $app $idGood
            $profile = Get-ExtensionHostProfile $hostDir
            Assert-True ($profile.Name -eq "$edition {$idGood}") "expected '$edition {$idGood}', got '$($profile.Name)'"
            Assert-True ($profile.Guid -eq $idGood.ToUpperInvariant()) "wrong guid for $edition"
        }
        $badCases = @(
            @{ Label = 'traversal'; App = "Altium\..\Evil {$idGood}"; Id = $idGood; Pattern = 'Unsupported profile Application' },
            @{ Label = 'dotdot-in-name'; App = "Altium\Altium Designer .. {$idGood}"; Id = $idGood; Pattern = 'Unsupported profile Application' },
            @{ Label = 'security-suffix'; App = "Altium\Altium Designer {$idGood}_Security"; Id = $idGood; Pattern = 'Unsupported profile Application' },
            @{ Label = 'security-token'; App = "Altium\Altium Designer _Security {$idGood}"; Id = $idGood; Pattern = 'Unsupported profile Application' },
            @{ Label = 'nested-segment'; App = "Altium\Altium Designer\Sub {$idGood}"; Id = $idGood; Pattern = 'Unsupported profile Application' },
            @{ Label = 'unrelated-product'; App = "Altium\CircuitStudio {$idGood}"; Id = $idGood; Pattern = 'Unsupported profile Application' },
            @{ Label = 'mismatched-guid'; App = "Altium\Altium Designer Agile {$idOther}"; Id = $idGood; Pattern = 'Application and UniqueID disagree' }
        )
        foreach ($bad in $badCases) {
            $badDir = New-FixtureHost $prefParent ("bad-" + $bad.Label) $bad.App $bad.Id
            Assert-Throws { Get-ExtensionHostProfile $badDir } $bad.Pattern
        }
    }
    Test-Case 'explicit -AltiumRoot probes custom directories and reports specific skip reasons' {
        $root = Join-Path $scratch 'custom-altium-root'
        $copy = Join-Path $root 'extension'
        $programFiles = Join-Path $root 'empty-program-files'
        $programData = Join-Path $root 'program-data'
        $customParent = Join-Path $root 'custom-installs'
        New-Item -ItemType Directory -Path (Join-Path $copy 'scripts'), (Join-Path $copy 'dist'), $programFiles, $programData -Force | Out-Null
        foreach ($relative in @('install.ps1', 'uninstall.ps1', 'status.ps1', 'altium-releases.json', 'scripts\AltiumExtension.psm1')) {
            Copy-Item -LiteralPath (Join-Path (Get-ExtensionRoot) $relative) -Destination (Join-Path $copy $relative)
        }
        $copyIdentity = Get-Content -LiteralPath (Join-Path (Get-ExtensionRoot) 'identity.json') -Raw | ConvertFrom-Json
        $copyIdentity.supported_products = @('Altium Designer', 'Altium Designer Develop', 'Altium Designer Agile', 'Altium Agile')
        $copyIdentity.packages = @([ordered]@{ name = 'net10.0'; runtime = 'net10.0'; framework = 'net10.0-windows' })
        [IO.File]::WriteAllText((Join-Path $copy 'identity.json'), ($copyIdentity | ConvertTo-Json -Depth 8), $utf8)
        [IO.File]::WriteAllText((Join-Path $copy 'scripts\extension-hooks.ps1'), @'
function Invoke-BeforeExtensionInstall($Context) { }
function Edit-ExtensionPayload($Context) { }
function Invoke-AfterExtensionInstall($Context) { }
function Write-ExtensionStatus($Context) { }
'@, $utf8)
        Move-Item -LiteralPath (New-FixturePackage) -Destination (Join-Path $copy 'dist\net10.0')

        $agileX2 = Join-Path $root 'AgileX2.exe'
        Add-Type -OutputAssembly $agileX2 -OutputType ConsoleApplication -TypeDefinition @'
[assembly: System.Reflection.AssemblyProduct("Altium Designer Agile")]
[assembly: System.Reflection.AssemblyFileVersion("26.12.2.8")]
public static class AgileTestHost { public static void Main() { } }
'@
        $agileId = '00000000-0000-0000-0000-0000000000d1'
        $customHost = New-FixtureHost $customParent 'MyAgileFolder' "Altium\Altium Designer Agile {$agileId}" $agileId
        Copy-Item -LiteralPath $agileX2 -Destination (Join-Path $customHost 'X2.exe') -Force
        [IO.File]::WriteAllText((Join-Path $customHost 'X2.runtimeconfig.json'), '{"runtimeOptions":{"tfm":"net10.0"}}', $utf8)

        $probed = @(Get-ExtensionHosts @() $programFiles @($customHost))
        Assert-True ($probed.Count -eq 1 -and $probed[0].Product -eq 'Altium Designer Agile' -and $probed[0].Profile.Name -eq "Altium Designer Agile {$agileId}") 'Get-ExtensionHosts -ExtraRoots did not probe custom host'

        $launcher = Join-Path $root 'run-script.ps1'
        [IO.File]::WriteAllText($launcher, @'
param([string]$ScriptPath, [string]$ProgramFiles, [string]$ProgramData, [string]$AltiumRoot, [string]$SkipFlag = '0')
$env:ProgramFiles = $ProgramFiles
$env:ProgramData = $ProgramData
if ($SkipFlag -eq '1') { & $ScriptPath -AltiumRoot $AltiumRoot -SkipIfUnavailable }
else { & $ScriptPath -AltiumRoot $AltiumRoot }
'@, $utf8)
        $powershell = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
        $invoke = {
            param([string]$ScriptName, [string]$TargetRoot, [switch]$Skip)
            $ErrorActionPreference = 'Continue'
            $flag = if ($Skip) { '1' } else { '0' }
            $text = & $powershell -NoProfile -ExecutionPolicy Bypass -File $launcher -ScriptPath (Join-Path $copy $ScriptName) -ProgramFiles $programFiles -ProgramData $programData -AltiumRoot $TargetRoot -SkipFlag $flag 2>&1 | Out-String
            [pscustomobject]@{ Code = $LASTEXITCODE; Text = $text }
        }

        # Never-started custom host fails with specific skip reason unless -SkipIfUnavailable is set.
        $neverFail = & $invoke 'install.ps1' $customHost
        Assert-True ($neverFail.Code -ne 0 -and $neverFail.Text -match 'Cannot install into Altium Designer Agile 26\.12\.2\.8 at ' -and $neverFail.Text -match 'never been started') "never-started error: $($neverFail.Text)"
        $neverSkip = & $invoke 'install.ps1' $customHost -Skip
        Assert-True ($neverSkip.Code -eq 0 -and $neverSkip.Text -match 'nothing was installed') "never-started -SkipIfUnavailable: $($neverSkip.Text)"

        # Host missing runtimeconfig also reports its specific skip reason.
        $noRuntimeHost = New-FixtureHost $customParent 'NoRuntimeHost' "Altium\Altium Agile {$agileId}" $agileId
        Copy-Item -LiteralPath $agileX2 -Destination (Join-Path $noRuntimeHost 'X2.exe') -Force
        $rtFail = & $invoke 'install.ps1' $noRuntimeHost
        Assert-True ($rtFail.Code -ne 0 -and $rtFail.Text -match 'Cannot install into Altium Designer Agile 26\.12\.2\.8 at ' -and $rtFail.Text -match 'X2\.runtimeconfig\.json') "missing runtime error: $($rtFail.Text)"

        # Once the profile is initialized, -AltiumRoot installs, reports status, and uninstalls cleanly.
        $extensions = Join-Path $programData "Altium\Altium Designer Agile {$agileId}\Extensions"
        New-Item -ItemType Directory -Path $extensions -Force | Out-Null
        $null = New-FixtureRegistry (Join-Path $extensions 'ExtensionsRegistry.xml')
        $ok = & $invoke 'install.ps1' $customHost
        Assert-True ($ok.Code -eq 0) "custom -AltiumRoot install failed ($($ok.Code)): $($ok.Text)"
        Assert-True (Test-Path -LiteralPath (Join-Path (Join-Path $extensions $module) "$module.dll") -PathType Leaf) 'module DLL not installed for custom -AltiumRoot'

        $statusOut = & $invoke 'status.ps1' $customHost
        Assert-True ($statusOut.Code -eq 0 -and $statusOut.Text -match 'Altium Designer Agile 26\.12\.2\.8' -and $statusOut.Text -match 'installed 2026\.1\.1\.0') "custom -AltiumRoot status failed: $($statusOut.Text)"

        $uninstOut = & $invoke 'uninstall.ps1' $customHost
        Assert-True ($uninstOut.Code -eq 0) "custom -AltiumRoot uninstall failed: $($uninstOut.Text)"
        Assert-True (-not (Test-Path -LiteralPath (Join-Path $extensions $module))) 'module folder not removed by custom -AltiumRoot uninstall'
    }
    Test-Case "a host's DevExpress family comes from its file names" {
        $root = New-FixtureHost (Join-Path $scratch 'dx') 'host' 'Altium\Altium Designer {00000000-0000-0000-0000-00000000000f}' '00000000-0000-0000-0000-00000000000f'
        Assert-True ((Get-ExtensionHostDevExpress $root) -eq '') 'an install without DevExpress'
        $folder = Join-Path $root 'System\DotNet\DevExpress.Wpf'
        [IO.File]::WriteAllText((Join-Path $folder 'DevExpress.Data.v25.2.dll'), 'x', $utf8)
        [IO.File]::WriteAllText((Join-Path $folder 'DevExpress.Xpf.Core.v25.2.dll'), 'x', $utf8)
        Assert-True ((Get-ExtensionHostDevExpress $root) -eq '25.2') 'family not read'
        [IO.File]::WriteAllText((Join-Path $folder 'DevExpress.Data.v24.1.dll'), 'x', $utf8)
        Assert-True ((Get-ExtensionHostDevExpress $root) -eq '') 'two families were not refused'
    }
    Test-Case 'install-registry keys with missing values are read under strict mode' {
        # This file runs under Set-StrictMode -Version Latest, as the module does.
        $full = [pscustomobject]@{ ProgramsInstallPath = 'C:\Altium\X'; UniqueID = '{00000000-0000-0000-0000-00000000000e}'; Application = 'Altium\Altium Designer {00000000-0000-0000-0000-00000000000e}' }
        $read = ConvertTo-ExtensionBuildRegistration $full
        Assert-True ($read.InstallPath -eq 'C:\Altium\X') 'a full key was misread'
        $partial = ConvertTo-ExtensionBuildRegistration ([pscustomobject]@{ ProgramsInstallPath = 'C:\Altium\Y' })
        Assert-True ($partial.InstallPath -eq 'C:\Altium\Y') 'a key with only an install path was misread'
        Assert-True ($null -eq (ConvertTo-ExtensionBuildRegistration ([pscustomobject]@{ Version = '26.0' }))) 'a key without an install path became a host'
        Assert-True ($null -eq (ConvertTo-ExtensionBuildRegistration $null)) 'an unreadable key became a host'
        $null = @(Get-ExtensionBuildRegistrations)
    }
    # --- Install transaction -------------------------------------------------------
    function New-FixtureProfileHost {
        $profileRoot = Join-Path $scratch ('profile-' + [guid]::NewGuid().ToString('N'))
        $extensions = Join-Path $profileRoot 'Extensions'
        New-Item -ItemType Directory -Path $extensions | Out-Null
        $null = New-FixtureRegistry (Join-Path $extensions 'ExtensionsRegistry.xml')
        return [pscustomobject]@{
            Label = 'Fixture Altium'; Root = (Join-Path $profileRoot 'no-altium-here'); RuntimeTfm = 'net10.0'; DevExpress = ''
            Package = [pscustomobject]@{ name = 'net10.0' }; Profile = [pscustomobject]@{ Extensions = $extensions }
            Supported = $true; Problem = ''
        }
    }
    Test-Case 'install stages, edits and swaps in the package, and leaves no recovery or lock behind' {
        $hostInfo = New-FixtureProfileHost
        $extensions = $hostInfo.Profile.Extensions
        $old = Join-Path $extensions $module
        New-Item -ItemType Directory -Path $old | Out-Null
        [IO.File]::WriteAllText((Join-Path $old 'settings.txt'), 'kept by the hook', $utf8)
        $edit = { param($Context) Copy-Item -LiteralPath (Join-Path $Context.Previous 'settings.txt') -Destination $Context.Staged }
        $destination = Install-ExtensionPackage -PackageDir (New-FixturePackage) -HostInfo $hostInfo -EditPayload $edit
        Assert-True ($destination -eq $old) 'wrong destination'
        Assert-True ((Test-Path -LiteralPath (Join-Path $destination "$module.dll")) -and (Test-Path -LiteralPath (Join-Path $destination 'sub\data.txt'))) 'package files not installed'
        Assert-True ((Test-Path -LiteralPath (Join-Path $destination 'package.json'))) 'manifest not installed'
        Assert-True ((Get-Content -LiteralPath (Join-Path $destination 'settings.txt') -Raw) -eq 'kept by the hook') 'payload hook did not run'
        $entry = ([xml](Get-Content -LiteralPath (Join-Path $extensions 'ExtensionsRegistry.xml') -Raw)).SelectSingleNode("//Item[@HRID='$module']")
        Assert-True ($null -ne $entry -and $entry.Path -eq $destination) 'registry entry missing'
        $left = @(Get-ChildItem -LiteralPath (Split-Path -Parent $extensions) -Force | Where-Object { $_.Name -ne 'Extensions' })
        Assert-True ($left.Count -eq 0) "left behind: $(($left | ForEach-Object { $_.Name }) -join ', ')"
    }
    Test-Case 'a failing payload edit rolls everything back' {
        $hostInfo = New-FixtureProfileHost
        $extensions = $hostInfo.Profile.Extensions
        $registry = Join-Path $extensions 'ExtensionsRegistry.xml'
        $before = Get-ExtensionSha256 $registry
        $old = Join-Path $extensions $module
        New-Item -ItemType Directory -Path $old | Out-Null
        [IO.File]::WriteAllText((Join-Path $old 'old.txt'), 'old', $utf8)
        Assert-Throws { Install-ExtensionPackage -PackageDir (New-FixturePackage) -HostInfo $hostInfo -EditPayload { param($Context) throw 'hook refused' } } 'rolled back: hook refused'
        Assert-True ((Get-ExtensionSha256 $registry) -eq $before) 'registry changed'
        Assert-True ((Test-Path -LiteralPath (Join-Path $old 'old.txt')) -and -not (Test-Path -LiteralPath (Join-Path $old "$module.dll"))) 'previous extension not kept'
        Assert-True (@(Get-ChildItem -LiteralPath (Split-Path -Parent $extensions) -Force).Count -eq 1) 'recovery or lock left behind'
    }
    Test-Case 'a package that does not fit the host, or a held lock, is refused before anything changes' {
        $hostInfo = New-FixtureProfileHost
        Assert-Throws { Install-ExtensionPackage -PackageDir (New-FixturePackage 'net8.0') -HostInfo $hostInfo } "does not fit"
        $lockPath = Join-Path (Split-Path -Parent $hostInfo.Profile.Extensions) ".$module.install.lock"
        $held = [IO.File]::Open($lockPath, [IO.FileMode]::OpenOrCreate, [IO.FileAccess]::ReadWrite, [IO.FileShare]::None)
        try { Assert-Throws { Install-ExtensionPackage -PackageDir (New-FixturePackage) -HostInfo $hostInfo } 'is locked' }
        finally { $held.Dispose() }
        Assert-True (-not (Test-Path -LiteralPath (Join-Path $hostInfo.Profile.Extensions $module))) 'a refused install changed the profile'
    }
    Test-Case 'the payload hook gets the options and may change the registry title and descriptions' {
        $hostInfo = New-FixtureProfileHost
        $script:seenOption = ''
        $edit = { param($Context) $script:seenOption = $Context.Options['Answer']; $Context.Registry.title = 'Branded'; $Context.Registry.short_description = 'short' }
        $null = Install-ExtensionPackage -PackageDir (New-FixturePackage) -HostInfo $hostInfo -EditPayload $edit -Options @{ Answer = '42' }
        Assert-True ($script:seenOption -eq '42') 'options not passed to the payload hook'
        $entry = ([xml](Get-Content -LiteralPath (Join-Path $hostInfo.Profile.Extensions 'ExtensionsRegistry.xml') -Raw)).SelectSingleNode("//Item[@HRID='$module']")
        Assert-True ($entry.Title -eq 'Branded' -and $entry.ShortDescription -eq 'short') 'registry text not taken from the hook'
        Assert-True ($entry.LongDescription -eq $identity.registry.long_description) 'an unchanged field lost its identity.json text'
        Assert-True ($entry.GetAttribute('Guid') -eq $identity.registry.guid) 'registration guid changed'
    }
    Test-Case "a package installs whatever its build record says, and the install prints nothing" {
        $hostInfo = New-FixtureProfileHost
        $package = New-FixturePackage
        $record = [ordered]@{ schema = 'altium_extension.build_provenance.a0'; version = '1999.1.1.0'; built_against = [ordered]@{ product = 'Altium Designer'; version = '20.0.1.1' }
            source_commit = 'none'; source_files = @([ordered]@{ path = 'no-such-source.cs'; sha256 = ('0' * 64) }) }
        [IO.File]::WriteAllText((Join-Path $package 'build-provenance.json'), ($record | ConvertTo-Json -Depth 5), $utf8)
        $output = @(Install-ExtensionPackage -PackageDir $package -HostInfo $hostInfo *>&1)
        $destination = Join-Path $hostInfo.Profile.Extensions $module
        Assert-True ($output.Count -eq 1 -and [string]$output[0] -eq $destination) "the install printed: $($output -join ' | ')"
        Assert-True ((Get-ExtensionSha256 (Join-Path $destination 'build-provenance.json')) -eq (Get-ExtensionSha256 (Join-Path $package 'build-provenance.json'))) 'the build record was not copied as it is'
    }
    Test-Case 'an Altium that has never been started is skipped, and the others are installed' {
        $dist = Join-Path $scratch ('dist-' + [guid]::NewGuid().ToString('N'))
        New-Item -ItemType Directory -Path $dist | Out-Null
        Move-Item -LiteralPath (New-FixturePackage) -Destination (Join-Path $dist 'net10.0')
        $started = New-FixtureProfileHost
        $neverStarted = New-FixtureProfileHost
        Remove-Item -LiteralPath (Join-Path $neverStarted.Profile.Extensions 'ExtensionsRegistry.xml')
        $noProfile = New-FixtureProfileHost
        Remove-Item -LiteralPath (Split-Path -Parent $noProfile.Profile.Extensions) -Recurse
        $otherPackage = New-FixtureProfileHost
        $otherPackage.Package = [pscustomobject]@{ name = 'net8.0' }
        $unsupported = [pscustomobject]@{ Label = 'Other'; Root = (Join-Path $scratch 'other'); Package = $null; Profile = $null; Supported = $false; Problem = 'unsupported product' }
        $targets = @(Get-ExtensionInstallTargets @($neverStarted, $started, $noProfile, $otherPackage, $unsupported) -DistDirectory $dist)
        Assert-True ($targets.Count -eq 5) "expected 5 targets, got $($targets.Count)"
        Assert-True ($targets[0].Skip -match 'never been started' -and $targets[0].Skip -match 'Start it once') "never started: '$($targets[0].Skip)'"
        Assert-True ($targets[1].Skip -eq '') "a started Altium was skipped: '$($targets[1].Skip)'"
        Assert-True ($targets[2].Skip -match 'never been started') "no profile folder: '$($targets[2].Skip)'"
        Assert-True ($targets[3].Skip -match 'dist\\net8\.0, which this folder does not hold') "package not held: '$($targets[3].Skip)'"
        Assert-True ($targets[4].Skip -eq 'unsupported product') "unsupported: '$($targets[4].Skip)'"
        # -FromSource builds the package, so it needs none in dist.
        Assert-True (@(Get-ExtensionInstallTargets @($otherPackage) -FromSource -DistDirectory $dist)[0].Skip -eq '') '-FromSource needed a committed package'
        # install.ps1 installs every target it does not skip.
        foreach ($target in $targets | Where-Object { $_.Skip -eq '' }) {
            $null = Install-ExtensionPackage -PackageDir (Join-Path $dist $target.Host.Package.name) -HostInfo $target.Host
        }
        Assert-True (Test-Path -LiteralPath (Join-Path (Join-Path $started.Profile.Extensions $module) "$module.dll") -PathType Leaf) 'the started Altium was not installed'
        Assert-True (@(Get-ChildItem -LiteralPath $neverStarted.Profile.Extensions -Force).Count -eq 0) 'a skipped profile was changed'
        Assert-True (-not (Test-Path -LiteralPath (Split-Path -Parent $noProfile.Profile.Extensions))) 'a skipped profile folder was created'
    }
    Test-Case 'uninstall removes the folder and the registry item' {
        $hostInfo = New-FixtureProfileHost
        $registry = Join-Path $hostInfo.Profile.Extensions 'ExtensionsRegistry.xml'
        $before = Get-ExtensionSha256 $registry
        $null = Install-ExtensionPackage -PackageDir (New-FixturePackage) -HostInfo $hostInfo
        $result = Uninstall-Extension $hostInfo
        Assert-True ($result.Registry -and $result.Files) 'nothing reported removed'
        Assert-True (-not (Test-Path -LiteralPath (Join-Path $hostInfo.Profile.Extensions $module))) 'folder kept'
        Assert-True ((Get-ExtensionSha256 $registry) -eq $before) 'registry not restored byte for byte'
    }

    # --- Options and the template -----------------------------------------------------
    Test-Case 'extension options are taken by their declared names only' {
        $parsed = ConvertTo-ExtensionOptions @('-SysConfig', 'C:\a b\c.jsonc') @('SysConfig')
        Assert-True ($parsed['SysConfig'] -eq 'C:\a b\c.jsonc') 'value not read'
        Assert-True ((ConvertTo-ExtensionOptions @('-sysconfig:', 'x') @('SysConfig'))['SysConfig'] -eq 'x') 'colon form or other case not read'
        Assert-True ((ConvertTo-ExtensionOptions @() @('SysConfig'))['SysConfig'] -eq '') 'an option not given is not empty'
        Assert-True ((ConvertTo-ExtensionOptions @() @()).Count -eq 0) 'no declared options'
        Assert-Throws { ConvertTo-ExtensionOptions @('-Other', 'x') @('SysConfig') } 'Unknown option -Other; this extension accepts -SysConfig'
        Assert-Throws { ConvertTo-ExtensionOptions @('-SysConfig') @('SysConfig') } 'needs a value'
        Assert-Throws { ConvertTo-ExtensionOptions @('loose') @() } 'Unexpected argument'
    }
    Test-Case 'install.ps1 runs in a copy without the source, skips when nothing fits and refuses unknown options' {
        # The copy's identity supports no product, so no real Altium is selected or touched.
        $copy = Join-Path $scratch 'install-only-copy'
        New-Item -ItemType Directory -Path $copy | Out-Null
        foreach ($relative in @('install.ps1', 'altium-releases.json')) { Copy-Item -LiteralPath (Join-Path (Get-ExtensionRoot) $relative) -Destination $copy }
        Copy-Item -LiteralPath (Join-Path (Get-ExtensionRoot) 'scripts') -Destination $copy -Recurse
        $copyIdentity = Get-Content -LiteralPath (Join-Path (Get-ExtensionRoot) 'identity.json') -Raw | ConvertFrom-Json
        $copyIdentity.supported_products = @('No Such Product')
        [IO.File]::WriteAllText((Join-Path $copy 'identity.json'), ($copyIdentity | ConvertTo-Json -Depth 8), $utf8)
        $powershell = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
        $run = {
            param([string[]]$Arguments)
            $ErrorActionPreference = 'Continue'
            $text = & $powershell -NoProfile -ExecutionPolicy Bypass -File (Join-Path $copy 'install.ps1') @Arguments 2>&1 | Out-String
            [pscustomobject]@{ Code = $LASTEXITCODE; Text = $text }
        }
        $skipped = & $run @('-SkipIfUnavailable', '-DryRun')
        Assert-True ($skipped.Code -eq 0 -and $skipped.Text -match 'nothing was installed') "skip: exit $($skipped.Code): $($skipped.Text)"
        $refused = & $run @('-DryRun')
        Assert-True ($refused.Code -ne 0 -and $refused.Text -match 'No Altium installation') "no host: exit $($refused.Code): $($refused.Text)"
        $unknown = & $run @('-NoSuchOption', 'x', '-SkipIfUnavailable')
        Assert-True ($unknown.Code -ne 0 -and $unknown.Text -match 'Unknown option -NoSuchOption') "unknown option: exit $($unknown.Code): $($unknown.Text)"
    }
    Test-Case 'install.ps1 skips a never-started Altium, installs the other, and only warns when a step after the copy fails' {
        # One whole install.ps1 run, started the way a prompt starts it. The copy's
        # identity supports only this test's product, so no real Altium is
        # selected; Program Files and ProgramData are folders of this test.
        $root = Join-Path $scratch 'whole-install'
        $copy = Join-Path $root 'extension'
        $programFiles = Join-Path $root 'program files'
        $programData = Join-Path $root 'program data'
        New-Item -ItemType Directory -Path (Join-Path $copy 'scripts'), (Join-Path $copy 'dist') -Force | Out-Null
        foreach ($relative in @('install.ps1', 'altium-releases.json', 'scripts\AltiumExtension.psm1')) { Copy-Item -LiteralPath (Join-Path (Get-ExtensionRoot) $relative) -Destination (Join-Path $copy $relative) }
        $copyIdentity = Get-Content -LiteralPath (Join-Path (Get-ExtensionRoot) 'identity.json') -Raw | ConvertFrom-Json
        $copyIdentity.supported_products = @('Installer Test Product')
        $copyIdentity.packages = @([ordered]@{ name = 'net10.0'; runtime = 'net10.0'; framework = 'net10.0-windows' })
        [IO.File]::WriteAllText((Join-Path $copy 'identity.json'), ($copyIdentity | ConvertTo-Json -Depth 8), $utf8)
        [IO.File]::WriteAllText((Join-Path $copy 'scripts\extension-hooks.ps1'), @'
function Invoke-BeforeExtensionInstall($Context) { }
function Edit-ExtensionPayload($Context) { }
function Invoke-AfterExtensionInstall($Context) { throw 'the test step failed' }
'@, $utf8)
        Move-Item -LiteralPath (New-FixturePackage) -Destination (Join-Path $copy 'dist\net10.0')
        # An X2.exe that names the test product, as a real one names Altium Designer.
        $x2 = Join-Path $root 'X2.exe'
        Add-Type -OutputAssembly $x2 -OutputType ConsoleApplication -TypeDefinition @'
[assembly: System.Reflection.AssemblyProduct("Installer Test Product")]
[assembly: System.Reflection.AssemblyFileVersion("30.1.1.5")]
public static class InstallerTestHost { public static void Main() { } }
'@
        $ids = [ordered]@{ started = '00000000-0000-0000-0000-0000000000a1'; never = '00000000-0000-0000-0000-0000000000a2' }
        $hostRoots = @{}
        foreach ($name in $ids.Keys) {
            $hostRoots[$name] = New-FixtureHost (Join-Path $programFiles 'Altium') $name "Altium\Altium Designer {$($ids[$name])}" $ids[$name]
            Copy-Item -LiteralPath $x2 -Destination (Join-Path $hostRoots[$name] 'X2.exe') -Force
            [IO.File]::WriteAllText((Join-Path $hostRoots[$name] 'X2.runtimeconfig.json'), '{"runtimeOptions":{"tfm":"net10.0"}}', $utf8)
        }
        $extensions = Join-Path $programData "Altium\Altium Designer {$($ids.started)}\Extensions"
        New-Item -ItemType Directory -Path $extensions -Force | Out-Null
        $null = New-FixtureRegistry (Join-Path $extensions 'ExtensionsRegistry.xml')
        $launcher = Join-Path $root 'run-install.ps1'
        [IO.File]::WriteAllText($launcher, @'
param([string]$Install, [string]$ProgramFiles, [string]$ProgramData)
$env:ProgramFiles = $ProgramFiles
$env:ProgramData = $ProgramData
& $Install
'@, $utf8)
        $powershell = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
        $run = & {
            $ErrorActionPreference = 'Continue'
            $text = & $powershell -NoProfile -ExecutionPolicy Bypass -File $launcher -Install (Join-Path $copy 'install.ps1') -ProgramFiles $programFiles -ProgramData $programData 2>&1 | Out-String
            [pscustomobject]@{ Code = $LASTEXITCODE; Text = $text; Plain = ($text -replace '\s', '') }
        }
        $installedDll = Join-Path (Join-Path $extensions $module) "$module.dll"
        Assert-True ($run.Code -eq 0) "exit $($run.Code): $($run.Text)"
        Assert-True ($run.Plain.Contains(("Skipping Installer Test Product 30.1.1.5 at $($hostRoots.never): it has never been started" -replace '\s', ''))) "the never-started Altium was not skipped with a message: $($run.Text)"
        Assert-True ($run.Plain.Contains(("Installed 2026.1.1.0 into $(Join-Path $extensions $module)" -replace '\s', ''))) "the started Altium was not installed: $($run.Text)"
        Assert-True (Test-Path -LiteralPath $installedDll -PathType Leaf) 'the module is not in the started profile'
        Assert-True (-not (Test-Path -LiteralPath (Join-Path $programData "Altium\Altium Designer {$($ids.never)}"))) 'a profile was created for the never-started Altium'
        Assert-True ($run.Plain.Contains('isinstalled,butastepaftertheinstallfailed:theteststepfailed') -and $run.Plain.Contains('runinstall.ps1again')) "a failing step after the copy did not warn with the fix: $($run.Text)"
    }
    Test-Case "the module stops on an error whatever its caller's error preference is" {
        $own = & $extensionModule { Get-Variable -Name ErrorActionPreference -Scope Script -ErrorAction SilentlyContinue }
        Assert-True ($null -ne $own -and [string]$own.Value -eq 'Stop') 'AltiumExtension.psm1 does not set its own $ErrorActionPreference to Stop'
    }
    Test-Case 'the default install calls nothing that reads the source or the build record' {
        # Static: every function install.ps1 reaches without -FromSource, followed
        # through the functions under scripts\.
        $parse = {
            param([string]$Path)
            $tokens = $null; $errors = $null
            $ast = [Management.Automation.Language.Parser]::ParseFile($Path, [ref]$tokens, [ref]$errors)
            if (@($errors).Count -gt 0) { throw "Cannot parse ${Path}: $($errors[0].Message)" }
            return $ast
        }
        $calls = {
            # The commands a script or function calls, leaving out its "if ($FromSource) { }" blocks.
            param($Ast)
            $fromSource = @($Ast.FindAll({ param($node) $node -is [Management.Automation.Language.IfStatementAst] }, $true) |
                ForEach-Object { $_.Clauses } | Where-Object { $_.Item1.Extent.Text -eq '$FromSource' } | ForEach-Object { $_.Item2.Extent })
            foreach ($node in $Ast.FindAll({ param($node) $node -is [Management.Automation.Language.CommandAst] -or $node -is [Management.Automation.Language.VariableExpressionAst] }, $true)) {
                if (@($fromSource | Where-Object { $node.Extent.StartOffset -ge $_.StartOffset -and $node.Extent.EndOffset -le $_.EndOffset }).Count -gt 0) { continue }
                if ($node -is [Management.Automation.Language.CommandAst]) { $name = $node.GetCommandName(); if ($name) { $name } }
                elseif ($node.VariablePath.DriveName -eq 'function') { $node.VariablePath.UserPath -replace '^function:', '' }
            }
        }
        $functions = @{}
        foreach ($file in Get-ChildItem -LiteralPath (Join-Path (Get-ExtensionRoot) 'scripts') -Recurse -File | Where-Object { $_.Extension -in @('.ps1', '.psm1') }) {
            foreach ($function in (& $parse $file.FullName).FindAll({ param($node) $node -is [Management.Automation.Language.FunctionDefinitionAst] }, $true)) { $functions[$function.Name] = $function }
        }
        $reached = @{}
        $queue = New-Object System.Collections.Generic.Queue[string]
        foreach ($name in & $calls (& $parse (Join-Path (Get-ExtensionRoot) 'install.ps1'))) { $queue.Enqueue($name) }
        while ($queue.Count -gt 0) {
            $name = $queue.Dequeue()
            if ($reached.ContainsKey($name) -or -not $functions.ContainsKey($name)) { continue }
            $reached[$name] = $true
            foreach ($next in & $calls $functions[$name].Body) { $queue.Enqueue($next) }
        }
        foreach ($expected in @('Get-ExtensionInstallTargets', 'Install-ExtensionPackage', 'Test-ExtensionPackage', 'Edit-ExtensionPayload', 'Invoke-BeforeExtensionInstall', 'Invoke-AfterExtensionInstall')) {
            Assert-True ($reached.ContainsKey($expected)) "the install path was not followed to $expected"
        }
        $readers = @('Test-ExtensionDist', 'Get-ExtensionMissingSources', 'Get-ExtensionSourceFiles', 'Get-ExtensionSourceItems', 'Get-ExtensionBuildHost')
        foreach ($reader in $readers) { Assert-True ($functions.ContainsKey($reader)) "$reader is no longer a function; update this list" }
        $called = @($readers | Where-Object { $reached.ContainsKey($_) })
        Assert-True ($called.Count -eq 0) "the default install reaches $($called -join ', ')"
        $record = 'build-provenance|build_host|source_paths|source_files'
        $reads = @($reached.Keys | Where-Object { $functions[$_].Extent.Text -match $record } | Sort-Object)
        Assert-True ($reads.Count -eq 0) "the default install reads the source or the build record in $($reads -join ', ')"
        # install.ps1's own statements outside "if ($FromSource) { }" name none of them either.
        $installAst = & $parse (Join-Path (Get-ExtensionRoot) 'install.ps1')
        $fromSource = @($installAst.FindAll({ param($node) $node -is [Management.Automation.Language.IfStatementAst] }, $true) |
            ForEach-Object { $_.Clauses } | Where-Object { $_.Item1.Extent.Text -eq '$FromSource' } | ForEach-Object { $_.Item2.Extent })
        Assert-True ($fromSource.Count -gt 0) 'install.ps1 has no "if ($FromSource)" block; update this check'
        $named = New-Object System.Collections.Generic.List[string]
        foreach ($node in $installAst.FindAll({ param($node) $node -is [Management.Automation.Language.StringConstantExpressionAst] -or $node -is [Management.Automation.Language.ExpandableStringExpressionAst] }, $true)) {
            if (@($fromSource | Where-Object { $node.Extent.StartOffset -ge $_.StartOffset -and $node.Extent.EndOffset -le $_.EndOffset }).Count -gt 0) { continue }
            if ($node.Extent.Text -match $record) { $named.Add($node.Extent.Text) }
        }
        Assert-True ($named.Count -eq 0) "install.ps1 itself names the source or the build record: $($named -join ', ')"
    }
    Test-Case 'this folder has every source it builds from' {
        $missing = @(Get-ExtensionMissingSources)
        Assert-True ($missing.Count -eq 0) "missing: $($missing -join ', ')"
    }
    Test-Case 'template files compare equal across line endings and name the ones that differ' {
        $latin1 = [Text.Encoding]::GetEncoding(28591)
        $other = Join-Path $scratch 'other-extension'
        foreach ($relative in Get-ExtensionTemplateFiles) {
            $target = Join-Path $other $relative
            New-Item -ItemType Directory -Path (Split-Path -Parent $target) -Force | Out-Null
            $text = [IO.File]::ReadAllText((Join-Path (Get-ExtensionRoot) $relative), $latin1)
            [IO.File]::WriteAllText($target, $text.Replace("`r`n", "`n").Replace("`n", "`r`n"), $latin1)
        }
        $differ = @(Compare-ExtensionTemplateFiles $other)
        Assert-True ($differ.Count -eq 0) "differ: $($differ -join ', ')"
        [IO.File]::AppendAllText((Join-Path $other 'install.ps1'), '# changed', $latin1)
        Remove-Item -LiteralPath (Join-Path $other 'status.ps1')
        Assert-True ((@(Compare-ExtensionTemplateFiles $other) -join ',') -eq 'install.ps1,status.ps1') 'changed or missing files not named'
    }

    # --- Source provenance ---------------------------------------------------------
    Test-Case 'source hashes ignore CRLF so every checkout agrees' {
        $lf = Join-Path $scratch 'lf.txt'
        $crlf = Join-Path $scratch 'crlf.txt'
        $changed = Join-Path $scratch 'changed.txt'
        [IO.File]::WriteAllText($lf, "a`nb`n", $utf8)
        [IO.File]::WriteAllText($crlf, "a`r`nb`r`n", $utf8)
        [IO.File]::WriteAllText($changed, "a`nc`n", $utf8)
        Assert-True ((Get-ExtensionLfSha256 $lf) -eq (Get-ExtensionLfSha256 $crlf)) 'CRLF and LF differ'
        Assert-True ((Get-ExtensionLfSha256 $lf) -ne (Get-ExtensionLfSha256 $changed)) 'a content change was missed'
        Assert-True ((Get-ExtensionLfSha256 $lf) -eq (Get-ExtensionSha256 $lf)) 'LF files hash as their bytes'
    }
    Test-Case 'source files are listed in ordinal order without build outputs' {
        $paths = @(Get-ExtensionSourceFiles | ForEach-Object { $_.path })
        Assert-True ($paths -contains 'identity.json') 'identity.json missing'
        Assert-True (@($paths | Where-Object { $_ -match '(^|/)(bin|obj)/' }).Count -eq 0) 'build output listed'
        $sorted = [string[]]$paths.Clone()
        [Array]::Sort($sorted, [StringComparer]::Ordinal)
        Assert-True (($paths -join '|') -eq ($sorted -join '|')) 'not in ordinal order'
    }
    Test-Case 'in a git work tree, source files are what git keeps: ignored files never count' {
        $repo = Join-Path $scratch 'git-sources'
        New-Item -ItemType Directory -Path (Join-Path $repo 'src') -Force | Out-Null
        foreach ($name in @('a.cs', 'a.csproj.user', 'b.cs')) { [IO.File]::WriteAllText((Join-Path $repo "src\$name"), $name, $utf8) }
        [IO.File]::WriteAllText((Join-Path $repo '.gitignore'), "*.user`n", $utf8)
        $names = { @(Get-ExtensionSourceItems $repo @('src') | ForEach-Object { Split-Path -Leaf $_ } | Sort-Object) -join ',' }
        $ceiling = $env:GIT_CEILING_DIRECTORIES
        $env:GIT_CEILING_DIRECTORIES = $scratch
        try {
            Assert-True ((& $names) -eq 'a.cs,a.csproj.user,b.cs') "outside git: $(& $names)"
            $ErrorActionPreference = 'Continue'
            & git -C $repo init -q 2>&1 | Out-Null
            & git -C $repo add src/a.cs 2>&1 | Out-Null
            $ErrorActionPreference = 'Stop'
            Assert-True ((& $names) -eq 'a.cs,b.cs') "tracked and untracked, not ignored: $(& $names)"
            Remove-Item -LiteralPath (Join-Path $repo 'src\a.cs')
            Assert-True ((& $names) -eq 'b.cs') "a deleted tracked file is not a source: $(& $names)"
        }
        finally { $env:GIT_CEILING_DIRECTORIES = $ceiling }
    }

    # --- Committed packages: the build check ---------------------------------------
    function New-FixtureExtension {
        # An extension folder with one source file and one committed package built from it.
        $root = Join-Path $scratch ('extension-' + [guid]::NewGuid().ToString('N'))
        New-Item -ItemType Directory -Path (Join-Path $root 'src') | Out-Null
        [IO.File]::WriteAllText((Join-Path $root 'src\a.cs'), "a`n", $utf8)
        $fixture = [ordered]@{ schema = 'altium_extension.identity.a0'; module_name = $module; version = '2026.1.1.0'; source_paths = @('src')
            packages = @([ordered]@{ name = 'net10.0'; runtime = 'net10.0'; framework = 'net10.0-windows'; build_host = '26.12.2' }) }
        [IO.File]::WriteAllText((Join-Path $root 'identity.json'), ($fixture | ConvertTo-Json -Depth 5), $utf8)
        New-Item -ItemType Directory -Path (Join-Path $root 'dist') | Out-Null
        $package = Join-Path $root 'dist\net10.0'
        Move-Item -LiteralPath (New-FixturePackage) -Destination $package
        $record = [ordered]@{ built_against = [ordered]@{ product = 'Altium Designer'; version = '26.12.2.9' }; source_files = @(Use-FixtureExtension $root { Get-ExtensionSourceFiles }) }
        [IO.File]::WriteAllText((Join-Path $package 'build-provenance.json'), ($record | ConvertTo-Json -Depth 5), $utf8)
        Use-FixtureExtension $root { Test-ExtensionDist }
        return $root
    }
    function Use-FixtureExtension([string]$Root, [scriptblock]$Body) {
        # Runs $Body with the module reading $Root as the extension folder.
        $real = Get-ExtensionRoot
        $ceiling = $env:GIT_CEILING_DIRECTORIES
        $env:GIT_CEILING_DIRECTORIES = $scratch
        & $extensionModule { $script:ExtensionRoot = $args[0] } $Root
        try { & $Body }
        finally {
            & $extensionModule { $script:ExtensionRoot = $args[0] } $real
            $env:GIT_CEILING_DIRECTORIES = $ceiling
        }
    }
    function Edit-FixtureJson([string]$Path, [scriptblock]$Change) {
        $json = Get-Content -LiteralPath $Path -Raw -Encoding UTF8 | ConvertFrom-Json
        & $Change $json
        [IO.File]::WriteAllText($Path, ($json | ConvertTo-Json -Depth 5), $utf8)
    }
    Test-Case 'a source file changed, added or removed since the build makes its package stale' {
        $root = New-FixtureExtension
        [IO.File]::WriteAllText((Join-Path $root 'src\a.cs'), "changed`n", $utf8)
        Assert-Throws { Use-FixtureExtension $root { Test-ExtensionDist } } 'not current \(dist/net10\.0 is stale: 1 source file\(s\) differ, first src/a\.cs\)\. Run scripts\\build\\update-dist\.ps1'
        $root = New-FixtureExtension
        [IO.File]::WriteAllText((Join-Path $root 'src\b.cs'), "b`n", $utf8)
        Assert-Throws { Use-FixtureExtension $root { Test-ExtensionDist } } 'first src/b\.cs'
        Remove-Item -LiteralPath (Join-Path $root 'src\b.cs')
        [IO.File]::WriteAllText((Join-Path $root 'src\a.cs'), "a`r`n", $utf8)
        Use-FixtureExtension $root { Test-ExtensionDist }
        Edit-FixtureJson (Join-Path $root 'dist\net10.0\build-provenance.json') { param($record) $record.source_files += [pscustomobject]@{ path = 'src/gone.cs'; sha256 = ('0' * 64) } }
        Assert-Throws { Use-FixtureExtension $root { Test-ExtensionDist } } 'first src/gone\.cs'
    }
    Test-Case 'a package built on another release than its pinned build host is refused' {
        $root = New-FixtureExtension
        Edit-FixtureJson (Join-Path $root 'dist\net10.0\build-provenance.json') { param($record) $record.built_against.version = '26.10.1.6' }
        Assert-Throws { Use-FixtureExtension $root { Test-ExtensionDist } } 'dist/net10\.0 was built on Altium 26\.10\.1; identity\.json pins 26\.12\.2'
        $root = New-FixtureExtension
        Edit-FixtureJson (Join-Path $root 'identity.json') { param($fixture) $fixture.packages[0].build_host = '26.12' }
        Assert-Throws { Use-FixtureExtension $root { Test-ExtensionDist } } "build_host '26\.12' is not major\.minor\.patch"
        Edit-FixtureJson (Join-Path $root 'identity.json') { param($fixture) $fixture.packages[0].PSObject.Properties.Remove('build_host') }
        Assert-Throws { Use-FixtureExtension $root { Test-ExtensionDist } } "has no 'build_host'"
    }
    Test-Case 'a package at another version, a missing package or a folder that is no package is refused' {
        $root = New-FixtureExtension
        Edit-FixtureJson (Join-Path $root 'identity.json') { param($fixture) $fixture.version = '2026.2.2.0' }
        Assert-Throws { Use-FixtureExtension $root { Test-ExtensionDist } } 'dist/net10\.0 is version 2026\.1\.1\.0; identity\.json says 2026\.2\.2\.0'
        $root = New-FixtureExtension
        New-Item -ItemType Directory -Path (Join-Path $root 'dist\net6.0') | Out-Null
        Assert-Throws { Use-FixtureExtension $root { Test-ExtensionDist } } 'dist/net6\.0 is not a package in identity\.json'
        Remove-Item -LiteralPath (Join-Path $root 'dist\net6.0')
        Remove-Item -LiteralPath (Join-Path $root 'dist\net10.0') -Recurse
        Assert-Throws { Use-FixtureExtension $root { Test-ExtensionDist } } 'dist/net10\.0 is missing'
    }
}
finally {
    Remove-Item -LiteralPath $scratch -Recurse -Force -ErrorAction SilentlyContinue
}

if ($failures.Count -gt 0) {
    $failures | ForEach-Object { Write-Host "FAIL $_" }
    Write-Host "$passed passed, $($failures.Count) failed"
    exit 1
}
Write-Host "PASS: $passed installer tests"
