<#
.SYNOPSIS
Host-free tests for Agent Monkey release bundling (package-release.ps1),
bundled x3/geometer installation (Install-AgentMonkeyBundledX3), status
reporting (Write-ExtensionStatus), and uninstall -RemoveUserData safety.
#>
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

Add-Type -AssemblyName System.IO.Compression
Add-Type -AssemblyName System.IO.Compression.FileSystem

$extensionRoot = Split-Path -Parent $PSScriptRoot
$extensionModule = Import-Module (Join-Path $extensionRoot 'scripts\AltiumExtension.psm1') -Force -PassThru
. (Join-Path $extensionRoot 'scripts\extension-hooks.ps1')

$failures = New-Object System.Collections.Generic.List[string]
$passed = 0
function Test-Case([string]$Name, [scriptblock]$Body) {
    try { & $Body; $script:passed++ }
    catch { $script:failures.Add("$Name : $($_.Exception.Message)") }
}
function Assert-True([bool]$Condition, [string]$Message) {
    if (-not $Condition) { throw $Message }
}
function Assert-Throws([scriptblock]$Body, [string]$Pattern) {
    try { & $Body }
    catch {
        if ($_.Exception.Message -match $Pattern) { return }
        throw "Wrong error: $($_.Exception.Message)"
    }
    throw "Expected an error matching '$Pattern'."
}

