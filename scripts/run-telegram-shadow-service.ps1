[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][string]$RunRoot,
    [Parameter(Mandatory = $true)][string]$StatePath,
    [Parameter(Mandatory = $true)][string]$DatabasePath
)

$ErrorActionPreference = 'Stop'
$statusPath = Join-Path $RunRoot 'shadow-service-status.json'
$transcriptPath = Join-Path $RunRoot 'shadow-service.log'
$previous = if (Test-Path -LiteralPath $statusPath) {
    Get-Content -LiteralPath $statusPath -Raw | ConvertFrom-Json
}
$previousAlive = $previous -and $previous.pid -and (
    Get-Process -Id $previous.pid -ErrorAction SilentlyContinue
)
$lastDisappearance = if ($previous -and $previous.status -eq 'running' -and -not $previousAlive) {
    [ordered]@{
        launcher_pid = $previous.pid
        process_started_at_utc = $previous.process_started_at_utc
        detected_at_utc = [DateTimeOffset]::UtcNow.ToString('o')
    }
} elseif ($previous) { $previous.last_disappearance } else { $null }
if (-not (Test-Path -LiteralPath $DatabasePath -PathType Leaf)) { throw 'Market database missing' }
if (-not (Test-Path -LiteralPath $StatePath -PathType Leaf)) { throw 'Alert state database missing' }

$record = [ordered]@{
    pid = $PID
    process_started_at_utc = [DateTimeOffset]::UtcNow.ToString('o')
    status = 'running'
    restart_count = if ($previous) { [int]$previous.restart_count + 1 } else { 0 }
    last_error = if ($previous -and $previous.status -eq 'running' -and -not $previousAlive) { 'previous_process_disappeared_without_exit' } else { $null }
    last_disappearance = $lastDisappearance
    mode = 'shadow'
    ai_enabled = $false
    telegram_send_enabled = $false
    consume_existing_db = $true
}
$record | ConvertTo-Json | Set-Content -LiteralPath $statusPath -Encoding UTF8
$env:MNR_DATABASE_PATH = $DatabasePath
$transcriptStarted = $false
try {
    Start-Transcript -LiteralPath $transcriptPath -Append | Out-Null
    $transcriptStarted = $true
    & (Join-Path $PSScriptRoot 'run-telegram-shadow-window.ps1') `
        -RunRoot $RunRoot -StatePath $StatePath `
        -MaxRounds 0 -PollSeconds 30 -MaxRuntimeSeconds 0 -KeepAwake | Out-Null
    $record.status = 'completed'
}
catch {
    $record.status = 'failed'
    $record.last_error = $_.Exception.GetType().Name
    throw
}
finally {
    if ($transcriptStarted) { Stop-Transcript | Out-Null }
    $record.finished_at_utc = [DateTimeOffset]::UtcNow.ToString('o')
    $record | ConvertTo-Json | Set-Content -LiteralPath $statusPath -Encoding UTF8
}
