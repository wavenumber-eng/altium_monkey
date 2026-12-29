<#
.SYNOPSIS
Builds offline end-user release zip bundles and SHA256SUMS.txt from dist/.

.DESCRIPTION
Stages a clean, standalone end-user layout under artifacts/release/agent-monkey-<version>/
containing README.md, LICENSE, NOTICE.md, identity.json, altium-releases.json, install.ps1,
uninstall.ps1, status.ps1, scripts/AltiumExtension.psm1, scripts/extension-hooks.ps1,
scripts/install/setup-clients.ps1, and dist/<runtime>/ packages.

Sanitizes build-provenance.json inside the staged copy only (never mutates committed dist/),
optionally Authenticode-signs every .dll, .exe, .ps1, and .psm1 via -SigningScript or
$env:WINDOWS_SIGNING_SCRIPT (invoked as: <signer> -SkipSigned -Jobs <n> <files...>, then
verified with Get-AuthenticodeSignature Status == Valid and a timestamp certificate), and emits:
  - agent-monkey-<version>.zip              (all 3 Altium runtimes)
  - agent-monkey-<version>-<runtime>.zip    (one zip per runtime; omitted when -UnifiedOnly is set)
  - SHA256SUMS.txt

.EXAMPLE
powershell -ExecutionPolicy Bypass -File .\scripts\build\package-release.ps1
powershell -ExecutionPolicy Bypass -File .\scripts\build\package-release.ps1 -UnifiedOnly
powershell -ExecutionPolicy Bypass -File .\scripts\build\package-release.ps1 -Sign -SigningScript C:\path\to\sign.ps1
#>
param(
    [string]$OutputDirectory = '',
    [string]$ReleaseRef = '',
    [string]$X3Zip = '',
    [string]$X3Dir = '',
    [switch]$AllowMissingGeometer,
    [switch]$AllowDirty,
    [switch]$Sign,
    [string]$SigningScript = '',
    [switch]$SkipDistCheck,
    [switch]$UnifiedOnly
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

Import-Module (Join-Path (Split-Path -Parent $PSScriptRoot) 'AltiumExtension.psm1') -Force
Add-Type -AssemblyName System.IO.Compression
Add-Type -AssemblyName System.IO.Compression.FileSystem

$root = Get-ExtensionRoot
$identity = Read-ExtensionIdentity
$version = [string]$identity.version
if ([string]::IsNullOrWhiteSpace($version)) {
    throw 'identity.json must specify a non-empty version.'
}

if (-not $SkipDistCheck) {
    Test-ExtensionDist
}

$distDir = Get-ExtensionDistDirectory
$packages = @(Get-ExtensionPackages)
if ($packages.Count -eq 0) {
    throw 'identity.json declares no packages.'
}

$outRoot = if ([string]::IsNullOrWhiteSpace($OutputDirectory)) {
    Join-Path $root 'artifacts\release'
}
else {
    [IO.Path]::GetFullPath($OutputDirectory)
}
New-Item -ItemType Directory -Path $outRoot -Force | Out-Null

$stageRoot = Join-Path $outRoot "agent-monkey-$version"
if (Test-Path -LiteralPath $stageRoot) {
    Remove-Item -LiteralPath $stageRoot -Recurse -Force
}
New-Item -ItemType Directory -Path $stageRoot -Force | Out-Null

$topLevelFiles = @(
    'README.md',
    'LICENSE',
    'NOTICE.md',
    'identity.json',
    'altium-releases.json',
    'install.ps1',
    'uninstall.ps1',
    'status.ps1',
    'scripts/AltiumExtension.psm1',
    'scripts/extension-hooks.ps1',
    'scripts/install/setup-clients.ps1'
)

foreach ($rel in $topLevelFiles) {
    $src = Join-Path $root $rel
    if (-not (Test-Path -LiteralPath $src -PathType Leaf)) {
        throw "Required release file is missing: $rel"
    }
    $dst = Join-Path $stageRoot $rel
    New-Item -ItemType Directory -Path (Split-Path -Parent $dst) -Force | Out-Null
    Copy-Item -LiteralPath $src -Destination $dst
}

$utf8NoBom = New-Object Text.UTF8Encoding($false)
# Determine whether the extension source tree (outside committed dist/) has uncommitted changes.
# package.ps1 deletes dist/<pkg> before running git status, so dist/*/build-provenance.json
# reports source_dirty=true inside a repo where dist/ is tracked. When Test-ExtensionDist has
# verified every source_paths SHA-256 against dist/, git cleanliness outside dist/ is authoritative.
$inGitWorktree = $false
$sourceTreeDirty = $false
if ($null -ne (Get-Command git -CommandType Application -ErrorAction SilentlyContinue)) {
    $prevEap = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        $inside = @(& git --no-optional-locks -C $root rev-parse --is-inside-work-tree 2>$null)
        if ($LASTEXITCODE -eq 0 -and $inside -contains 'true') {
            $inGitWorktree = $true
            $dirtyLines = @(& git --no-optional-locks -C $root status --porcelain --untracked-files=all -- . ':(exclude)dist' 2>$null)
            if ($LASTEXITCODE -eq 0) {
                $sourceTreeDirty = $dirtyLines.Count -gt 0
            }
            else {
                $sourceTreeDirty = $true
            }
        }
    }
    finally {
        $ErrorActionPreference = $prevEap
    }
}

