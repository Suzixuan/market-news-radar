[CmdletBinding()]
param(
    [ValidateRange(0, 10000)]
    [int]$MaxRounds = 960,
    [ValidateRange(1, 300)]
    [int]$PollSeconds = 15,
    [ValidateRange(0, 604800)]
    [int]$MaxRuntimeSeconds = 0,
    [string]$RunRoot = "",
    [string]$StatePath = "",
    [switch]$KeepAwake
)

$ErrorActionPreference = "Stop"
$projectRoot = Split-Path -Parent $PSScriptRoot
if (-not $RunRoot) { $RunRoot = Join-Path $projectRoot ".run\telegram-incremental-shadow" }
if (-not $StatePath) { $StatePath = Join-Path $projectRoot ".run\telegram-incremental-shadow\state.sqlite" }
$stamp = Get-Date -Format "yyyyMMdd-HHmmss"
$evidencePath = Join-Path $runRoot ("shadow-" + $stamp + ".jsonl")
$lifecyclePath = Join-Path $runRoot ("launcher-" + $stamp + ".json")
New-Item -ItemType Directory -Force -Path $runRoot | Out-Null
$lifecycle = [ordered]@{
    launcher_pid = $PID
    started_at_utc = [DateTimeOffset]::UtcNow.ToString("o")
    status = "starting"
    mode = "shadow"
    telegram_send_enabled = $false
    ai_enabled = $false
    consume_existing_db = $true
    state_database = $StatePath
    shadow_evidence = $evidencePath
    keep_awake_requested = [bool]$KeepAwake
    keep_awake_active = $false
    ac_sleep_changed_for_task = $false
}
$awake = $false
$previous = @{}
foreach ($key in @(
    "MNR_ALERT_MODE",
    "MNR_ALERT_STATE_PATH",
    "MNR_ALERT_SCAN_INTERVAL_SECONDS",
    "MNR_TELEGRAM_SEND_ENABLED",
    "MNR_AI_EVALUATION_ENABLED",
    "MNR_AI_ENABLED"
)) {
    $previous[$key] = [Environment]::GetEnvironmentVariable($key, "Process")
}

try {
    if ($KeepAwake) {
        Add-Type -TypeDefinition 'using System; using System.Runtime.InteropServices; public static class MnrAwake { [DllImport("kernel32.dll")] public static extern uint SetThreadExecutionState(uint flags); }'
        $awake = [MnrAwake]::SetThreadExecutionState([uint32]2147483649) -ne 0
        if (-not $awake) { throw "Cannot establish temporary system-awake request" }
        $lifecycle.keep_awake_active = $true
    }
    $lifecycle.status = "running"
    $lifecycle | ConvertTo-Json | Set-Content -LiteralPath $lifecyclePath -Encoding UTF8
    $env:MNR_ALERT_MODE = "shadow"
    $env:MNR_ALERT_STATE_PATH = $statePath
    $env:MNR_ALERT_SCAN_INTERVAL_SECONDS = [string]$PollSeconds
    $env:MNR_TELEGRAM_SEND_ENABLED = "false"
    $env:MNR_AI_EVALUATION_ENABLED = "false"
    $env:MNR_AI_ENABLED = "false"
    & (Join-Path $PSScriptRoot "run-alerts.ps1") `
        -Mode shadow `
        -ConsumeExistingDb `
        -MaxRounds $MaxRounds `
        -MaxRuntimeSeconds $MaxRuntimeSeconds | Tee-Object -FilePath $evidencePath
    $lifecycle.exit_code = $LASTEXITCODE
    if ($LASTEXITCODE -ne 0) {
        $lifecycle.status = "failed"
        throw "Alert worker exited with code $LASTEXITCODE"
    }
    $lifecycle.status = "completed"
}
catch {
    $lifecycle.status = "failed"
    $lifecycle.exit_code = $LASTEXITCODE
    $lifecycle.error_type = $_.Exception.GetType().FullName
    throw
}
finally {
    if ($awake) { [void][MnrAwake]::SetThreadExecutionState([uint32]2147483648) }
    $lifecycle.keep_awake_active = $false
    $lifecycle.finished_at_utc = [DateTimeOffset]::UtcNow.ToString("o")
    $lifecycle | ConvertTo-Json | Set-Content -LiteralPath $lifecyclePath -Encoding UTF8
    foreach ($key in $previous.Keys) {
        [Environment]::SetEnvironmentVariable($key, $previous[$key], "Process")
    }
}

Write-Output ("Evidence: " + $evidencePath)
