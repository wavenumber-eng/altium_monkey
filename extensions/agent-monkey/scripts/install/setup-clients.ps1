<#
.SYNOPSIS
Registers Agent Monkey's MCP endpoint with Claude Code, Codex, Google
Antigravity and Gemini CLI for this user.

.DESCRIPTION
By default (-Mode stdio), every installed client is registered to launch the
local stdio -> HTTP bridge at %LOCALAPPDATA%\AgentMonkey\bin\agent-monkey-bridge.exe.
The bridge reads %LOCALAPPDATA%\AgentMonkey\token directly, so:
- ZERO plaintext tokens are written to ~/.claude.json or ~/.gemini/config/mcp_config.json.
- ZERO AGENT_MONKEY_TOKEN user environment variable is required (any legacy one is removed).
- Rotating the token (-RotateToken) takes effect immediately without restarting clients.

Pass -Mode http to register direct Streamable HTTP URLs (http://127.0.0.1:<port>/mcp)
instead of the stdio bridge, -RotateToken to atomically generate a new 256-bit token
with strict user-SID-only ACLs, or -Remove to unregister every installed client.

.EXAMPLE
.\scripts\install\setup-clients.ps1
.\scripts\install\setup-clients.ps1 -RotateToken
.\scripts\install\setup-clients.ps1 -Mode http
.\scripts\install\setup-clients.ps1 -Remove
#>
param(
    [ValidateSet('stdio', 'http')]
    [string]$Mode = 'stdio',
    [switch]$RotateToken,
    [switch]$Remove,
    [string]$BridgePath = ''
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

# Support running both from the repository (scripts/install/setup-clients.ps1)
# and standalone from %LOCALAPPDATA%\AgentMonkey\bin\setup-clients.ps1.
$modulePath = Join-Path (Split-Path -Parent $PSScriptRoot) 'AltiumExtension.psm1'
$identityPath = Join-Path (Split-Path -Parent (Split-Path -Parent $PSScriptRoot)) 'identity.json'
if ((Test-Path -LiteralPath $modulePath -PathType Leaf) -and (Test-Path -LiteralPath $identityPath -PathType Leaf)) {
    Import-Module $modulePath -Force
    $identity = Read-ExtensionIdentity
    $port = [int]$identity.port
    $dataDirectory = Get-ExtensionDataDirectory
}
else {
    $port = 8770
    $dataDirectory = Join-Path ([Environment]::GetFolderPath('LocalApplicationData')) 'AgentMonkey'
}

$envPort = $env:AGENT_MONKEY_PORT
if (-not [string]::IsNullOrWhiteSpace($envPort)) {
    $parsedPort = 0
    if ([int]::TryParse($envPort.Trim(), [ref]$parsedPort) -and $parsedPort -ge 1024 -and $parsedPort -le 65535) {
        $port = $parsedPort
    }
}

$name = 'agent-monkey'
$url = "http://127.0.0.1:$port/mcp"
$tokenVariable = 'AGENT_MONKEY_TOKEN'
$tokenPath = Join-Path $dataDirectory 'token'

function New-AgentMonkeyTokenFile([string]$Path) {
    $directory = Split-Path -Parent $Path
    New-Item -ItemType Directory -Path $directory -Force | Out-Null

    $bytes = New-Object byte[] 32
    $rng = [Security.Cryptography.RandomNumberGenerator]::Create()
    try { $rng.GetBytes($bytes) } finally { $rng.Dispose() }
    $newToken = -join ($bytes | ForEach-Object { $_.ToString('x2') })

    $sid = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value
    $tempPath = Join-Path $directory ("token." + [guid]::NewGuid().ToString('N') + '.tmp')
    try {
        # Create empty file -> lock ACL to user SID -> write bytes -> atomically replace.
        [IO.File]::WriteAllBytes($tempPath, [byte[]]@())
        & icacls.exe $tempPath /inheritance:r /grant:r "*${sid}:(M)" | Out-Null
        if ($LASTEXITCODE -ne 0) {
            throw "Could not restrict access to $tempPath."
        }
        [IO.File]::WriteAllText($tempPath, $newToken, (New-Object Text.UTF8Encoding($false)))
        if (Test-Path -LiteralPath $Path -PathType Leaf) {
            [IO.File]::Replace($tempPath, $Path, $null)
        }
        else {
            [IO.File]::Move($tempPath, $Path)
        }
        return $newToken
    }
    catch {
        if (Test-Path -LiteralPath $tempPath -PathType Leaf) {
            Remove-Item -LiteralPath $tempPath -Force -ErrorAction SilentlyContinue
        }
        throw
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

function Copy-BridgeBundleToStableBin([string]$SourceDir, [string]$StableBin) {
    New-Item -ItemType Directory -Path $StableBin -Force | Out-Null
    $isNativeAot = -not (Test-Path -LiteralPath (Join-Path $SourceDir 'agent-monkey-bridge.dll') -PathType Leaf)
    if ($isNativeAot) {
        foreach ($file in @('agent-monkey-bridge.exe', 'setup-clients.ps1')) {
            $src = Join-Path $SourceDir $file
            if (Test-Path -LiteralPath $src -PathType Leaf) {
                Copy-FileReplacingLocked $src (Join-Path $StableBin $file)
            }
        }
        foreach ($stale in @('agent-monkey-bridge.dll', 'agent-monkey-bridge.runtimeconfig.json', 'agent-monkey-bridge.deps.json')) {
            Remove-FileToleratingLock (Join-Path $StableBin $stale)
        }
    }
    else {
        foreach ($file in @('agent-monkey-bridge.exe', 'agent-monkey-bridge.dll', 'agent-monkey-bridge.runtimeconfig.json', 'agent-monkey-bridge.deps.json', 'setup-clients.ps1')) {
            $src = Join-Path $SourceDir $file
            if (Test-Path -LiteralPath $src -PathType Leaf) {
                Copy-FileReplacingLocked $src (Join-Path $StableBin $file)
            }
        }
    }
}

function Resolve-BridgeExecutable([string]$ExplicitPath) {
    if (-not [string]::IsNullOrWhiteSpace($ExplicitPath)) {
        if (-not (Test-Path -LiteralPath $ExplicitPath -PathType Leaf)) {
            throw "Bridge executable not found at $ExplicitPath."
        }
        return [IO.Path]::GetFullPath($ExplicitPath)
    }

    $stableBin = Join-Path $dataDirectory 'bin'
    $stableExe = Join-Path $stableBin 'agent-monkey-bridge.exe'
    if (Test-Path -LiteralPath $stableExe -PathType Leaf) {
        return $stableExe
    }

    # Fallback: check next to this script (when running from an installed package folder).
    $alongsideExe = Join-Path $PSScriptRoot 'agent-monkey-bridge.exe'
    if (Test-Path -LiteralPath $alongsideExe -PathType Leaf) {
        Copy-BridgeBundleToStableBin $PSScriptRoot $stableBin
        return $stableExe
    }

    # Fallback: check installed Altium extension folders under %ProgramData%\Altium.
    $altiumRoot = Join-Path ([Environment]::GetFolderPath('CommonApplicationData')) 'Altium'
    if (Test-Path -LiteralPath $altiumRoot -PathType Container) {
        $candidates = @(Get-ChildItem -LiteralPath $altiumRoot -Filter 'agent-monkey-bridge.exe' -Recurse -ErrorAction SilentlyContinue)
        $found = $candidates | Sort-Object `
            @{ Expression = { if (Test-Path -LiteralPath (Join-Path (Split-Path -Parent $_.FullName) 'agent-monkey-bridge.dll') -PathType Leaf) { 1 } else { 0 } } }, `
            @{ Expression = { $_.LastWriteTimeUtc }; Descending = $true } | Select-Object -First 1
        if ($null -ne $found) {
            Copy-BridgeBundleToStableBin (Split-Path -Parent $found.FullName) $stableBin
            return $stableExe
        }
    }

    throw "agent-monkey-bridge.exe was not found at $stableExe. Run install.ps1 first (or pass -Mode http)."
}

function Resolve-ClientCommand([string]$CommandName, [string[]]$FallbackPaths) {
    $cmd = Get-Command $CommandName -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($null -ne $cmd -and -not [string]::IsNullOrWhiteSpace($cmd.Source)) {
        return $cmd.Source
    }
    foreach ($candidate in $FallbackPaths) {
        if (-not [string]::IsNullOrWhiteSpace($candidate) -and (Test-Path -LiteralPath $candidate -PathType Leaf)) {
            return $candidate
        }
    }
    return $null
}

function Invoke-Client([string]$Command, [string[]]$Arguments, [switch]$MayFail) {
    # Removing a registration that does not exist writes to stderr and exits
    # non-zero; Windows PowerShell would otherwise turn that into an error.
    $previous = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        $output = @(& $Command @Arguments 2>&1 | ForEach-Object { "$_" })
        $code = $LASTEXITCODE
    }
    finally { $ErrorActionPreference = $previous }
    if ($code -ne 0 -and -not $MayFail) {
        throw "$Command $($Arguments[0..1] -join ' ') failed ($code): $($output -join ' ')"
    }
}

$token = $null
if ($RotateToken) {
    if ($Remove) { throw 'Cannot combine -RotateToken with -Remove.' }
    $token = New-AgentMonkeyTokenFile $tokenPath
    Write-Host "Rotated Agent Monkey token at $tokenPath (strict user-only ACL)."
    if ($Mode -eq 'stdio') {
        Write-Host 'Note: local stdio bridge clients reload the rotated token automatically without re-registration.'
    }
}

if (-not $Remove) {
    if ($null -eq $token -and (Test-Path -LiteralPath $tokenPath -PathType Leaf)) {
        $rawToken = Get-Content -LiteralPath $tokenPath -Raw
        $token = if ($null -ne $rawToken) { $rawToken.Trim() } else { '' }
    }
    if ([string]::IsNullOrEmpty($token) -or $token.Length -lt 32) {
        $token = New-AgentMonkeyTokenFile $tokenPath
        Write-Host "Created Agent Monkey token at $tokenPath (strict user-only ACL)."
    }
}

$resolvedBridge = $null
if (-not $Remove -and $Mode -eq 'stdio') {
    $resolvedBridge = Resolve-BridgeExecutable $BridgePath
}

$localAppData = [Environment]::GetFolderPath('LocalApplicationData')
$userProfile = [Environment]::GetFolderPath('UserProfile')
$roamingAppData = [Environment]::GetFolderPath('ApplicationData')

$claude = Resolve-ClientCommand 'claude' @(
    (Join-Path $userProfile '.local\bin\claude.exe'),
    (Join-Path $localAppData 'Programs\claude-code\claude.exe'),
    (Join-Path $roamingAppData 'npm\claude.cmd')
)
if ($null -eq $claude) {
    Write-Host 'Claude Code: not installed; skipped.'
}
else {
    Invoke-Client $claude @('mcp', 'remove', $name, '--scope', 'user') -MayFail
    if ($Remove) {
        Write-Host "Claude Code: removed $name."
    }
    elseif ($Mode -eq 'stdio') {
        Invoke-Client $claude @('mcp', 'add', '--transport', 'stdio', '--scope', 'user', $name, '--', $resolvedBridge)
        Write-Host "Claude Code: $name -> stdio ($resolvedBridge, user scope)."
    }
    else {
        Invoke-Client $claude @('mcp', 'add', '--transport', 'http', '--scope', 'user', $name, $url, '--header', "Authorization: Bearer $token")
        Write-Host "Claude Code: $name -> $url (user scope, direct HTTP)."
    }
}

$codex = Resolve-ClientCommand 'codex' @(
    (Join-Path $localAppData 'Programs\OpenAI\Codex\bin\codex.exe'),
    (Join-Path $userProfile '.local\bin\codex.exe'),
    (Join-Path $roamingAppData 'npm\codex.cmd')
)
if ($null -eq $codex) {
    Write-Host 'Codex: not installed; skipped.'
}
else {
    Invoke-Client $codex @('mcp', 'remove', $name) -MayFail
    if ($Remove) {
        Write-Host "Codex: removed $name."
    }
    elseif ($Mode -eq 'stdio') {
        Invoke-Client $codex @('mcp', 'add', $name, '--', $resolvedBridge)
        Write-Host "Codex: $name -> stdio ($resolvedBridge)."
    }
    else {
        Invoke-Client $codex @('mcp', 'add', $name, '--url', $url, '--bearer-token-env-var', $tokenVariable)
        Write-Host "Codex: $name -> $url (direct HTTP, token from `$env:$tokenVariable)."
    }
}

$agy = Resolve-ClientCommand 'agy' @(
    (Join-Path $localAppData 'agy\bin\agy.exe'),
    (Join-Path $userProfile '.local\bin\agy.exe')
)
if ($null -eq $agy) {
    Write-Host 'Google Antigravity (agy): not installed; skipped.'
}
else {
    Invoke-Client $agy @('mcp', 'remove', $name) -MayFail
    if ($Remove) {
        Write-Host "Google Antigravity (agy): removed $name."
    }
    elseif ($Mode -eq 'stdio') {
        Invoke-Client $agy @('mcp', 'add', '--type', 'stdio', $name, $resolvedBridge)
        Write-Host "Google Antigravity (agy): $name -> stdio ($resolvedBridge)."
    }
    else {
        Invoke-Client $agy @('mcp', 'add', '--header', "Authorization: Bearer $token", $name, $url)
        Write-Host "Google Antigravity (agy): $name -> $url (direct HTTP)."
    }
}

$gemini = Resolve-ClientCommand 'gemini' @(
    (Join-Path $userProfile '.local\bin\gemini.exe'),
    (Join-Path $roamingAppData 'npm\gemini.cmd')
)
if ($null -eq $gemini) {
    Write-Host 'Gemini CLI (gemini): not installed; skipped.'
}
else {
    Invoke-Client $gemini @('mcp', 'remove', $name) -MayFail
    if ($Remove) {
        Write-Host "Gemini CLI (gemini): removed $name."
    }
    elseif ($Mode -eq 'stdio') {
        Invoke-Client $gemini @('mcp', 'add', '--transport', 'stdio', $name, $resolvedBridge)
        Write-Host "Gemini CLI (gemini): $name -> stdio ($resolvedBridge)."
    }
    else {
        Invoke-Client $gemini @('mcp', 'add', '--transport', 'http', '--header', "Authorization: Bearer $token", $name, $url)
        Write-Host "Gemini CLI (gemini): $name -> $url (direct HTTP)."
    }
}

if ($Remove -or $Mode -eq 'stdio') {
    $existingVar = [Environment]::GetEnvironmentVariable($tokenVariable, 'User')
    if ($null -ne $existingVar) {
        [Environment]::SetEnvironmentVariable($tokenVariable, $null, 'User')
        Remove-Item -LiteralPath "Env:$tokenVariable" -ErrorAction SilentlyContinue
        if ($Mode -eq 'stdio' -and -not $Remove) {
            Write-Host "Removed legacy $tokenVariable user environment variable (not needed in stdio mode)."
        }
    }
}
elseif ($null -ne $codex) {
    [Environment]::SetEnvironmentVariable($tokenVariable, $token, 'User')
    Set-Item -LiteralPath "Env:$tokenVariable" -Value $token
    Write-Host "Set the $tokenVariable user environment variable. Restart Codex and its terminal to pick it up."
}
