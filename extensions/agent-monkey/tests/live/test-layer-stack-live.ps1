<#
.SYNOPSIS
    Live Altium modal-safety & Simbeor smoke test for get_layer_stack,
    evaluate_impedance, and manage_layer_stack over HTTP and MCP.

.DESCRIPTION
    Copies a committed PCB fixture (default: tests/fixtures/rt_super_c1) to
    %TEMP%, opens it in a running Altium Designer session via Agent Monkey,
    and exercises:
      1. Enriched get_layer_stack (roughness, electrical_settings, substacks,
         solder mask Df, materials, templates)
      2. Read-only evaluate_impedance (forward, reverse_width, reverse_gap,
         solder mask sensitivity override, standalone custom_stackup,
         multi-layer batch_sweeps, .sls Simbeor export)
      3. manage_layer_stack dry_run, create_impedance_profile,
         update_trace_impedance, compute_impedance, update_stackup_settings,
         export_stackup (xml_ext/csv/simbeor), render_diagram (transmission_line
         and board_stackup via HTTP and MCP 2026-07-28 image content block),
         and delete_impedance_profile cleanup
      4. Negative fast-fail checks (missing file / binary OLE file) proving zero
         modal dialogs.

.PARAMETER FixtureDir
    Optional fixture directory containing a .PrjPcb and .PcbDoc. Defaults to
    tests/fixtures/rt_super_c1 relative to this script.

.PARAMETER Port
    Agent Monkey loopback port (default: AGENT_MONKEY_PORT env var or 8770).

.PARAMETER Token
    Optional bearer token; defaults to %LOCALAPPDATA%\AgentMonkey\token.

.PARAMETER TimeoutSec
    Per-call HTTP timeout in seconds (default: 45).

.PARAMETER KeepTemp
    When set, keeps the disposable %TEMP% fixture copy after completion.