foreach ($pkg in $packages) {
    $pkgName = [string]$pkg.name
    $srcPkg = Join-Path $distDir $pkgName
    if (-not (Test-Path -LiteralPath $srcPkg -PathType Container)) {
        throw "Committed package directory missing: $srcPkg. Run scripts/build/update-dist.ps1 first."
    }
    $dstPkg = Join-Path (Join-Path $stageRoot 'dist') $pkgName
    New-Item -ItemType Directory -Path (Split-Path -Parent $dstPkg) -Force | Out-Null
    Copy-Item -LiteralPath $srcPkg -Destination $dstPkg -Recurse

    # Verify standalone NativeAOT bridge (agent-monkey-bridge.exe without framework-dependent .dll).
    $bridgeExe = Join-Path $dstPkg 'agent-monkey-bridge.exe'
    $bridgeDll = Join-Path $dstPkg 'agent-monkey-bridge.dll'
    if (-not (Test-Path -LiteralPath $bridgeExe -PathType Leaf)) {
        throw "Package '$pkgName' is missing agent-monkey-bridge.exe."
    }
    if (Test-Path -LiteralPath $bridgeDll -PathType Leaf) {
        throw "Package '$pkgName' contains framework-dependent agent-monkey-bridge.dll; rebuild dist/ with MSVC NativeAOT."
    }

    # Sanitize build-provenance.json inside the staged copy only.
    $provPath = Join-Path $dstPkg 'build-provenance.json'
    if (-not (Test-Path -LiteralPath $provPath -PathType Leaf)) {
        throw "Package '$pkgName' is missing build-provenance.json."
    }
    $prov = Get-Content -LiteralPath $provPath -Raw -Encoding UTF8 | ConvertFrom-Json
    $provDirty = [bool](Get-ExtensionProperty $prov 'source_dirty' $false)
    $isDirty = if ($inGitWorktree -and -not $SkipDistCheck) { $sourceTreeDirty } else { $provDirty -or $sourceTreeDirty }
    if ($isDirty -and -not $AllowDirty) {
        throw "Extension source tree has uncommitted changes outside dist/ (or package '$pkgName' was built dirty). Commit changes and re-run update-dist.ps1, or pass -AllowDirty for a dry-run."
    }
    $prov.source_commit = $ReleaseRef
    $prov.source_dirty = $isDirty
    $sanitized = ($prov | ConvertTo-Json -Depth 10) + "`n"
    [IO.File]::WriteAllText($provPath, $sanitized, $utf8NoBom)
}

