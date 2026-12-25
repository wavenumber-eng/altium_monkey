# Agent Monkey's own steps in the shared build and install scripts.
#
# Every extension made from this template has this file with these six
# functions; the shared scripts dot-source it after importing
# AltiumExtension.psm1. Leave a body empty when the extension has nothing to do
# at that step. Each takes one context object; its fields are listed below.

function Invoke-BeforeExtensionBuild($Context) {
    # Before package.ps1 builds. Context: Host, Package, Dotnet, Configuration,
    # Commit (the source commit, or ''), BuildArguments (a list the hook may
    # add dotnet build arguments to). Agent Monkey's gates run in
    # scripts\build\check.ps1 instead.
}

function Edit-ExtensionPackage($Context) {
    # After the build output is copied into the package and before it is
    # hashed. Context: Output (the package folder), Build, Host, Package.
    $root = Get-ExtensionRoot
    $identity = Read-ExtensionIdentity
    foreach ($image in @('.SmallImage.png', '.LargeImage.png')) {
        Copy-Item -LiteralPath (Join-Path $root "assets\icons\$image") -Destination $Context.Output
    }

    # Build and package the local stdio -> HTTP MCP bridge.
    # Prefer standalone NativeAOT (zero .NET runtime prerequisite on clean end-user machines).
    # dist/ builds and AGENT_MONKEY_REQUIRE_NATIVE_AOT=1 fail fast if MSVC Build Tools are missing;
    # contributor -FromSource installs fall back to framework-dependent output with a warning.
    $bridgeProject = Join-Path $root 'src\agent-monkey-bridge\agent-monkey-bridge.csproj'
    if (Test-Path -LiteralPath $bridgeProject -PathType Leaf) {
        $dotnet = Resolve-ExtensionDotnet
        $bridgeBuild = Join-Path $Context.Build '_bridge'
        if (Test-Path -LiteralPath $bridgeBuild) { Remove-Item -LiteralPath $bridgeBuild -Recurse -Force }
        $version = [string]$identity.version
        $distDir = [IO.Path]::GetFullPath((Get-ExtensionDistDirectory)).TrimEnd('\') + '\'
        $outputFull = [IO.Path]::GetFullPath([string]$Context.Output).TrimEnd('\') + '\'
        $requireNativeAot = ($env:AGENT_MONKEY_REQUIRE_NATIVE_AOT -eq '1') -or
            $outputFull.StartsWith($distDir, [StringComparison]::OrdinalIgnoreCase)
        $hasMsvc = Test-AgentMonkeyMsvcNativeAot

        if ($hasMsvc) {
            & $dotnet publish $bridgeProject -c Release -f net10.0 -r win-x64 `
                -p:PublishAot=true `
                "-p:Version=$version" "-p:InformationalVersion=$version" `
                -nologo -v:minimal -o $bridgeBuild
            if ($LASTEXITCODE -ne 0) { throw 'Publishing NativeAOT agent-monkey-bridge (net10.0 win-x64) failed.' }
            $nativeExe = Join-Path $bridgeBuild 'agent-monkey-bridge.exe'
            if (-not (Test-Path -LiteralPath $nativeExe -PathType Leaf)) {
                throw "Expected NativeAOT bridge executable at $nativeExe."
            }
            Copy-Item -LiteralPath $nativeExe -Destination $Context.Output
        }
        elseif ($requireNativeAot) {
            throw 'NativeAOT packaging requires Visual Studio C++ Build Tools (Microsoft.VisualStudio.Component.VC.Tools.x86.x64) or $env:CppLinker.'
        }
        else {
            Write-Warning 'Visual Studio C++ Build Tools not detected; falling back to framework-dependent agent-monkey-bridge (requires .NET Desktop/Runtime on target machine).'
            & $dotnet build $bridgeProject -c Release -f $Context.Package.runtime -nologo -v:minimal -o $bridgeBuild `
                "-p:Version=$version" "-p:InformationalVersion=$version"
            if ($LASTEXITCODE -ne 0) { throw "Building agent-monkey-bridge ($($Context.Package.runtime)) failed." }
            foreach ($file in @('agent-monkey-bridge.exe', 'agent-monkey-bridge.dll', 'agent-monkey-bridge.runtimeconfig.json', 'agent-monkey-bridge.deps.json')) {
                $source = Join-Path $bridgeBuild $file
                if (Test-Path -LiteralPath $source -PathType Leaf) {
                    Copy-Item -LiteralPath $source -Destination $Context.Output
                }
            }
        }
    }

    # Ship setup-clients.ps1 inside each package so the in-Altium MCP Setup dialog works even without a source checkout.
    $setupScript = Join-Path $root 'scripts\install\setup-clients.ps1'
    if (Test-Path -LiteralPath $setupScript -PathType Leaf) {
        Copy-Item -LiteralPath $setupScript -Destination (Join-Path $Context.Output 'setup-clients.ps1')
    }

    $docsScript = Join-Path $root 'docs\scripts\build-docs.mjs'
    if (Test-Path -LiteralPath $docsScript -PathType Leaf) {
        $docsOut = Join-Path $Context.Output 'docs'
        & node $docsScript --out $docsOut
        if ($LASTEXITCODE -ne 0) { throw "Building packaged docs into $docsOut failed." }
    }
}

function Invoke-BeforeExtensionInstall($Context) {
    # Once, after every host passed its checks and before the first install.
    # Context: Hosts, Options (identity.json "install_options" by name).
    # Clients send a per-user token, created on first install and kept
    # afterwards so client setup survives reinstalls.
    $null = Initialize-AgentMonkeyToken
}

function Edit-ExtensionPayload($Context) {
    # Inside each host's install transaction, before anything live changes.
    # Context: Staged (the folder that becomes the installed extension),
    # Previous (the installed folder, or ''), Package, Manifest, Host, Options,
    # Registry (the title, short_description and long_description written to
    # the Altium extension registry, which the hook may change).
}

function Invoke-AfterExtensionInstall($Context) {
    # Once, after every host is installed. Context: Installed (Host,
    # Destination), Options. The extension is installed by now, so a failure
    # here warns and says how to fix it; it does not fail the install.
    $identity = Read-ExtensionIdentity
    $bridgeInstalled = ''
    try { $bridgeInstalled = Install-AgentMonkeyStableBridge $Context.Installed }
    catch { Write-Warning "Agent Monkey is installed, but the MCP bridge was not copied to $(Join-Path (Get-ExtensionDataDirectory) 'bin'): $($_.Exception.Message) Close the AI clients that use the bridge and run install.ps1 again." }
    $x3Installed = ''
    try { $x3Installed = Install-AgentMonkeyBundledX3 }
    catch { Write-Warning "Agent Monkey is installed, but the bundled x3 companion was not copied to $(Join-Path (Get-ExtensionDataDirectory) 'bin'): $($_.Exception.Message) Close any running x3/geometer processes and run install.ps1 again." }
    Write-Host "Start Altium; it serves http://127.0.0.1:$($identity.port)."
    if (-not [string]::IsNullOrWhiteSpace($bridgeInstalled)) {
        Write-Host "Bridge: $bridgeInstalled"
    }
    if (-not [string]::IsNullOrWhiteSpace($x3Installed)) {
        Write-Host "x3 CLI: $x3Installed"
    }
    Write-Host "Token: $(Join-Path (Get-ExtensionDataDirectory) 'token')"
    Write-Host 'Register MCP clients (Claude Code, Codex, Antigravity, Gemini CLI) with scripts\install\setup-clients.ps1.'
}

function Write-ExtensionStatus($Context) {
    # After status.ps1 lists the installations. Context: Hosts.
    $identity = Read-ExtensionIdentity
    $port = $identity.port
    $envPort = $env:AGENT_MONKEY_PORT
    if (-not [string]::IsNullOrWhiteSpace($envPort)) {
        $parsed = 0
        if ([int]::TryParse($envPort.Trim(), [ref]$parsed) -and $parsed -ge 1024 -and $parsed -le 65535) {
            $port = $parsed
        }
    }
    $url = "http://127.0.0.1:$port/health"
    try {
        $health = Invoke-RestMethod -Uri $url -TimeoutSec 3
        Write-Host "Server: answering at $url (Altium PID $($health.process_id), $($health.host_version), extension $($health.extension_version))"
    }
    catch {
        Write-Host "Server: not answering at $url"
    }

    $instancesDir = Join-Path (Get-ExtensionDataDirectory) 'instances'
    if (Test-Path -LiteralPath $instancesDir -PathType Container) {
        $activeInstances = New-Object System.Collections.Generic.List[object]
        foreach ($file in @(Get-ChildItem -LiteralPath $instancesDir -Filter '*.json' -File -ErrorAction SilentlyContinue)) {
            try {
                $entry = Get-Content -LiteralPath $file.FullName -Raw | ConvertFrom-Json
                $instPid = [int]$entry.pid
                $instPort = [int]$entry.port
                $proc = Get-Process -Id $instPid -ErrorAction SilentlyContinue
                if ($null -eq $proc) {
                    Remove-Item -LiteralPath $file.FullName -Force -ErrorAction SilentlyContinue
                    continue
                }
                $exited = $false
                try {
                    $exited = $proc.HasExited
                }
                catch {
                    $ex = $_.Exception
                    $inner = if ($null -ne $ex) { $ex.InnerException } else { $null }
                    if (($ex -is [System.ComponentModel.Win32Exception]) -or ($inner -is [System.ComponentModel.Win32Exception])) {
                        # Access denied querying an elevated Altium process means the PID is still alive.
                        $exited = $false
                    }
                    else {
                        $exited = $true
                    }
                }
                if ($exited) {
                    Remove-Item -LiteralPath $file.FullName -Force -ErrorAction SilentlyContinue
                    continue
                }
                if ($instPort -ge 1024 -and $instPort -le 65535) {
                    $activeInstances.Add($entry)
                }
            }
            catch {
                Remove-Item -LiteralPath $file.FullName -Force -ErrorAction SilentlyContinue
            }
        }

        $sortedInstances = @($activeInstances | Sort-Object @{ Expression = { [int]$_.port } }, @{ Expression = { [int]$_.pid } })
        $hasSecondary = ($sortedInstances.Count -gt 1) -or ($sortedInstances.Count -eq 1 -and [int]$sortedInstances[0].port -ne $port)
        if ($hasSecondary) {
            Write-Host "Active instances ($($sortedInstances.Count)):"
            foreach ($inst in $sortedInstances) {
                $instUrl = "http://127.0.0.1:$($inst.port)/health"
                $instState = 'not answering'
                try {
                    $instHealth = Invoke-RestMethod -Uri $instUrl -TimeoutSec 2
                    $instState = "answering (Altium PID $($instHealth.process_id), $($instHealth.host_version), extension $($instHealth.extension_version))"
                }
                catch {
                    $instState = "not answering (PID $($inst.pid))"
                }
                Write-Host "  - http://127.0.0.1:$($inst.port) - $instState"
            }
        }
    }
    $bridge = Join-Path (Join-Path (Get-ExtensionDataDirectory) 'bin') 'agent-monkey-bridge.exe'
    if (Test-Path -LiteralPath $bridge -PathType Leaf) {
        Write-Host "Bridge: $bridge"
    }
    $x3Exe = Join-Path (Join-Path (Get-ExtensionDataDirectory) 'bin') 'x3.exe'
    if (Test-Path -LiteralPath $x3Exe -PathType Leaf) {
        Write-Host "x3 CLI: $x3Exe"
        $geometerExe = Join-Path (Join-Path (Get-ExtensionDataDirectory) 'bin') 'geometer.exe'
        if (Test-Path -LiteralPath $geometerExe -PathType Leaf) {
            Write-Host "Geometer: $geometerExe"
        }
        else {
            Write-Host "Geometer: not found alongside x3.exe (3D STEP/GLB/HLR requires geometer.exe)"
        }
    }
    $log = Join-Path (Get-ExtensionDataDirectory) $identity.log_filename
    if (Test-Path -LiteralPath $log) {
        $problem = Get-Content -LiteralPath $log -Tail 200 | Where-Object { $_ -match 'NOT SERVING' } | Select-Object -Last 1
        if ($problem) { Write-Host "Last start problem: $problem" }
        Write-Host "Log: $log"
    }
}

function Copy-FileReplacingLocked([string]$Source, [string]$Destination) {
    $parent = Split-Path -Parent $Destination
    $leaf = Split-Path -Leaf $Destination
    if (-not [string]::IsNullOrWhiteSpace($parent) -and (Test-Path -LiteralPath $parent -PathType Container)) {
        Get-ChildItem -LiteralPath $parent -Filter "$leaf.old*" -File -ErrorAction SilentlyContinue | ForEach-Object {
            Remove-Item -LiteralPath $_.FullName -Force -ErrorAction SilentlyContinue
        }
    }
    if (Test-Path -LiteralPath $Destination -PathType Leaf) {
        try {
            $srcHash = (Get-FileHash -LiteralPath $Source -Algorithm SHA256).Hash
            $dstHash = (Get-FileHash -LiteralPath $Destination -Algorithm SHA256).Hash
            if ($srcHash -ceq $dstHash) { return }
        }
        catch {
            # If the destination is exclusively locked, fall through to rename-aside replacement.
        }
    }
    try {
        Copy-Item -LiteralPath $Source -Destination $Destination -Force
    }
    catch [IO.IOException], [UnauthorizedAccessException] {
        # If an AI client holds agent-monkey-bridge.exe open, rename the running image aside first.
        if (Test-Path -LiteralPath $Destination -PathType Leaf) {
            $backup = "$Destination.old"
            if (Test-Path -LiteralPath $backup) {
                $backup = "$Destination.old.$([guid]::NewGuid().ToString('N').Substring(0, 8))"
            }
            Move-Item -LiteralPath $Destination -Destination $backup -Force
            Copy-Item -LiteralPath $Source -Destination $Destination -Force
        }
        else {
            throw
        }
    }
}

function Test-AgentMonkeyMsvcNativeAot {
    # Probe MSVC via vswhere.exe (or explicit $env:CppLinker) rather than Get-Command link.exe,
    # which resolves to GNU coreutils link.exe on workstations with Git/MSYS tools on PATH.
    if (-not [string]::IsNullOrWhiteSpace($env:CppLinker) -and (Test-Path -LiteralPath $env:CppLinker -PathType Leaf)) {
        return $true
    }
    $pf86 = ${env:ProgramFiles(x86)}
    if ([string]::IsNullOrWhiteSpace($pf86)) { return $false }
    $vswhere = Join-Path $pf86 'Microsoft Visual Studio\Installer\vswhere.exe'
    if (-not (Test-Path -LiteralPath $vswhere -PathType Leaf)) { return $false }
    $previous = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        $installPath = @(& $vswhere -latest -prerelease -products * -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -property installationPath 2>$null)
        $code = $LASTEXITCODE
    }
    finally { $ErrorActionPreference = $previous }
    return ($code -eq 0 -and $installPath.Count -gt 0 -and -not [string]::IsNullOrWhiteSpace([string]$installPath[0]))
}

function Remove-FileToleratingLock([string]$Path) {
    $parent = Split-Path -Parent $Path
    $leaf = Split-Path -Leaf $Path
    if (-not [string]::IsNullOrWhiteSpace($parent) -and (Test-Path -LiteralPath $parent -PathType Container)) {
        Get-ChildItem -LiteralPath $parent -Filter "$leaf.old*" -File -ErrorAction SilentlyContinue | ForEach-Object {
            Remove-Item -LiteralPath $_.FullName -Force -ErrorAction SilentlyContinue
        }
    }
    if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) { return }
    try {
        Remove-Item -LiteralPath $Path -Force -ErrorAction Stop
    }
    catch [IO.IOException], [UnauthorizedAccessException] {
        $backup = "$Path.old"
        if (Test-Path -LiteralPath $backup) {
            $backup = "$Path.old.$([guid]::NewGuid().ToString('N').Substring(0, 8))"
        }
        try { Move-Item -LiteralPath $Path -Destination $backup -Force -ErrorAction Stop } catch { }
    }
}

