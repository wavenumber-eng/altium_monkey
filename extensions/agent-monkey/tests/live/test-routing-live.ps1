<#
.SYNOPSIS
    Live Altium modal-safety smoke test for get_routing_context and route_assist.

.DESCRIPTION
    Copies a committed PCB fixture to %TEMP%, opens it in a running Altium Designer
    instance via Agent Monkey's loopback HTTP API, and exercises:
      1. get_routing_context (nets, diff_pairs, rules, optional connectivity_path)
      2. route_assist dry_run preview
      3. route_assist negative fast-fail on an unknown net (must return 404, never pop a modal)
      4. route_assist gloss, retrace, and unroute with a strict per-call timeout and modal check
      5. route_assist empty-tracks fast-fail on the freshly unrouted net (must return 400 no_routed_tracks)
      6. Optional Ctrl+Z undo verification when AGENT_MONKEY_HOST_TEST=1 is active in Altium

.PARAMETER FixtureDir
    Optional path to a folder containing a .PrjPcb and .PcbDoc. Defaults to
    tests/fixtures/m2_emmc relative to this script.

.PARAMETER Port
    Agent Monkey loopback port (default: AGENT_MONKEY_PORT env var or 8770).

.PARAMETER Token
    Optional bearer token; defaults to %LOCALAPPDATA%\AgentMonkey\token.

.PARAMETER TimeoutSec
    Per-call HTTP timeout in seconds (default: 15) to fail fast if any modal dialog blocks Altium.