function Expand-SafeZipArchive([string]$ZipPath, [string]$DestinationDir) {
    $maxEntries = 2000
    $maxTotalBytes = 512L * 1024L * 1024L
    $destFull = [IO.Path]::GetFullPath($DestinationDir).TrimEnd('\') + '\'
    $archive = [IO.Compression.ZipFile]::OpenRead([IO.Path]::GetFullPath($ZipPath))
    try {
        if ($archive.Entries.Count -gt $maxEntries) {
            throw "Archive '$ZipPath' has $($archive.Entries.Count) entries, exceeding limit $maxEntries."
        }
        $seen = @{}
        $totalWritten = 0L
        $buffer = New-Object byte[] 65536
        foreach ($entry in $archive.Entries) {
            $rawName = [string]$entry.FullName
            if ([string]::IsNullOrWhiteSpace($rawName) -or $rawName.IndexOf([char]0) -ge 0) {
                throw "Archive '$ZipPath' contains an empty or malformed entry name."
            }
            if ($rawName.StartsWith('/') -or $rawName.StartsWith('\') -or $rawName -match '^[A-Za-z]:') {
                throw "Archive entry has a rooted or drive-qualified path (zip-slip): $rawName"
            }
            $isDir = $rawName.EndsWith('/') -or $rawName.EndsWith('\')
            $normalized = $rawName.Replace('\', '/')
            $segments = @($normalized.Split('/'))
            $cleanSegments = New-Object System.Collections.Generic.List[string]
            foreach ($seg in $segments) {
                if ($seg -eq '') { continue }
                if ($seg -eq '.' -or $seg -eq '..' -or $seg -match '^[A-Za-z]:') {
                    throw "Archive entry contains a traversal segment (zip-slip): $rawName"
                }
                $cleanSegments.Add($seg)
            }
            if ($cleanSegments.Count -eq 0) {
                if ($isDir) { continue }
                throw "Archive entry resolves to an empty relative path: $rawName"
            }
            $relPath = ($cleanSegments.ToArray()) -join '\'
            $targetPath = [IO.Path]::GetFullPath((Join-Path $DestinationDir $relPath))
            if (-not $targetPath.StartsWith($destFull, [StringComparison]::OrdinalIgnoreCase)) {
                throw "Archive entry escapes destination directory (zip-slip): $rawName"
            }
            if ($isDir) {
                New-Item -ItemType Directory -Path $targetPath -Force | Out-Null
                Assert-ExtensionPlainPath $targetPath
                continue
            }
            $key = $relPath.ToLowerInvariant()
            if ($seen.ContainsKey($key)) {
                throw "Archive '$ZipPath' contains duplicate entry: $rawName"
            }
            $seen[$key] = $true
            if ($entry.Length -lt 0 -or ($totalWritten + $entry.Length) -gt $maxTotalBytes) {
                throw "Archive '$ZipPath' exceeds uncompressed size budget ($maxTotalBytes bytes)."
            }
            $parentDir = Split-Path -Parent $targetPath
            New-Item -ItemType Directory -Path $parentDir -Force | Out-Null
            Assert-ExtensionPlainPath $parentDir
            $inStream = $entry.Open()
            try {
                $outStream = [IO.File]::Open($targetPath, [IO.FileMode]::CreateNew, [IO.FileAccess]::Write)
                try {
                    while (($read = $inStream.Read($buffer, 0, $buffer.Length)) -gt 0) {
                        $totalWritten += $read
                        if ($totalWritten -gt $maxTotalBytes) {
                            throw "Archive '$ZipPath' exceeded uncompressed size budget during extraction."
                        }
                        $outStream.Write($buffer, 0, $read)
                    }
                }
                finally {
                    $outStream.Dispose()
                }
            }
            finally {
                $inStream.Dispose()
            }
        }
    }
    finally {
        $archive.Dispose()
    }
}

function Test-StagedX3Receipt([string]$X3Stage, [switch]$PostSign) {
    $receiptPath = Join-Path $X3Stage 'native-build-receipt.json'
    if (-not (Test-Path -LiteralPath $receiptPath -PathType Leaf)) {
        throw "Bundled x3 payload is missing required native-build-receipt.json at $receiptPath."
    }
    try {
        $receipt = Get-Content -LiteralPath $receiptPath -Raw -Encoding UTF8 | ConvertFrom-Json
    }
    catch {
        throw "Bundled native-build-receipt.json at $receiptPath is not valid JSON: $($_.Exception.Message)"
    }
    $artifact = Get-ExtensionProperty $receipt 'artifact' $null
    if ($null -eq $artifact) {
        throw "Bundled native-build-receipt.json is missing 'artifact'."
    }

    $verifyFileEntry = {
        param([object]$Item, [string]$Kind)
        $name = [string](Get-ExtensionProperty $Item 'name')
        $expectedBytes = [long](Get-ExtensionProperty $Item 'bytes' -1)
        $expectedSha = ([string](Get-ExtensionProperty $Item 'sha256')).ToLowerInvariant()
        if ([string]::IsNullOrWhiteSpace($name) -or $expectedBytes -le 0 -or $expectedSha -notmatch '^[0-9a-f]{64}$') {
            throw "Bundled native-build-receipt.json has a malformed $Kind record."
        }
        if ($name.StartsWith('/') -or $name.StartsWith('\') -or $name -match '^[A-Za-z]:' -or $name.Replace('\', '/').Split('/') -contains '..') {
            throw "Bundled native-build-receipt.json has an unsafe $Kind path: $name"
        }
        $fullPath = [IO.Path]::GetFullPath((Join-Path $X3Stage $name.Replace('/', '\')))
        $stageFull = [IO.Path]::GetFullPath($X3Stage).TrimEnd('\') + '\'
        if (-not $fullPath.StartsWith($stageFull, [StringComparison]::OrdinalIgnoreCase)) {
            throw "Bundled native-build-receipt.json $Kind path escapes stage: $name"
        }
        if (-not (Test-Path -LiteralPath $fullPath -PathType Leaf)) {
            throw "Bundled native-build-receipt.json lists $Kind '$name', which is missing from $X3Stage."
        }
        $actualBytes = (Get-Item -LiteralPath $fullPath).Length
        $actualSha = (Get-FileHash -LiteralPath $fullPath -Algorithm SHA256).Hash.ToLowerInvariant()
        if ($actualBytes -ne $expectedBytes -or $actualSha -ne $expectedSha) {
            $detail = "$name (expected bytes=$expectedBytes sha256=$expectedSha; actual bytes=$actualBytes sha256=$actualSha)"
            if ($PostSign -and ($Kind -eq 'artifact' -or $Kind -eq 'companion')) {
                throw "Signing mutated tools\x3\ binaries so tools\x3\native-build-receipt.json no longer matches: $detail. Pass a pre-signed x3 archive whose binaries already match native-build-receipt.json so x3.exe, geometer.exe, and native-build-receipt.json stay consistent."
            }
            throw "Bundled tools\x3\ $Kind does not match native-build-receipt.json: $detail"
        }
    }

    & $verifyFileEntry $artifact 'artifact'

    $companions = @(Get-ExtensionProperty $receipt 'companions' @())
    $recordedCompanions = @{}
    foreach ($comp in $companions) {
        if ($null -eq $comp) { continue }
        & $verifyFileEntry $comp 'companion'
        $recordedCompanions[([string]$comp.name).ToLowerInvariant()] = $true
    }
    $stagedGeo = Join-Path $X3Stage 'geometer.exe'
    if ((Test-Path -LiteralPath $stagedGeo -PathType Leaf) -and -not $recordedCompanions.ContainsKey('geometer.exe')) {
        throw "Bundled geometer.exe is present in $X3Stage but missing from native-build-receipt.json companions."
    }

    $licenses = @(Get-ExtensionProperty $receipt 'licenses' @() | Where-Object { $null -ne $_ })
    if ($licenses.Count -eq 0) {
        throw "Bundled native-build-receipt.json is missing a non-empty 'licenses' closure."
    }
    foreach ($lic in $licenses) {
        & $verifyFileEntry $lic 'license'
    }
}

$geometerRequiredLicenses = @(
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

function Test-StagedX3Payload([string]$X3Stage, [switch]$AllowMissingGeometerFlag) {
    $stagedX3 = Join-Path $X3Stage 'x3.exe'
    if (-not (Test-Path -LiteralPath $stagedX3 -PathType Leaf)) {
        $subDirs = @(Get-ChildItem -LiteralPath $X3Stage -Directory -Force)
        if ($subDirs.Count -eq 1 -and (Test-Path -LiteralPath (Join-Path $subDirs[0].FullName 'x3.exe') -PathType Leaf)) {
            throw "Bundled x3 archive wraps files in a nested top-level folder '$($subDirs[0].Name)'; pass a flat x3 archive with x3.exe at the archive root."
        }
        throw "Bundled x3 payload is missing a non-empty x3.exe at $stagedX3."
    }
    if ((Get-Item -LiteralPath $stagedX3).Length -le 0) {
        throw "Bundled x3 payload is missing a non-empty x3.exe at $stagedX3."
    }

    $wnLicense = Join-Path $X3Stage 'licenses\wavenumber\LICENSE'
    if (-not (Test-Path -LiteralPath $wnLicense -PathType Leaf) -or (Get-Item -LiteralPath $wnLicense).Length -le 0) {
        throw "Bundled x3 payload is missing required notice at $wnLicense."
    }

    $stagedGeo = Join-Path $X3Stage 'geometer.exe'
    if (-not (Test-Path -LiteralPath $stagedGeo -PathType Leaf)) {
        if (-not $AllowMissingGeometerFlag) {
            throw "Bundled x3 payload is missing required geometer.exe at $stagedGeo (pass -AllowMissingGeometer for a dev-only bundle without 3D/Geometer support)."
        }
    }
    else {
        if ((Get-Item -LiteralPath $stagedGeo).Length -le 0) {
            throw "Bundled geometer.exe at $stagedGeo is empty."
        }
        foreach ($relLic in $geometerRequiredLicenses) {
            $licPath = Join-Path $X3Stage $relLic.Replace('/', '\')
            if (-not (Test-Path -LiteralPath $licPath -PathType Leaf) -or (Get-Item -LiteralPath $licPath).Length -le 0) {
                throw "Bundled geometer.exe is missing required third-party notice: $relLic"
            }
        }
    }

    Test-StagedX3Receipt -X3Stage $X3Stage
}

if (-not [string]::IsNullOrWhiteSpace($X3Zip) -and -not [string]::IsNullOrWhiteSpace($X3Dir)) {
    throw 'Specify at most one of -X3Zip or -X3Dir.'
}

$hasStagedX3 = $false
$x3Stage = Join-Path $stageRoot 'tools\x3'
if (-not [string]::IsNullOrWhiteSpace($X3Zip) -or -not [string]::IsNullOrWhiteSpace($X3Dir)) {
    New-Item -ItemType Directory -Path $x3Stage -Force | Out-Null
    if (-not [string]::IsNullOrWhiteSpace($X3Zip)) {
        if (-not (Test-Path -LiteralPath $X3Zip -PathType Leaf)) {
            throw "X3 archive not found: $X3Zip"
        }
        Expand-SafeZipArchive -ZipPath $X3Zip -DestinationDir $x3Stage
    }
    else {
        if (-not (Test-Path -LiteralPath $X3Dir -PathType Container)) {
            throw "X3 directory not found: $X3Dir"
        }
        Assert-ExtensionPlainPath $X3Dir -Tree
        foreach ($fileName in @('x3.exe', 'geometer.exe', 'native-build-receipt.json')) {
            $srcFile = Join-Path $X3Dir $fileName
            if (Test-Path -LiteralPath $srcFile -PathType Leaf) {
                Copy-Item -LiteralPath $srcFile -Destination (Join-Path $x3Stage $fileName) -Force
            }
        }
        $srcLicDir = Join-Path $X3Dir 'licenses'
        if (Test-Path -LiteralPath $srcLicDir -PathType Container) {
            Copy-Item -LiteralPath $srcLicDir -Destination (Join-Path $x3Stage 'licenses') -Recurse -Force
        }
    }
    Test-StagedX3Payload -X3Stage $x3Stage -AllowMissingGeometerFlag:$AllowMissingGeometer
    $hasStagedX3 = $true
    $stagedGeo = Join-Path $x3Stage 'geometer.exe'
    Write-Host "Staged companion x3 bundle into tools\x3\ (x3.exe$(if (Test-Path -LiteralPath $stagedGeo) { ' + geometer.exe' } else { '' }))."
}

if (-not $Sign -and -not [string]::IsNullOrWhiteSpace($SigningScript)) {
    throw '-SigningScript was specified without -Sign. Pass -Sign to sign the staged release bundle.'
}

if ($Sign) {
    $signer = if (-not [string]::IsNullOrWhiteSpace($SigningScript)) {
        $SigningScript
    }
    else {
        [string]$env:WINDOWS_SIGNING_SCRIPT
    }
    if ([string]::IsNullOrWhiteSpace($signer) -or -not (Test-Path -LiteralPath $signer -PathType Leaf)) {
        throw 'Authenticode signing requires -SigningScript <path> or $env:WINDOWS_SIGNING_SCRIPT pointing to an executable signing script.'
    }

    $signExtensions = @('.dll', '.exe', '.ps1', '.psm1')
    $signTargets = @(Get-ChildItem -LiteralPath $stageRoot -Recurse -File -Force |
        Where-Object { $signExtensions -contains $_.Extension.ToLowerInvariant() } |
        Sort-Object FullName |
        ForEach-Object { $_.FullName })
    if ($signTargets.Count -eq 0) {
        throw 'No signable binaries or scripts found in staged release directory.'
    }

    Write-Host "Signing $($signTargets.Count) staged binaries and scripts via $signer..."
    $signerExt = [IO.Path]::GetExtension($signer).ToLowerInvariant()
    if ($signerExt -eq '.ps1') {
        $powershell = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
        & $powershell -NoProfile -ExecutionPolicy Bypass -File $signer -SkipSigned -Jobs 6 @signTargets
    }
    else {
        & $signer -SkipSigned -Jobs 6 @signTargets
    }
    if ($LASTEXITCODE -ne 0) {
        throw "Signing script failed with exit code $LASTEXITCODE."
    }

    if ($hasStagedX3) {
        Test-StagedX3Receipt -X3Stage $x3Stage -PostSign
    }

    $invalid = New-Object System.Collections.Generic.List[string]
    $subjects = New-Object System.Collections.Generic.HashSet[string]
    foreach ($file in $signTargets) {
        $sig = Get-AuthenticodeSignature -LiteralPath $file
        if ($sig.Status -ne 'Valid' -or $null -eq $sig.TimeStamperCertificate) {
            $rel = $file.Substring($stageRoot.Length + 1)
            $tsNote = if ($null -eq $sig.TimeStamperCertificate) { 'missing timestamp certificate' } else { $sig.StatusMessage }
            $invalid.Add("$rel ($($sig.Status): $tsNote)")
        }
        elseif ($null -ne $sig.SignerCertificate -and -not [string]::IsNullOrWhiteSpace($sig.SignerCertificate.Subject)) {
            $null = $subjects.Add($sig.SignerCertificate.Subject)
        }
    }
    if ($invalid.Count -gt 0) {
        $invalid | ForEach-Object { Write-Host "INVALID SIG: $_" }
        throw "$($invalid.Count) file(s) failed Authenticode signature verification."
    }
    $subjectSummary = if ($subjects.Count -gt 0) { " (signer: $(@($subjects) -join '; '))" } else { '' }
    Write-Host "Verified Valid timestamped Authenticode signatures on all $($signTargets.Count) files$subjectSummary."
}

function Write-DeterministicZip([string]$ZipPath, [string]$SourceRoot, [string[]]$IncludePackages) {
    if (Test-Path -LiteralPath $ZipPath) {
        Remove-Item -LiteralPath $ZipPath -Force
    }
    $pkgFilter = @{}
    foreach ($p in $IncludePackages) { $pkgFilter[$p.ToLowerInvariant()] = $true }

    $rootPrefix = [IO.Path]::GetFullPath($SourceRoot).TrimEnd('\') + '\'
    $byRel = @{}
    foreach ($file in @(Get-ChildItem -LiteralPath $SourceRoot -Recurse -File -Force)) {
        $rel = $file.FullName.Substring($rootPrefix.Length).Replace('\', '/')
        if ($rel.StartsWith('dist/', [StringComparison]::OrdinalIgnoreCase)) {
            $parts = $rel.Split('/')
            if ($parts.Length -lt 2 -or -not $pkgFilter.ContainsKey($parts[1].ToLowerInvariant())) {
                continue
            }
        }
        $byRel[$rel] = $file.FullName
    }
    $relKeys = [string[]]@($byRel.Keys)
    if ($relKeys.Length -gt 1) {
        [Array]::Sort($relKeys, [StringComparer]::Ordinal)
    }

    $fixedTimestamp = [DateTimeOffset]::new(1980, 1, 1, 0, 0, 0, [TimeSpan]::Zero)
    $archive = [IO.Compression.ZipFile]::Open($ZipPath, [IO.Compression.ZipArchiveMode]::Create)
    try {
        foreach ($rel in $relKeys) {
            $entry = $archive.CreateEntry($rel, [IO.Compression.CompressionLevel]::Optimal)
            $entry.LastWriteTime = $fixedTimestamp
            $inStream = [IO.File]::OpenRead($byRel[$rel])
            try {
                $outStream = $entry.Open()
                try {
                    $inStream.CopyTo($outStream)
                }
                finally {
                    $outStream.Dispose()
                }
            }
            finally {
                $inStream.Dispose()
            }
        }
    }
    finally {
        $archive.Dispose()
    }
}

$allPkgNames = @($packages | ForEach-Object { [string]$_.name })
$createdZips = New-Object System.Collections.Generic.List[string]

$allZip = Join-Path $outRoot "agent-monkey-$version.zip"
Write-DeterministicZip -ZipPath $allZip -SourceRoot $stageRoot -IncludePackages $allPkgNames
$createdZips.Add($allZip)

if (-not $UnifiedOnly) {
    foreach ($pkgName in $allPkgNames) {
        $pkgZip = Join-Path $outRoot "agent-monkey-$version-$pkgName.zip"
        Write-DeterministicZip -ZipPath $pkgZip -SourceRoot $stageRoot -IncludePackages @($pkgName)
        $createdZips.Add($pkgZip)
    }
}

$sumLines = New-Object System.Collections.Generic.List[string]
foreach ($zip in ($createdZips | Sort-Object { Split-Path -Leaf $_ })) {
    $hash = (Get-FileHash -LiteralPath $zip -Algorithm SHA256).Hash.ToLowerInvariant()
    $leaf = Split-Path -Leaf $zip
    $sumLines.Add("$hash  $leaf")
    $mb = [math]::Round((Get-Item -LiteralPath $zip).Length / 1MB, 2)
    Write-Host "  $leaf ($mb MiB)  sha256=$hash"
}

$sumsPath = Join-Path $outRoot 'SHA256SUMS.txt'
[IO.File]::WriteAllText($sumsPath, ($sumLines -join "`n") + "`n", $utf8NoBom)
Write-Host "PASS: release bundles written to $outRoot (SHA256SUMS.txt updated)."