#>
[CmdletBinding()]
param(
    [string]$FixtureDir = "",
    [int]$Port = 0,
    [string]$Token = "",
    [int]$TimeoutSec = 45,
    [switch]$KeepTemp
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

if ($Port -le 0) {
    if ($env:AGENT_MONKEY_PORT -match '^\d+$') { $Port = [int]$env:AGENT_MONKEY_PORT }
    else { $Port = 8770 }
}

if ([string]::IsNullOrWhiteSpace($Token)) {
    $tokenPath = Join-Path $env:LOCALAPPDATA "AgentMonkey\token"
    if (-not (Test-Path -LiteralPath $tokenPath)) {
        throw "Agent Monkey token file not found at $tokenPath."
    }
    $Token = (Get-Content -LiteralPath $tokenPath -Raw).Trim()
}

if ([string]::IsNullOrWhiteSpace($FixtureDir)) {
    $FixtureDir = Join-Path (Split-Path -Parent $PSScriptRoot) "fixtures\rt_super_c1"
}
if (-not (Test-Path -LiteralPath $FixtureDir)) {
    throw "Fixture directory not found: $FixtureDir"
}

$baseUrl = "http://127.0.0.1:$Port"
$headers = @{ Authorization = "Bearer $Token" }

function Get-OptionalProp {
    param($Obj, [string]$Name, $Default = $null)
    if ($null -eq $Obj) { return $Default }
    $prop = $Obj.PSObject.Properties[$Name]
    if ($null -eq $prop) { return $Default }
    return $prop.Value
}

function Invoke-Op {
    param(
        [Parameter(Mandatory = $true)][string]$Name,
        [Parameter(Mandatory = $true)][hashtable]$Body,
        [switch]$AllowError
    )
    $json = $Body | ConvertTo-Json -Depth 12 -Compress
    $bytes = [System.Text.Encoding]::UTF8.GetBytes($json)
    try {
        return Invoke-RestMethod -Method Post -Uri "$baseUrl/api/v1/ops/$Name" -Headers $headers -ContentType "application/json; charset=utf-8" -Body $bytes -TimeoutSec $TimeoutSec
    }
    catch {
        if ($AllowError) {
            $statusCode = 0
            $errBody = ""
            if ($null -ne $_.Exception.PSObject.Properties['Response'] -and $null -ne $_.Exception.Response) {
                $resp = $_.Exception.Response
                $statusCode = [int]$resp.StatusCode
                $stream = $resp.GetResponseStream()
                if ($null -ne $stream) {
                    $reader = New-Object System.IO.StreamReader($stream)
                    try {
                        $errBody = $reader.ReadToEnd()
                    }
                    finally {
                        $reader.Dispose()
                    }
                }
            }
            return [pscustomobject]@{ __error = $true; status = $statusCode; body = $errBody }
        }
        throw "Operation '$Name' failed: $($_.Exception.Message)"
    }
}

$health = Invoke-RestMethod -Method Get -Uri "$baseUrl/health" -TimeoutSec $TimeoutSec
Write-Host "Connected to Agent Monkey $($health.extension_version) on Altium $($health.host_version)."

$workDir = Join-Path ([System.IO.Path]::GetTempPath()) ("agent-monkey-lsm-live-" + [Guid]::NewGuid().ToString("N"))
New-Item -ItemType Directory -Path $workDir -Force | Out-Null

try {
    Copy-Item -Path (Join-Path $FixtureDir "*") -Destination $workDir -Recurse -Force

    $prj = Get-ChildItem -Path $workDir -Filter "*.PrjPcb" -File | Select-Object -First 1
    $pcb = Get-ChildItem -Path $workDir -Filter "*.PcbDoc" -File | Select-Object -First 1
    if (-not $prj -or -not $pcb) { throw "Fixture must contain a .PrjPcb and .PcbDoc." }

    $null = Invoke-Op -Name "open_project" -Body @{ project_path = $prj.FullName }

    # 1. Enriched get_layer_stack
    $ls = Invoke-Op -Name "get_layer_stack" -Body @{
        document_path       = $pcb.FullName
        units               = "mm"
        include_lsm_details = $true
        include_materials   = $true
        include_templates   = $true
    }
    $layers = @(Get-OptionalProp $ls "layers" @())
    $templates = @(Get-OptionalProp $ls "templates" @())
    $materials = @(Get-OptionalProp $ls "materials" @())
    Write-Host ("get_layer_stack PASS: copper={0}, layers={1}, templates={2}, materials={3}" -f $ls.copper_layer_count, $layers.Count, $templates.Count, $materials.Count)

    $copperLayers = @($layers | Where-Object { ($_.kind -eq "signal" -or $_.kind -eq "plane") -and -not [string]::IsNullOrWhiteSpace($_.name) })
    $altLayer = if ($copperLayers.Count -ge 2) { [string]$copperLayers[1].name } else { "BOTTOM" }

    # 2. evaluate_impedance (forward + multi-layer batch_sweeps + .sls + solder mask sensitivity + reverse_width + reverse_gap + custom_stackup)
    $slsEval = Join-Path $workDir "eval_diff90.sls"
    $evFwd = Invoke-Op -Name "evaluate_impedance" -Body @{
        mode                         = "forward"
        units                        = "mm"
        document_path                = $pcb.FullName
        layer                        = "TOP"
        is_diff_pair                 = $true
        trace_width                  = 0.15
        diff_pair_gap                = 0.127
        target_ohm                   = 90.0
        use_solder_mask              = $true
        export_simbeor_solution_path = $slsEval
        batch_sweeps                 = @(
            @{ label = "w012"; trace_width = 0.12 },
            @{ label = "w020"; trace_width = 0.20 },
            @{ label = "alt_layer"; layer = $altLayer; is_diff_pair = $false; trace_width = 0.15 }
        )
    }
    $sweeps = @(Get-OptionalProp $evFwd "sweep_results" @())
    if (-not $evFwd.supported -or $evFwd.solved.z_diff_ohm -le 0) { throw "evaluate_impedance forward failed." }
    if ($sweeps.Count -ne 3 -or -not $sweeps[0].supported -or -not $sweeps[1].supported -or -not $sweeps[2].supported) { throw "evaluate_impedance batch_sweeps failed." }
    if ($sweeps[0].solved.z_diff_ohm -le $sweeps[1].solved.z_diff_ohm) { throw "Expected narrower width to yield higher Zdiff." }
    if (-not (Test-Path -LiteralPath $slsEval)) { throw "evaluate_impedance did not create .sls file." }
    Write-Host ("evaluate_impedance forward + sweeps PASS: Zdiff={0} Ohm, Tp={1} ns/m, alt({2}) Z={3} Ohm" -f $evFwd.solved.z_diff_ohm, $evFwd.solved.propagation_delay_ns_per_m, $altLayer, $sweeps[2].solved.z_ohm)

    $evNoMask = Invoke-Op -Name "evaluate_impedance" -Body @{
        mode            = "forward"
        units           = "mm"
        document_path   = $pcb.FullName
        layer           = "TOP"
        is_diff_pair    = $true
        trace_width     = 0.15
        diff_pair_gap   = 0.127
        use_solder_mask = $false
    }
    if (-not $evNoMask.supported -or [Math]::Abs($evNoMask.solved.z_diff_ohm - $evFwd.solved.z_diff_ohm) -lt 0.25) {
        throw "Expected solder mask toggle to shift outer-layer Zdiff measurably."
    }
    Write-Host ("evaluate_impedance solder-mask sensitivity PASS: coated={0} Ohm vs uncoated={1} Ohm" -f $evFwd.solved.z_diff_ohm, $evNoMask.solved.z_diff_ohm)

    $evRevW = Invoke-Op -Name "evaluate_impedance" -Body @{
        mode          = "reverse_width"
        units         = "mm"
        document_path = $pcb.FullName
        layer         = "TOP"
        is_diff_pair  = $false
        target_ohm    = 50.0
    }
    if (-not $evRevW.supported) { throw "evaluate_impedance reverse_width failed." }
    Write-Host ("evaluate_impedance reverse_width PASS: width={0} mm for Z={1} Ohm" -f $evRevW.solved.trace_width, $evRevW.solved.z_ohm)

    $evRevG = Invoke-Op -Name "evaluate_impedance" -Body @{
        mode          = "reverse_gap"
        units         = "mm"
        document_path = $pcb.FullName
        layer         = "TOP"
        is_diff_pair  = $true
        trace_width   = 0.10
        target_ohm    = 90.0
    }
    if (-not $evRevG.supported -or $evRevG.solved.diff_pair_gap -le 0) { throw "evaluate_impedance reverse_gap failed." }
    Write-Host ("evaluate_impedance reverse_gap PASS: gap={0} mm for Zdiff={1} Ohm" -f $evRevG.solved.diff_pair_gap, $evRevG.solved.z_diff_ohm)

    $evCustom = Invoke-Op -Name "evaluate_impedance" -Body @{
        mode                                  = "forward"
        units                                 = "mm"
        layer                                 = "TOP"
        ref_bottom_layer                      = "GND"
        is_diff_pair                          = $true
        trace_width                           = 0.15
        diff_pair_gap                         = 0.15
        use_solder_mask                       = $true
        solder_mask_thickness_between_traces  = 0.025
        solder_mask_thickness_on_top_of_traces = 0.015
        custom_stackup                        = @(
            @{ kind = "solder_mask"; name = "TopMask"; thickness = 0.025; dielectric_constant = 3.8; loss_tangent = 0.02 },
            @{ kind = "signal"; name = "TOP"; thickness = 0.035 },
            @{ kind = "dielectric"; name = "Prepreg"; thickness = 0.10; dielectric_constant = 4.05; loss_tangent = 0.015 },
            @{ kind = "plane"; name = "GND"; thickness = 0.035 }
        )
    }
    if (-not $evCustom.supported -or $evCustom.solved.z_diff_ohm -le 40.0) { throw "evaluate_impedance custom_stackup failed." }
    Write-Host ("evaluate_impedance custom_stackup PASS: Zdiff={0} Ohm" -f $evCustom.solved.z_diff_ohm)

    # 3. manage_layer_stack lifecycle (dry_run, create, update_trace, compute, settings, exports, render HTTP + MCP, delete)
    $dry = Invoke-Op -Name "manage_layer_stack" -Body @{
        document_path     = $pcb.FullName
        action            = "create_impedance_profile"
        units             = "mm"
        dry_run           = $true
        name              = "LiveTest_90"
        profile_type      = "DIFFERENTIAL"
        target_ohm        = 90.0
        tolerance_percent = 10.0
    }
    if (-not $dry.dry_run -or $dry.applied) { throw "create_impedance_profile dry_run failed." }
    Write-Host "manage_layer_stack dry_run PASS"

    $cr = Invoke-Op -Name "manage_layer_stack" -Body @{
        document_path     = $pcb.FullName
        action            = "create_impedance_profile"
        units             = "mm"
        name              = "LiveTest_90"
        profile_type      = "DIFFERENTIAL"
        target_ohm        = 90.0
        tolerance_percent = 10.0
    }
    $profId = [string]$cr.profile.id
    Write-Host ("create_impedance_profile PASS: id={0}" -f $profId)

    $null = Invoke-Op -Name "manage_layer_stack" -Body @{
        document_path = $pcb.FullName
        action        = "update_trace_impedance"
        units         = "mm"
        profile       = $profId
        layer         = "TOP"
        enabled       = $true
        calc_mode     = "TRACE_WIDTH"
        diff_pair_gap = 0.127
    }
    Write-Host "update_trace_impedance PASS"

    $comp = Invoke-Op -Name "manage_layer_stack" -Body @{
        document_path = $pcb.FullName
        action        = "compute_impedance"
        units         = "mm"
    }
    if (-not $comp.applied) { throw "compute_impedance failed." }
    Write-Host "compute_impedance PASS"

    $updSet = Invoke-Op -Name "manage_layer_stack" -Body @{
        document_path = $pcb.FullName
        action        = "update_stackup_settings"
        units         = "mm"
        roughness     = @{
            model                    = "MODIFIED_HAMMERSTAD"
            surface_roughness_mm     = 0.001
            roughness_factor_percent = 2.0
        }
    }
    if ($updSet.roughness.model -ne "MODIFIED_HAMMERSTAD") { throw "update_stackup_settings roughness readback mismatch." }
    Write-Host "update_stackup_settings (roughness) PASS"

    $xmlPath = Join-Path $workDir "stackup.xml"
    $csvPath = Join-Path $workDir "stackup.csv"
    $slsProf = Join-Path $workDir "profile.sls"
    $null = Invoke-Op -Name "manage_layer_stack" -Body @{ document_path = $pcb.FullName; action = "export_stackup"; export_format = "xml_ext"; output_path = $xmlPath }
    $null = Invoke-Op -Name "manage_layer_stack" -Body @{ document_path = $pcb.FullName; action = "export_stackup"; export_format = "csv"; output_path = $csvPath }
    $null = Invoke-Op -Name "manage_layer_stack" -Body @{ document_path = $pcb.FullName; action = "export_stackup"; export_format = "simbeor"; profile = $profId; output_path = $slsProf }
    if (-not (Test-Path -LiteralPath $xmlPath) -or -not (Test-Path -LiteralPath $csvPath) -or -not (Test-Path -LiteralPath $slsProf)) {
        throw "export_stackup missing one or more expected files."
    }
    Write-Host "export_stackup (xml_ext/csv/simbeor) PASS"

    $tlPng = Join-Path $workDir "tl_diagram.png"
    $diag = Invoke-Op -Name "manage_layer_stack" -Body @{
        document_path = $pcb.FullName
        action        = "render_diagram"
        diagram_kind  = "transmission_line"
        profile       = $profId
        layer         = "TOP"
        output_path   = $tlPng
    }
    if (-not (Test-Path -LiteralPath $tlPng)) { throw "render_diagram did not create PNG." }
    Write-Host ("render_diagram (transmission_line) PASS: {0}x{1} ({2} bytes)" -f $diag.image_width, $diag.image_height, $diag.image_bytes)

    # Verify native MCP 2026-07-28 image content block over /mcp
    $mcpHeaders = @{
        Authorization          = "Bearer $Token"
        "MCP-Protocol-Version" = "2026-07-28"
        "Mcp-Method"           = "tools/call"
        "Mcp-Name"             = "manage_layer_stack"
    }
    $mcpBody = @{
        jsonrpc = "2.0"
        id      = 1
        method  = "tools/call"
        params  = @{
            name      = "manage_layer_stack"
            arguments = @{
                document_path = $pcb.FullName
                action        = "render_diagram"
                diagram_kind  = "board_stackup"
                height        = 480
            }
            _meta     = @{
                "io.modelcontextprotocol/protocolVersion"    = "2026-07-28"
                "io.modelcontextprotocol/clientInfo"         = @{ name = "test-layer-stack-live"; version = "1.0" }
                "io.modelcontextprotocol/clientCapabilities" = @{}
            }
        }
    } | ConvertTo-Json -Depth 10 -Compress
    $mcpResp = Invoke-RestMethod -Method Post -Uri "$baseUrl/mcp" -Headers $mcpHeaders -ContentType "application/json; charset=utf-8" -Body ([System.Text.Encoding]::UTF8.GetBytes($mcpBody)) -TimeoutSec $TimeoutSec
    if ($mcpResp.result.isError) { throw "MCP render_diagram returned isError=true." }
    $firstBlock = $mcpResp.result.content[0]
    if ($firstBlock.type -ne "image" -or $firstBlock.mimeType -ne "image/png" -or [string]::IsNullOrEmpty($firstBlock.data)) {
        throw "MCP render_diagram did not return a valid image/png content block."
    }
    $structContent = Get-OptionalProp $mcpResp.result "structuredContent" $null
    if ($null -ne (Get-OptionalProp $structContent "image_base64" $null)) {
        throw "MCP structuredContent must omit image_base64 when returned as an image content block."
    }
    Write-Host "MCP 2026-07-28 render_diagram (board_stackup) image block PASS"

    # Cleanup profile
    $null = Invoke-Op -Name "manage_layer_stack" -Body @{
        document_path = $pcb.FullName
        action        = "delete_impedance_profile"
        profile       = $profId
    }
    Write-Host "delete_impedance_profile PASS"

    # 4. Negative fast-fail checks (missing file -> 404, corrupt OLE file -> 400)
    $neg = Invoke-Op -Name "manage_layer_stack" -Body @{
        document_path = $pcb.FullName
        action        = "load_stackup"
        file_path     = (Join-Path $workDir "nonexistent.stackup")
    } -AllowError
    if ($neg.status -ne 404) { throw "Expected HTTP 404 for missing stackup file; got $($neg.status)." }
    Write-Host "Negative missing-file fast-fail PASS (HTTP 404)"

    $olePath = Join-Path $workDir "corrupt.stackup"
    [System.IO.File]::WriteAllBytes($olePath, [byte[]](0xD0, 0xCF, 0x11, 0xE0, 0xA1, 0xB1, 0x1A, 0xE1))
    $negOle = Invoke-Op -Name "manage_layer_stack" -Body @{
        document_path = $pcb.FullName
        action        = "load_stackup"
        file_path     = $olePath
    } -AllowError
    if ($negOle.status -ne 400) { throw "Expected HTTP 400 for binary OLE stackup file; got $($negOle.status)." }
    Write-Host "Negative binary-OLE fast-fail PASS (HTTP 400)"

    Write-Host ""
    Write-Host "ALL LIVE LAYER STACK & SIMBEOR SMOKE CHECKS PASSED! Temp copy: $workDir"
}
finally {
    if (-not $KeepTemp -and (Test-Path -LiteralPath $workDir)) {
        try { Remove-Item -LiteralPath $workDir -Recurse -Force -ErrorAction SilentlyContinue } catch {}
    }
}