#>
[CmdletBinding()]
param(
    [string]$FixtureDir = "",
    [int]$Port = 0,
    [string]$Token = "",
    [int]$TimeoutSec = 15
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

if ($Port -le 0) {
    if ($env:AGENT_MONKEY_PORT -match '^\d+$') {
        $Port = [int]$env:AGENT_MONKEY_PORT
    }
    else {
        $Port = 8770
    }
}

if ([string]::IsNullOrWhiteSpace($Token)) {
    $tokenPath = Join-Path $env:LOCALAPPDATA "AgentMonkey\token"
    if (-not (Test-Path $tokenPath)) {
        throw "Agent Monkey token file not found at $tokenPath. Run install.ps1 first or pass -Token."
    }
    $Token = (Get-Content -LiteralPath $tokenPath -Raw).Trim()
}

if ([string]::IsNullOrWhiteSpace($FixtureDir)) {
    $FixtureDir = Join-Path (Split-Path -Parent $PSScriptRoot) "fixtures\m2_emmc"
}
if (-not (Test-Path $FixtureDir)) {
    throw "Fixture directory not found: $FixtureDir"
}

$baseUrl = "http://127.0.0.1:$Port"
$headers = @{ Authorization = "Bearer $Token" }

function Test-OpError {
    param($Result)
    return ($null -ne $Result) -and ($null -ne $Result.PSObject.Properties['__error']) -and [bool]$Result.__error
}

function Invoke-Op {
    param(
        [Parameter(Mandatory = $true)][string]$Name,
        [Parameter(Mandatory = $true)][hashtable]$Body,
        [switch]$AllowError
    )

    $json = $Body | ConvertTo-Json -Depth 10 -Compress
    $bodyBytes = [System.Text.Encoding]::UTF8.GetBytes($json)
    $uri = "$baseUrl/api/v1/ops/$Name"
    try {
        return Invoke-RestMethod -Method Post -Uri $uri -Headers $headers -ContentType "application/json; charset=utf-8" -Body $bodyBytes -TimeoutSec $TimeoutSec
    }
    catch {
        if ($AllowError) {
            $statusCode = 0
            $errBody = ""
            if ($null -ne $_.Exception.PSObject.Properties['Response'] -and $null -ne $_.Exception.Response) {
                $resp = $_.Exception.Response
                $statusCode = [int]$resp.StatusCode
                $reader = New-Object System.IO.StreamReader($resp.GetResponseStream())
                $errBody = $reader.ReadToEnd()
                $reader.Close()
            }
            return [pscustomobject]@{
                __error = $true
                status  = $statusCode
                body    = $errBody
            }
        }
        throw "Operation '$Name' failed or timed out after ${TimeoutSec}s: $($_.Exception.Message)"
    }
}

function Assert-AltiumResponsive {
    param([string]$Stage)
    $session = Invoke-Op -Name "get_session" -Body @{}
    if ($session.type -ne "agent_monkey.session") {
        throw "Unexpected get_session payload after ${Stage}."
    }
}

# 1. Verify server health and session before touching any board.
$health = Invoke-RestMethod -Method Get -Uri "$baseUrl/health" -TimeoutSec $TimeoutSec
Write-Host "Connected to Agent Monkey $($health.extension_version) on Altium $($health.host_version) (PID $($health.process_id))."
Assert-AltiumResponsive -Stage "startup"

# 2. Copy fixture into an isolated temp folder so repository fixtures stay clean.
$workDir = Join-Path ([System.IO.Path]::GetTempPath()) ("agent-monkey-routing-live-" + [Guid]::NewGuid().ToString("N"))
New-Item -ItemType Directory -Path $workDir -Force | Out-Null
Copy-Item -Path (Join-Path $FixtureDir "*") -Destination $workDir -Recurse -Force

$prj = Get-ChildItem -Path $workDir -Filter "*.PrjPcb" -File | Select-Object -First 1
$pcb = Get-ChildItem -Path $workDir -Filter "*.PcbDoc" -File | Select-Object -First 1
if (-not $prj -or -not $pcb) {
    throw "Fixture directory $FixtureDir must contain a .PrjPcb and .PcbDoc."
}

Write-Host "Opening temp fixture project: $($prj.FullName)"
$null = Invoke-Op -Name "open_project" -Body @{ project_path = $prj.FullName }
Assert-AltiumResponsive -Stage "open_project"

# 3. Read live routing context.
$ctx = Invoke-Op -Name "get_routing_context" -Body @{
    document_path = $pcb.FullName
    units         = "mm"
    include_rules = $true
    refresh       = $true
}
Write-Host ("get_routing_context: total_nets={0}, diff_pairs={1}, unrouted={2}" -f $ctx.total_nets, $ctx.total_diff_pairs, $ctx.total_unrouted_connections)

$routedNet = $ctx.nets | Where-Object { $_.track_count -gt 0 } | Sort-Object -Property track_count | Select-Object -First 1
if (-not $routedNet) {
    throw "Fixture board has no routed nets with tracks to test route_assist."
}
$targetNetName = [string]$routedNet.name
Write-Host ("Selected test net: '{0}' (tracks={1}, vias={2}, routed_length={3} mm)" -f $targetNetName, $routedNet.track_count, $routedNet.via_count, $routedNet.routed_length)

# 4. Dry-run gloss preview (must not modify document).
$dryGloss = Invoke-Op -Name "route_assist" -Body @{
    document_path = $pcb.FullName
    action        = "gloss"
    units         = "mm"
    nets          = @($targetNetName)
    dry_run       = $true
}
if ($dryGloss.document_modified -ne $false -or $dryGloss.matched_primitive_count -le 0) {
    throw "Expected dry_run gloss to match > 0 primitives without modifying the document."
}
Write-Host ("dry_run gloss PASS: matched={0}, skipped_locked={1}" -f $dryGloss.matched_primitive_count, $dryGloss.skipped_locked_count)

# 5. Negative fast-fail check: bogus net must return 404 without hanging or popping modals.
$missingNet = Invoke-Op -Name "route_assist" -Body @{
    document_path = $pcb.FullName
    action        = "gloss"
    nets          = @("__NON_EXISTENT_TEST_NET__")
    dry_run       = $false
} -AllowError
if (-not (Test-OpError $missingNet) -or $missingNet.status -ne 404) {
    throw "Expected HTTP 404 for unknown net in route_assist; got unexpected response."
}
Assert-AltiumResponsive -Stage "negative unknown net"
Write-Host "Negative unknown-net fast-fail PASS (HTTP 404)."

# 6. Live gloss (non-modal, must finish within TimeoutSec and leave Altium responsive).
$gloss = Invoke-Op -Name "route_assist" -Body @{
    document_path = $pcb.FullName
    action        = "gloss"
    units         = "mm"
    nets          = @($targetNetName)
    dry_run       = $false
}
Assert-AltiumResponsive -Stage "route_assist gloss"
Write-Host ("gloss PASS: {0}" -f ($gloss.notes -join " "))

# 7. Live retrace (non-modal, must finish within TimeoutSec and leave Altium responsive).
$retrace = Invoke-Op -Name "route_assist" -Body @{
    document_path = $pcb.FullName
    action        = "retrace"
    units         = "mm"
    nets          = @($targetNetName)
    dry_run       = $false
}
Assert-AltiumResponsive -Stage "route_assist retrace"
Write-Host ("retrace PASS: {0}" -f ($retrace.notes -join " "))

# 8. Live unroute (pure SDK inside one Ctrl+Z Undo step).
$unroute = Invoke-Op -Name "route_assist" -Body @{
    document_path = $pcb.FullName
    action        = "unroute"
    units         = "mm"
    nets          = @($targetNetName)
    include_vias  = $true
    dry_run       = $false
}
Assert-AltiumResponsive -Stage "route_assist unroute"
if ($unroute.after.track_count -ge $unroute.before.track_count -and $unroute.before.track_count -gt 0) {
    throw "Expected unroute to reduce track_count on net '$targetNetName'."
}
Write-Host ("unroute PASS: {0}" -f ($unroute.notes -join " "))

# 9. Verify empty-tracks fast-fail on the freshly unrouted net (must return 400 no_routed_tracks, NEVER open interactive prompt).
$emptyGloss = Invoke-Op -Name "route_assist" -Body @{
    document_path = $pcb.FullName
    action        = "gloss"
    nets          = @($targetNetName)
    dry_run       = $false
} -AllowError
if (-not (Test-OpError $emptyGloss) -or $emptyGloss.status -ne 400 -or ($emptyGloss.body -notmatch "no_routed_tracks")) {
    throw "Expected HTTP 400 no_routed_tracks when glossing an unrouted net."
}
Assert-AltiumResponsive -Stage "empty net fast-fail"
Write-Host "Empty-net gloss fast-fail PASS (HTTP 400 no_routed_tracks)."

# 10. Optional Undo check when Altium was launched with AGENT_MONKEY_HOST_TEST=1.
$undoProbe = Invoke-Op -Name "host_test_pcb_probe" -Body @{
    document_path = $pcb.FullName
    action        = "undo"
} -AllowError
if (-not (Test-OpError $undoProbe)) {
    $ctxAfterUndo = Invoke-Op -Name "get_routing_context" -Body @{
        document_path = $pcb.FullName
        nets          = @($targetNetName)
        include_rules = $false
        refresh       = $true
    }
    $restoredNet = $ctxAfterUndo.nets | Select-Object -First 1
    $restoredTracks = [int]$restoredNet.track_count
    $expectedTracks = [int]$unroute.before.track_count + [int]$unroute.before.arc_count
    if ($restoredTracks -ne $expectedTracks) {
        throw "Expected Undo to restore $expectedTracks track(s)/arc(s) on net '$targetNetName', but found $restoredTracks."
    }
    Write-Host ("Host-test Undo probe PASS: net '{0}' tracks/arcs restored to {1}." -f $targetNetName, $restoredTracks)
}
else {
    Write-Host "Host-test Undo probe skipped (AGENT_MONKEY_HOST_TEST=1 not enabled in this Altium session)."
}

Write-Host ""
Write-Host "ALL LIVE ROUTING SMOKE CHECKS PASSED! Temp copy left at: $workDir"