function Install-AgentMonkeyStableBridge([object[]]$Installed) {
    # Copy the local stdio bridge into one stable user path (%LOCALAPPDATA%\AgentMonkey\bin\)
    # so AI client configs never break when Altium is upgraded or multiple versions are installed.
    $candidates = @($Installed | Where-Object {
        $null -ne $_ -and -not [string]::IsNullOrWhiteSpace([string]$_.Destination) -and
        (Test-Path -LiteralPath (Join-Path $_.Destination 'agent-monkey-bridge.exe') -PathType Leaf)
    })
    if ($candidates.Count -eq 0) { return '' }

    # Prefer standalone NativeAOT candidates (no sibling agent-monkey-bridge.dll) first,
    # then fall back to lowest major .NET runtime (net6.0 < net8.0 < net10.0) for RollForward=Major.
    $selected = $candidates | Sort-Object `
        @{ Expression = { if (Test-Path -LiteralPath (Join-Path $_.Destination 'agent-monkey-bridge.dll') -PathType Leaf) { 1 } else { 0 } } }, `
        @{ Expression = {
            $rt = [string]$_.Host.RuntimeTfm
            if ($rt -match '^net(\d+)\.(\d+)$') { ([int]$Matches[1] * 100) + [int]$Matches[2] } else { 9999 }
        } } | Select-Object -First 1

    $isNativeAot = -not (Test-Path -LiteralPath (Join-Path $selected.Destination 'agent-monkey-bridge.dll') -PathType Leaf)
    $binDir = Join-Path (Get-ExtensionDataDirectory) 'bin'
    New-Item -ItemType Directory -Path $binDir -Force | Out-Null

    if ($isNativeAot) {
        foreach ($file in @('agent-monkey-bridge.exe', 'setup-clients.ps1')) {
            $src = Join-Path $selected.Destination $file
            if (Test-Path -LiteralPath $src -PathType Leaf) {
                Copy-FileReplacingLocked $src (Join-Path $binDir $file)
            }
        }
        # Clean up stale framework-dependent sidecars from earlier installs.
        foreach ($stale in @('agent-monkey-bridge.dll', 'agent-monkey-bridge.runtimeconfig.json', 'agent-monkey-bridge.deps.json')) {
            Remove-FileToleratingLock (Join-Path $binDir $stale)
        }
    }
    else {
        foreach ($file in @('agent-monkey-bridge.exe', 'agent-monkey-bridge.dll', 'agent-monkey-bridge.runtimeconfig.json', 'agent-monkey-bridge.deps.json', 'setup-clients.ps1')) {
            $src = Join-Path $selected.Destination $file
            if (Test-Path -LiteralPath $src -PathType Leaf) {
                Copy-FileReplacingLocked $src (Join-Path $binDir $file)
            }
        }
    }
    return (Join-Path $binDir 'agent-monkey-bridge.exe')
}

