[CmdletBinding()]
param(
    [ValidateSet("off", "shadow", "live")]
    [string]$Mode = "shadow",
    [switch]$Once,
    [ValidateRange(0, 1000000)]
    [int]$MaxRounds = 0,
    [ValidateRange(0, 604800)]
    [int]$MaxRuntimeSeconds = 0,
    [ValidateSet("configured", "mock", "cloud", "moomoo")]
    [string]$ProviderMode = "configured",
    [switch]$ConsumeExistingDb,
    [switch]$AllowLive
)

$ErrorActionPreference = "Stop"
$projectRoot = Split-Path -Parent $PSScriptRoot
$backendDir = Join-Path $projectRoot "backend"
$python = Join-Path $backendDir ".venv\Scripts\python.exe"

if (-not (Test-Path -LiteralPath $python -PathType Leaf)) {
    throw "Missing backend virtual environment: $python"
}
if ($Mode -eq "live") {
    if (-not $AllowLive) {
        throw "Live mode requires the explicit -AllowLive switch."
    }
    if ($env:MNR_TELEGRAM_SEND_ENABLED -ne "true") {
        throw "Live mode also requires MNR_TELEGRAM_SEND_ENABLED=true in the process environment."
    }
}

$previousMode = $env:MNR_ALERT_MODE
$providerKeys = @(
    "MNR_PROVIDER_MODE",
    "MNR_NEWS_PROVIDER",
    "MNR_NEWS_SUPPLEMENT_PROVIDER"
)
$previousProviders = @{}
foreach ($key in $providerKeys) {
    $previousProviders[$key] = [Environment]::GetEnvironmentVariable($key, "Process")
}
try {
    $env:MNR_ALERT_MODE = $Mode
    if (-not $ConsumeExistingDb -and $ProviderMode -ne "configured") {
        $env:MNR_PROVIDER_MODE = $ProviderMode
        if ($ProviderMode -eq "cloud") {
            $env:MNR_NEWS_PROVIDER = "alpaca"
            $env:MNR_NEWS_SUPPLEMENT_PROVIDER = "finnhub"
        }
        elseif ($ProviderMode -eq "moomoo") {
            $env:MNR_NEWS_PROVIDER = "moomoo"
            $env:MNR_NEWS_SUPPLEMENT_PROVIDER = "disabled"
        }
        else {
            $env:MNR_NEWS_PROVIDER = "mock"
            $env:MNR_NEWS_SUPPLEMENT_PROVIDER = "disabled"
        }
    }
    $arguments = @("-u", "-m", "app.alerts.cli", "run")
    if ($Once) {
        $arguments += "--once"
    }
    if ($MaxRounds -gt 0) {
        $arguments += @("--max-rounds", $MaxRounds)
    }
    if ($MaxRuntimeSeconds -gt 0) {
        $arguments += @("--max-runtime-seconds", $MaxRuntimeSeconds)
    }
    if ($ConsumeExistingDb) {
        $arguments += "--consume-existing-db"
    }
    Push-Location $backendDir
    try {
        & $python @arguments
        if ($LASTEXITCODE -ne 0) {
            throw "Alert worker exited with code $LASTEXITCODE"
        }
    }
    finally {
        Pop-Location
    }
}
finally {
    if ($null -eq $previousMode) {
        Remove-Item Env:MNR_ALERT_MODE -ErrorAction SilentlyContinue
    }
    else {
        $env:MNR_ALERT_MODE = $previousMode
    }
    foreach ($key in $providerKeys) {
        [Environment]::SetEnvironmentVariable($key, $previousProviders[$key], "Process")
    }
}