$scratch = Join-Path ([IO.Path]::GetTempPath()) ('agent-monkey-release-bundle-tests-' + [guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $scratch | Out-Null
$utf8 = New-Object Text.UTF8Encoding($false)
$powershell = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'

$geometerLicenses = @(
    'licenses/geometer/LICENSE',
    'licenses/geometer/THIRD_PARTY_NOTICES.md',
    'licenses/geometer/OCCT_LICENSE_LGPL_21.txt',
    'licenses/geometer/OCCT_LGPL_EXCEPTION.txt',
    'licenses/geometer/CLIPPER2_LICENSE.txt',
    'licenses/geometer/DRACO_LICENSE.txt',
    'licenses/geometer/EARCUT_LICENSE.txt',
    'licenses/geometer/LODEPNG_LICENSE.txt',
    'licenses/geometer/RAPIDJSON_LICENSE.txt'
)

function Get-BytesSha256([byte[]]$Data) {
    $sha = [Security.Cryptography.SHA256]::Create()
    try { return -join ($sha.ComputeHash($Data) | ForEach-Object { $_.ToString('x2') }) }
    finally { $sha.Dispose() }
}

function New-FixtureReleaseRepo {
    $repo = Join-Path $scratch ('repo-' + [guid]::NewGuid().ToString('N'))
    New-Item -ItemType Directory -Path $repo | Out-Null
    foreach ($rel in @(
            'README.md',
            'LICENSE',
            'NOTICE.md',
            'altium-releases.json',
            'install.ps1',
            'uninstall.ps1',
            'status.ps1',
            'scripts/AltiumExtension.psm1',
            'scripts/extension-hooks.ps1',
            'scripts/build/package-release.ps1',
            'scripts/install/setup-clients.ps1')) {
        $src = Join-Path $extensionRoot $rel.Replace('/', '\')
        $dst = Join-Path $repo $rel.Replace('/', '\')
        New-Item -ItemType Directory -Path (Split-Path -Parent $dst) -Force | Out-Null
        Copy-Item -LiteralPath $src -Destination $dst -Force
    }

    $fixtureId = [ordered]@{
        schema = 'altium_extension.identity.a0'
        product = 'Agent Monkey'
        module_name = 'ad-agent-monkey'
        version = '2026.12.25.0'
        dotnet_sdk_major = 10
        port = 17865
        local_appdata_directory = 'AgentMonkeyTest'
        log_filename = 'agent-monkey.log'
        supported_products = @('Altium Designer', 'Altium Designer Develop', 'Altium Designer Agile', 'Altium Agile')
        legacy_names = @()
        vendor_assemblies = @()
        source_paths = @('identity.json')
        registry = [ordered]@{ title = 'Agent Monkey'; short_description = 'Test'; long_description = 'Test' }
        packages = @(
            [ordered]@{ name = 'net8.0'; runtime = 'net8.0'; framework = 'net8.0-windows'; build_host = '26.1.1' },
            [ordered]@{ name = 'net10.0'; runtime = 'net10.0'; framework = 'net10.0-windows'; build_host = '26.12.2' }
        )
    }
    [IO.File]::WriteAllText((Join-Path $repo 'identity.json'), (($fixtureId | ConvertTo-Json -Depth 6) + "`n"), $utf8)

    foreach ($pkgName in @('net8.0', 'net10.0')) {
        $pkgDir = Join-Path $repo "dist\$pkgName"
        New-Item -ItemType Directory -Path $pkgDir -Force | Out-Null
        [IO.File]::WriteAllBytes((Join-Path $pkgDir 'ad-agent-monkey.dll'), $utf8.GetBytes("dll-$pkgName"))
        [IO.File]::WriteAllBytes((Join-Path $pkgDir 'agent-monkey-bridge.exe'), $utf8.GetBytes("bridge-$pkgName"))
        $manifest = [ordered]@{
            schema = 'altium_extension.package.a0'
            module_name = 'ad-agent-monkey'
            version = '2026.12.25.0'
            package = $pkgName
            runtime = $pkgName
            devexpress = ''
        }
        [IO.File]::WriteAllText((Join-Path $pkgDir 'package.json'), (($manifest | ConvertTo-Json -Depth 5) + "`n"), $utf8)
        $prov = [ordered]@{
            schema = 'altium_extension.build_provenance.a0'
            module_name = 'ad-agent-monkey'
            version = '2026.12.25.0'
            package = $pkgName
            runtime = $pkgName
            source_commit = 'deadbeef'
            source_dirty = $false
            source_files = @()
        }
        [IO.File]::WriteAllText((Join-Path $pkgDir 'build-provenance.json'), (($prov | ConvertTo-Json -Depth 5) + "`n"), $utf8)
    }
    return $repo
}

function New-ValidX3Payload {
    param(
        [string]$Directory = '',
        [string]$X3Content = 'fake-x3-binary-v1',
        [string]$GeometerContent = 'fake-geometer-binary-v1',
        [switch]$OmitGeometer,
        [string]$OmitLicense = '',
        [switch]$OmitReceipt
    )
    if ([string]::IsNullOrWhiteSpace($Directory)) {
        $Directory = Join-Path $scratch ('x3-src-' + [guid]::NewGuid().ToString('N'))
    }
    New-Item -ItemType Directory -Path $Directory -Force | Out-Null

    $x3Bytes = $utf8.GetBytes($X3Content)
    [IO.File]::WriteAllBytes((Join-Path $Directory 'x3.exe'), $x3Bytes)

    $companions = @()
    if (-not $OmitGeometer) {
        $geoBytes = $utf8.GetBytes($GeometerContent)
        [IO.File]::WriteAllBytes((Join-Path $Directory 'geometer.exe'), $geoBytes)
        $companions = @([ordered]@{
            name = 'geometer.exe'
            bytes = $geoBytes.Length
            sha256 = (Get-BytesSha256 $geoBytes)
        })
    }

    $licRecords = New-Object 'System.Collections.Generic.List[object]'
    $allLicenses = @('licenses/wavenumber/LICENSE', 'licenses/fixture-1.0/LICENSE')
    if (-not $OmitGeometer) { $allLicenses += $geometerLicenses }
    foreach ($rel in ($allLicenses | Sort-Object)) {
        if ($rel -eq $OmitLicense) { continue }
        $bytes = $utf8.GetBytes("Notice for $rel`n")
        $dst = Join-Path $Directory $rel.Replace('/', '\')
        New-Item -ItemType Directory -Path (Split-Path -Parent $dst) -Force | Out-Null
        [IO.File]::WriteAllBytes($dst, $bytes)
        $licRecords.Add([ordered]@{
            name = $rel
            bytes = $bytes.Length
            sha256 = (Get-BytesSha256 $bytes)
        })
    }

    if (-not $OmitReceipt) {
        $receipt = [ordered]@{
            schema = 'altium_cruncher.native_build_receipt.a0'
            artifact = [ordered]@{
                name = 'x3.exe'
                bytes = $x3Bytes.Length
                sha256 = (Get-BytesSha256 $x3Bytes)
            }
            licenses = $licRecords.ToArray()
        }
        if ($companions.Count -gt 0) {
            $receipt['companions'] = $companions
        }
        [IO.File]::WriteAllText(
            (Join-Path $Directory 'native-build-receipt.json'),
            (($receipt | ConvertTo-Json -Depth 6) + "`n"),
            $utf8)
    }
    return $Directory
}

function New-ZipFromDirectory([string]$SourceDir, [string]$ZipPath, [string]$Prefix = '') {
    if (Test-Path -LiteralPath $ZipPath) { Remove-Item -LiteralPath $ZipPath -Force }
    $baseLen = [IO.Path]::GetFullPath($SourceDir).TrimEnd('\').Length + 1
    $archive = [IO.Compression.ZipFile]::Open($ZipPath, [IO.Compression.ZipArchiveMode]::Create)
    try {
        foreach ($file in @(Get-ChildItem -LiteralPath $SourceDir -Recurse -File -Force | Sort-Object FullName)) {
            $rel = $file.FullName.Substring($baseLen).Replace('\', '/')
            if (-not [string]::IsNullOrWhiteSpace($Prefix)) { $rel = "$Prefix/$rel" }
            $entry = $archive.CreateEntry($rel, [IO.Compression.CompressionLevel]::Optimal)
            $inS = [IO.File]::OpenRead($file.FullName)
            try {
                $outS = $entry.Open()
                try { $inS.CopyTo($outS) } finally { $outS.Dispose() }
            }
            finally { $inS.Dispose() }
        }
    }
    finally { $archive.Dispose() }
}

function New-RawZip([string]$ZipPath, [object[]]$EntrySpecs) {
    if (Test-Path -LiteralPath $ZipPath) { Remove-Item -LiteralPath $ZipPath -Force }
    $archive = [IO.Compression.ZipFile]::Open($ZipPath, [IO.Compression.ZipArchiveMode]::Create)
    try {
        foreach ($spec in $EntrySpecs) {
            $entry = $archive.CreateEntry([string]$spec.Name, [IO.Compression.CompressionLevel]::Optimal)
            $bytes = $utf8.GetBytes([string]$spec.Content)
            $outS = $entry.Open()
            try { $outS.Write($bytes, 0, $bytes.Length) } finally { $outS.Dispose() }
        }
    }
    finally { $archive.Dispose() }
}

function Invoke-PackageRelease([string]$RepoRoot, [string[]]$ExtraArgs) {
    $scriptPath = Join-Path $RepoRoot 'scripts\build\package-release.ps1'
    $prev = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        $output = @(& $powershell -NoProfile -ExecutionPolicy Bypass -File $scriptPath -SkipDistCheck -AllowDirty @ExtraArgs 2>&1 | ForEach-Object { "$_" })
        $code = $LASTEXITCODE
    }
    finally { $ErrorActionPreference = $prev }
    return [pscustomobject]@{ ExitCode = $code; Output = ($output -join "`n") }
}

try {
    # --- 1. -X3Zip happy path ---------------------------------------------------
    Test-Case '-X3Zip happy path bundles x3, geometer, receipt, and all licenses' {
        $repo = New-FixtureReleaseRepo
        $x3Dir = New-ValidX3Payload
        $x3Zip = Join-Path $scratch 'valid-x3.zip'
        New-ZipFromDirectory $x3Dir $x3Zip
        $outDir = Join-Path $scratch 'out-zip-happy'

        $res = Invoke-PackageRelease $repo @('-OutputDirectory', $outDir, '-X3Zip', $x3Zip)
        Assert-True ($res.ExitCode -eq 0) "package-release failed ($($res.ExitCode)): $($res.Output)"

        $allZip = Join-Path $outDir 'agent-monkey-2026.12.25.0.zip'
        Assert-True (Test-Path -LiteralPath $allZip -PathType Leaf) 'missing combined zip'
        Assert-True (Test-Path -LiteralPath (Join-Path $outDir 'agent-monkey-2026.12.25.0-net10.0.zip') -PathType Leaf) 'missing net10.0 zip'
        Assert-True (Test-Path -LiteralPath (Join-Path $outDir 'SHA256SUMS.txt') -PathType Leaf) 'missing SHA256SUMS.txt'

        $archive = [IO.Compression.ZipFile]::OpenRead($allZip)
        try {
            $names = @($archive.Entries | ForEach-Object { $_.FullName })
            Assert-True ($names -contains 'tools/x3/x3.exe') 'missing tools/x3/x3.exe'
            Assert-True ($names -contains 'tools/x3/geometer.exe') 'missing tools/x3/geometer.exe'
            Assert-True ($names -contains 'tools/x3/native-build-receipt.json') 'missing tools/x3/native-build-receipt.json'
            Assert-True ($names -contains 'tools/x3/licenses/wavenumber/LICENSE') 'missing wavenumber LICENSE'
            foreach ($lic in $geometerLicenses) {
                Assert-True ($names -contains "tools/x3/$lic") "missing tools/x3/$lic"
            }
        }
        finally { $archive.Dispose() }
    }

    # --- 2. -X3Dir happy path strips stray files --------------------------------
    Test-Case '-X3Dir copies only expected payload members and ignores stray files' {
        $repo = New-FixtureReleaseRepo
        $x3Dir = New-ValidX3Payload
        [IO.File]::WriteAllText((Join-Path $x3Dir 'debug.pdb'), 'pdb', $utf8)
        [IO.File]::WriteAllText((Join-Path $x3Dir 'stray.ps1'), 'Write-Host stray', $utf8)
        $outDir = Join-Path $scratch 'out-dir-happy'

        $res = Invoke-PackageRelease $repo @('-OutputDirectory', $outDir, '-X3Dir', $x3Dir)
        Assert-True ($res.ExitCode -eq 0) "package-release -X3Dir failed: $($res.Output)"

        $archive = [IO.Compression.ZipFile]::OpenRead((Join-Path $outDir 'agent-monkey-2026.12.25.0.zip'))
        try {
            $names = @($archive.Entries | ForEach-Object { $_.FullName })
            Assert-True ($names -contains 'tools/x3/x3.exe') 'missing tools/x3/x3.exe'
            Assert-True ($names -notcontains 'tools/x3/debug.pdb') 'stray debug.pdb leaked into zip'
            Assert-True ($names -notcontains 'tools/x3/stray.ps1') 'stray.ps1 leaked into zip'
        }
        finally { $archive.Dispose() }
    }

    # --- 3. Zip-slip & duplicate entry rejection --------------------------------
    Test-Case 'zip-slip traversal, rooted paths, drive paths, and duplicate entries are rejected' {
        $repo = New-FixtureReleaseRepo
        foreach ($bad in @(
                @{ Label = 'traversal'; Entries = @([pscustomobject]@{ Name = '../escaped.txt'; Content = 'evil' }); Pattern = 'zip-slip|traversal' },
                @{ Label = 'rooted'; Entries = @([pscustomobject]@{ Name = '/rooted.txt'; Content = 'evil' }); Pattern = 'zip-slip|rooted' },
                @{ Label = 'drive'; Entries = @([pscustomobject]@{ Name = 'C:\evil.txt'; Content = 'evil' }); Pattern = 'zip-slip|rooted|drive' },
                @{ Label = 'duplicate'; Entries = @([pscustomobject]@{ Name = 'x3.exe'; Content = 'a' }, [pscustomobject]@{ Name = 'X3.EXE'; Content = 'b' }); Pattern = 'duplicate entry' }
            )) {
            $badZip = Join-Path $scratch ("bad-$($bad.Label).zip")
            New-RawZip $badZip $bad.Entries
            $outDir = Join-Path $scratch ("out-bad-$($bad.Label)")
            $res = Invoke-PackageRelease $repo @('-OutputDirectory', $outDir, '-X3Zip', $badZip)
            Assert-True ($res.ExitCode -ne 0) "$($bad.Label) zip unexpectedly succeeded"
            Assert-True ($res.Output -match $bad.Pattern) "$($bad.Label) wrong error: $($res.Output)"
            Assert-True (-not (Test-Path -LiteralPath (Join-Path $outDir 'agent-monkey-2026.12.25.0\tools\escaped.txt'))) 'escaped file written'
        }
    }

    # --- 4. Nested top-level folder diagnostic ----------------------------------
    Test-Case 'nested top-level folder in -X3Zip fails with clear diagnostic' {
        $repo = New-FixtureReleaseRepo
        $x3Dir = New-ValidX3Payload
        $nestedZip = Join-Path $scratch 'nested-x3.zip'
        New-ZipFromDirectory $x3Dir $nestedZip 'x3-2026.12.25-windows-x64'
        $outDir = Join-Path $scratch 'out-nested'

        $res = Invoke-PackageRelease $repo @('-OutputDirectory', $outDir, '-X3Zip', $nestedZip)
        Assert-True ($res.ExitCode -ne 0) 'nested zip unexpectedly succeeded'
        Assert-True ($res.Output -match 'nested top-level folder') "wrong error: $($res.Output)"
    }

    # --- 5. Required files & receipt validation ---------------------------------
    Test-Case 'missing geometer, missing licenses, missing receipt, and tampered binaries fail' {
        $repo = New-FixtureReleaseRepo

        # Missing geometer fails by default, passes with -AllowMissingGeometer
        $noGeoDir = New-ValidX3Payload -OmitGeometer
        $resNoGeo = Invoke-PackageRelease $repo @('-OutputDirectory', (Join-Path $scratch 'out-nogeo-fail'), '-X3Dir', $noGeoDir)
        Assert-True ($resNoGeo.ExitCode -ne 0 -and $resNoGeo.Output -match 'missing required geometer\.exe') "missing geometer should fail: $($resNoGeo.Output)"
        $resAllow = Invoke-PackageRelease $repo @('-OutputDirectory', (Join-Path $scratch 'out-nogeo-ok'), '-X3Dir', $noGeoDir, '-AllowMissingGeometer')
        Assert-True ($resAllow.ExitCode -eq 0) "-AllowMissingGeometer should succeed: $($resAllow.Output)"

        # Missing wavenumber LICENSE fails
        $noWnLic = New-ValidX3Payload -OmitLicense 'licenses/wavenumber/LICENSE'
        $resWn = Invoke-PackageRelease $repo @('-OutputDirectory', (Join-Path $scratch 'out-nown'), '-X3Dir', $noWnLic)
        Assert-True ($resWn.ExitCode -ne 0 -and $resWn.Output -match 'licenses\\wavenumber\\LICENSE') "missing wavenumber license should fail: $($resWn.Output)"

        # Missing one of the 9 Geometer licenses fails
        $noGeoLic = New-ValidX3Payload -OmitLicense 'licenses/geometer/RAPIDJSON_LICENSE.txt'
        $resGeoLic = Invoke-PackageRelease $repo @('-OutputDirectory', (Join-Path $scratch 'out-nogeolic'), '-X3Dir', $noGeoLic)
        Assert-True ($resGeoLic.ExitCode -ne 0 -and $resGeoLic.Output -match 'RAPIDJSON_LICENSE\.txt') "missing geometer license should fail: $($resGeoLic.Output)"

        # Missing native-build-receipt.json fails
        $noReceipt = New-ValidX3Payload -OmitReceipt
        $resRec = Invoke-PackageRelease $repo @('-OutputDirectory', (Join-Path $scratch 'out-norec'), '-X3Dir', $noReceipt)
        Assert-True ($resRec.ExitCode -ne 0 -and $resRec.Output -match 'native-build-receipt\.json') "missing receipt should fail: $($resRec.Output)"

        # Tampered x3.exe hash mismatch fails
        $tamperedDir = New-ValidX3Payload
        [IO.File]::WriteAllBytes((Join-Path $tamperedDir 'x3.exe'), $utf8.GetBytes('tampered-x3'))
        $resTamp = Invoke-PackageRelease $repo @('-OutputDirectory', (Join-Path $scratch 'out-tampered'), '-X3Dir', $tamperedDir)
        Assert-True ($resTamp.ExitCode -ne 0 -and $resTamp.Output -match 'does not match native-build-receipt\.json') "tampered x3 should fail: $($resTamp.Output)"

        # Empty licenses closure in native-build-receipt.json fails
        $emptyLicDir = New-ValidX3Payload
        $recPath = Join-Path $emptyLicDir 'native-build-receipt.json'
        $recObj = Get-Content -LiteralPath $recPath -Raw -Encoding UTF8 | ConvertFrom-Json
        $recObj.licenses = @()
        [IO.File]::WriteAllText($recPath, (($recObj | ConvertTo-Json -Depth 6) + "`n"), $utf8)
        $resEmptyLic = Invoke-PackageRelease $repo @('-OutputDirectory', (Join-Path $scratch 'out-emptylic'), '-X3Dir', $emptyLicDir)
        Assert-True ($resEmptyLic.ExitCode -ne 0 -and $resEmptyLic.Output -match "non-empty 'licenses' closure") "empty licenses receipt should fail: $($resEmptyLic.Output)"
    }

    # --- 6. -Sign catches in-place mutation of tools\x3\ ------------------------
    Test-Case '-Sign fails loudly if signing mutates tools\x3\ binaries against native-build-receipt.json' {
        $repo = New-FixtureReleaseRepo
        $x3Dir = New-ValidX3Payload
        $stubSigner = Join-Path $scratch 'mutating-signer.ps1'
        @'
param(
    [switch]$SkipSigned,
    [int]$Jobs = 6,
    [Parameter(ValueFromRemainingArguments = $true)]
    [string[]]$Targets
)
foreach ($t in $Targets) {
    if ($t -like '*tools\x3\x3.exe') {
        [IO.File]::AppendAllText($t, '-MUTATED-BY-SIGNER')
    }
}
exit 0
'@ | Set-Content -LiteralPath $stubSigner -Encoding ASCII

        $outDir = Join-Path $scratch 'out-sign-mutated'
        $res = Invoke-PackageRelease $repo @('-OutputDirectory', $outDir, '-X3Dir', $x3Dir, '-Sign', '-SigningScript', $stubSigner)
        Assert-True ($res.ExitCode -ne 0) 'mutating signer unexpectedly succeeded'
        Assert-True ($res.Output -match 'Signing mutated tools\\x3\\ binaries') "wrong error: $($res.Output)"
        Assert-True (-not (Test-Path -LiteralPath (Join-Path $outDir 'agent-monkey-2026.12.25.0.zip'))) 'zip should not be emitted on post-sign receipt mismatch'
    }

    # --- 7. Deterministic zip output --------------------------------------------
    Test-Case 'Write-DeterministicZip produces byte-identical archives with fixed timestamps and ordinal ordering' {
        $repo = New-FixtureReleaseRepo
        $x3Dir = New-ValidX3Payload
        $out1 = Join-Path $scratch 'out-det-1'
        $out2 = Join-Path $scratch 'out-det-2'

        $r1 = Invoke-PackageRelease $repo @('-OutputDirectory', $out1, '-X3Dir', $x3Dir)
        Assert-True ($r1.ExitCode -eq 0) "run 1 failed: $($r1.Output)"

        # Shift file timestamps on source files to prove mtime does not affect output bytes.
        (Get-Item -LiteralPath (Join-Path $repo 'README.md')).LastWriteTimeUtc = [DateTime]::UtcNow.AddDays(-10)
        (Get-Item -LiteralPath (Join-Path $x3Dir 'x3.exe')).LastWriteTimeUtc = [DateTime]::UtcNow.AddDays(-5)

        $r2 = Invoke-PackageRelease $repo @('-OutputDirectory', $out2, '-X3Dir', $x3Dir)
        Assert-True ($r2.ExitCode -eq 0) "run 2 failed: $($r2.Output)"

        $z1 = Join-Path $out1 'agent-monkey-2026.12.25.0.zip'
        $z2 = Join-Path $out2 'agent-monkey-2026.12.25.0.zip'
        $h1 = (Get-FileHash -LiteralPath $z1 -Algorithm SHA256).Hash
        $h2 = (Get-FileHash -LiteralPath $z2 -Algorithm SHA256).Hash
        Assert-True ($h1 -ceq $h2) "zip hashes differ across identical inputs: $h1 vs $h2"

        $archive = [IO.Compression.ZipFile]::OpenRead($z1)
        try {
            $names = @($archive.Entries | ForEach-Object { $_.FullName })
            $sorted = [string[]]$names.Clone()
            [Array]::Sort($sorted, [StringComparer]::Ordinal)
            Assert-True (($names -join '|') -ceq ($sorted -join '|')) 'zip entries are not sorted in Ordinal order'
            foreach ($entry in $archive.Entries) {
                Assert-True ($entry.LastWriteTime.Year -eq 1980 -and $entry.LastWriteTime.Month -eq 1 -and $entry.LastWriteTime.Day -eq 1) "entry '$($entry.FullName)' has non-fixed timestamp $($entry.LastWriteTime)"
            }
        }
        finally { $archive.Dispose() }
    }

    # --- 8. Install-AgentMonkeyBundledX3 & Write-ExtensionStatus ----------------
    Test-Case 'Install-AgentMonkeyBundledX3 handles fresh install, repeat, locked rename-aside, atomic licenses swap, stale geometer cleanup, and status output' {
        $fakeRoot = New-FixtureReleaseRepo
        $fakeData = Join-Path $scratch ('appdata-' + [guid]::NewGuid().ToString('N'))
        New-Item -ItemType Directory -Path $fakeData | Out-Null

        $toolsX3 = Join-Path $fakeRoot 'tools\x3'
        $null = New-ValidX3Payload -Directory $toolsX3 -X3Content 'x3-v1' -GeometerContent 'geo-v1'

        # Run inside an isolated PowerShell process overriding Get-ExtensionDataDirectory and $script:ExtensionRoot.
        $harness = Join-Path $scratch 'hook-harness.ps1'
        @'
param([string]$FakeRoot, [string]$FakeData, [string]$Mode)
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$mod = Import-Module (Join-Path $FakeRoot 'scripts\AltiumExtension.psm1') -Force -PassThru
& $mod { $script:ExtensionRoot = $args[0] } $FakeRoot
. (Join-Path $FakeRoot 'scripts\extension-hooks.ps1')
function Get-ExtensionDataDirectory { return $FakeData }

if ($Mode -eq 'install') {
    $res = Install-AgentMonkeyBundledX3
    Write-Output "INSTALLED:$res"
}
elseif ($Mode -eq 'locked-install') {
    $binX3 = Join-Path $FakeData 'bin\x3.exe'
    # FileShare.Delete without Read/Write reproduces a locked file where Get-FileHash fails
    # and rename-aside Move-Item succeeds.
    $fs = [IO.File]::Open($binX3, [IO.FileMode]::Open, [IO.FileAccess]::ReadWrite, [IO.FileShare]::Delete)
    try {
        $res = Install-AgentMonkeyBundledX3
        Write-Output "INSTALLED:$res"
    }
    finally {
        $fs.Dispose()
    }
}
elseif ($Mode -eq 'status') {
    Write-ExtensionStatus ([pscustomobject]@{ Hosts = @() })
}
'@ | Set-Content -LiteralPath $harness -Encoding UTF8

        # Fresh install
        $outFresh = @(& $powershell -NoProfile -ExecutionPolicy Bypass -File $harness -FakeRoot $fakeRoot -FakeData $fakeData -Mode 'install' 2>&1 | ForEach-Object { "$_" })
        Assert-True ($LASTEXITCODE -eq 0) "fresh install failed: $($outFresh -join '; ')"
        Assert-True ((Get-Content -LiteralPath (Join-Path $fakeData 'bin\x3.exe') -Raw) -eq 'x3-v1') 'x3.exe not copied'
        Assert-True ((Get-Content -LiteralPath (Join-Path $fakeData 'bin\geometer.exe') -Raw) -eq 'geo-v1') 'geometer.exe not copied'
        Assert-True (Test-Path -LiteralPath (Join-Path $fakeData 'bin\licenses\geometer\OCCT_LICENSE_LGPL_21.txt') -PathType Leaf) 'licenses not copied'

        # Status reports both x3 CLI and Geometer
        $outStatus = @(& $powershell -NoProfile -ExecutionPolicy Bypass -File $harness -FakeRoot $fakeRoot -FakeData $fakeData -Mode 'status' 2>&1 | ForEach-Object { "$_" }) -join "`n"
        Assert-True ($LASTEXITCODE -eq 0) "status failed: $outStatus"
        Assert-True ($outStatus -match 'x3 CLI: .*x3\.exe') "status missing x3 CLI: $outStatus"
        Assert-True ($outStatus -match 'Geometer: .*geometer\.exe') "status missing Geometer: $outStatus"

        # Idempotent repeat install
        $outRepeat = @(& $powershell -NoProfile -ExecutionPolicy Bypass -File $harness -FakeRoot $fakeRoot -FakeData $fakeData -Mode 'install' 2>&1 | ForEach-Object { "$_" })
        Assert-True ($LASTEXITCODE -eq 0) "repeat install failed: $($outRepeat -join '; ')"

        # Update x3.exe while destination is exclusively locked against Get-FileHash/Copy-Item
        [IO.File]::WriteAllBytes((Join-Path $toolsX3 'x3.exe'), $utf8.GetBytes('x3-v2'))
        $outLocked = @(& $powershell -NoProfile -ExecutionPolicy Bypass -File $harness -FakeRoot $fakeRoot -FakeData $fakeData -Mode 'locked-install' 2>&1 | ForEach-Object { "$_" })
        Assert-True ($LASTEXITCODE -eq 0) "locked install failed: $($outLocked -join '; ')"
        Assert-True ((Get-Content -LiteralPath (Join-Path $fakeData 'bin\x3.exe') -Raw) -eq 'x3-v2') 'locked x3.exe was not replaced'

        # Junction inside destination licenses\ must be rejected by Assert-ExtensionPlainPath
        $targetElsewhere = Join-Path $scratch 'elsewhere-lic'
        New-Item -ItemType Directory -Path $targetElsewhere | Out-Null
        $junc = Join-Path $fakeData 'bin\licenses\linked'
        New-Item -ItemType Junction -Path $junc -Target $targetElsewhere | Out-Null
        try {
            $prev = $ErrorActionPreference; $ErrorActionPreference = 'Continue'
            $outJunc = @(& $powershell -NoProfile -ExecutionPolicy Bypass -File $harness -FakeRoot $fakeRoot -FakeData $fakeData -Mode 'install' 2>&1 | ForEach-Object { "$_" }) -join "`n"
            $juncCode = $LASTEXITCODE
            $ErrorActionPreference = $prev
            Assert-True ($juncCode -ne 0) 'junction inside licenses\ was not rejected'
        }
        finally {
            if (Test-Path -LiteralPath $junc) { [IO.Directory]::Delete($junc, $false) }
        }

        # Reinstalling without geometer.exe removes stale geometer.exe and status reports absence
        Remove-Item -LiteralPath (Join-Path $toolsX3 'geometer.exe') -Force
        $outNoGeo = @(& $powershell -NoProfile -ExecutionPolicy Bypass -File $harness -FakeRoot $fakeRoot -FakeData $fakeData -Mode 'install' 2>&1 | ForEach-Object { "$_" })
        Assert-True ($LASTEXITCODE -eq 0) "reinstall without geometer failed: $($outNoGeo -join '; ')"
        Assert-True (-not (Test-Path -LiteralPath (Join-Path $fakeData 'bin\geometer.exe'))) 'stale geometer.exe was not removed'

        $outStatusNoGeo = @(& $powershell -NoProfile -ExecutionPolicy Bypass -File $harness -FakeRoot $fakeRoot -FakeData $fakeData -Mode 'status' 2>&1 | ForEach-Object { "$_" }) -join "`n"
        Assert-True ($outStatusNoGeo -match 'Geometer: not found alongside x3\.exe') "status did not report missing Geometer: $outStatusNoGeo"
    }

    # --- 9. -UnifiedOnly emits only unified zip and 1-entry SHA256SUMS.txt ------
    Test-Case '-UnifiedOnly emits only the unified release zip and a matching 1-entry SHA256SUMS.txt' {
        $repo = New-FixtureReleaseRepo
        $x3Dir = New-ValidX3Payload
        $outDir = Join-Path $scratch 'out-unified-only'

        $res = Invoke-PackageRelease $repo @('-OutputDirectory', $outDir, '-X3Dir', $x3Dir, '-UnifiedOnly')
        Assert-True ($res.ExitCode -eq 0) "package-release -UnifiedOnly failed ($($res.ExitCode)): $($res.Output)"

        $zips = @(Get-ChildItem -LiteralPath $outDir -Filter '*.zip' -File | ForEach-Object { $_.Name })
        Assert-True ($zips.Count -eq 1) "expected exactly 1 zip, found $($zips.Count): $($zips -join ', ')"
        Assert-True ($zips[0] -ceq 'agent-monkey-2026.12.25.0.zip') "unexpected zip name: $($zips[0])"
        Assert-True (-not (Test-Path -LiteralPath (Join-Path $outDir 'agent-monkey-2026.12.25.0-net8.0.zip'))) 'per-runtime net8.0 zip should not exist'
        Assert-True (-not (Test-Path -LiteralPath (Join-Path $outDir 'agent-monkey-2026.12.25.0-net10.0.zip'))) 'per-runtime net10.0 zip should not exist'

        $sumsPath = Join-Path $outDir 'SHA256SUMS.txt'
        Assert-True (Test-Path -LiteralPath $sumsPath -PathType Leaf) 'missing SHA256SUMS.txt'
        $sumLines = @((Get-Content -LiteralPath $sumsPath -Encoding UTF8) | Where-Object { -not [string]::IsNullOrWhiteSpace($_) })
        Assert-True ($sumLines.Count -eq 1) "expected 1 line in SHA256SUMS.txt, found $($sumLines.Count)"

        $expectedHash = (Get-FileHash -LiteralPath (Join-Path $outDir $zips[0]) -Algorithm SHA256).Hash.ToLowerInvariant()
        Assert-True ($sumLines[0] -ceq "$expectedHash  agent-monkey-2026.12.25.0.zip") "SHA256SUMS.txt entry mismatch: '$($sumLines[0])'"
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
Write-Host "PASS: $passed release bundle tests"