function Install-AgentMonkeyBundledX3 {
    # When installing from a prebuilt release zip that includes tools\x3\, copy
    # x3.exe, sibling geometer.exe, build receipt, and third-party notices into
    # %LOCALAPPDATA%\AgentMonkey\bin\ so CompanionToolProbe discovers x3 on day 1
    # and standalone CLI users can invoke it directly from the same folder.
    $x3SourceDir = Join-Path (Get-ExtensionRoot) 'tools\x3'
    $x3SourceExe = Join-Path $x3SourceDir 'x3.exe'
    if (-not (Test-Path -LiteralPath $x3SourceExe -PathType Leaf)) { return '' }

    $binDir = Join-Path (Get-ExtensionDataDirectory) 'bin'
    New-Item -ItemType Directory -Path $binDir -Force | Out-Null

    foreach ($file in @('x3.exe', 'geometer.exe', 'native-build-receipt.json')) {
        $src = Join-Path $x3SourceDir $file
        if (Test-Path -LiteralPath $src -PathType Leaf) {
            Copy-FileReplacingLocked $src (Join-Path $binDir $file)
        }
    }
    if (-not (Test-Path -LiteralPath (Join-Path $x3SourceDir 'geometer.exe') -PathType Leaf)) {
        Remove-FileToleratingLock (Join-Path $binDir 'geometer.exe')
    }

    $srcLicenses = Join-Path $x3SourceDir 'licenses'
    if (Test-Path -LiteralPath $srcLicenses -PathType Container) {
        Assert-ExtensionPlainPath $srcLicenses -Tree
        $dstLicenses = Join-Path $binDir 'licenses'
        Get-ChildItem -LiteralPath $binDir -Filter 'licenses.old.*' -Directory -ErrorAction SilentlyContinue | ForEach-Object {
            try {
                Assert-ExtensionPlainPath $_.FullName -Tree
                Remove-Item -LiteralPath $_.FullName -Recurse -Force -ErrorAction Stop
            }
            catch { }
        }
        $guid = [guid]::NewGuid().ToString('N').Substring(0, 8)
        $stagingLicenses = Join-Path $binDir "licenses.staging.$guid"
        $backupLicenses = Join-Path $binDir "licenses.old.$guid"
        $movedExisting = $false
        try {
            Copy-Item -LiteralPath $srcLicenses -Destination $stagingLicenses -Recurse -Force
            if (Test-Path -LiteralPath $dstLicenses) {
                Assert-ExtensionPlainPath $dstLicenses -Tree
                Move-Item -LiteralPath $dstLicenses -Destination $backupLicenses -Force
                $movedExisting = $true
            }
            Move-Item -LiteralPath $stagingLicenses -Destination $dstLicenses -Force
        }
        catch {
            if ($movedExisting -and -not (Test-Path -LiteralPath $dstLicenses) -and (Test-Path -LiteralPath $backupLicenses)) {
                try { Move-Item -LiteralPath $backupLicenses -Destination $dstLicenses -Force } catch { }
            }
            if (Test-Path -LiteralPath $stagingLicenses) {
                Remove-Item -LiteralPath $stagingLicenses -Recurse -Force -ErrorAction SilentlyContinue
            }
            throw
        }
        if ($movedExisting -and (Test-Path -LiteralPath $backupLicenses)) {
            try { Remove-Item -LiteralPath $backupLicenses -Recurse -Force -ErrorAction Stop } catch { }
        }
    }

    return (Join-Path $binDir 'x3.exe')
}

function Initialize-AgentMonkeyToken {
    # One random token per user, readable only by that user's SID. An existing
    # token is kept so client setup survives reinstalls. The empty file is
    # ACL-locked BEFORE writing secret bytes (zero TOCTOU window).
    $directory = Get-ExtensionDataDirectory
    $path = Join-Path $directory 'token'
    if (Test-Path -LiteralPath $path -PathType Leaf) { return $path }
    New-Item -ItemType Directory -Path $directory -Force | Out-Null

    $bytes = New-Object byte[] 32
    $rng = [Security.Cryptography.RandomNumberGenerator]::Create()
    try { $rng.GetBytes($bytes) } finally { $rng.Dispose() }
    $token = -join ($bytes | ForEach-Object { $_.ToString('x2') })

    $sid = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value
    [IO.File]::WriteAllBytes($path, [byte[]]@())
    & icacls.exe $path /inheritance:r /grant:r "*${sid}:(M)" | Out-Null
    if ($LASTEXITCODE -ne 0) {
        Remove-Item -LiteralPath $path -Force -ErrorAction SilentlyContinue
        throw "Could not restrict access to $path."
    }
    [IO.File]::WriteAllText($path, $token, (New-Object Text.UTF8Encoding($false)))
    return $path
}
