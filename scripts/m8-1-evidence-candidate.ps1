# M8.1 candidate evidence: capture the visible status-UI states (cloud stub / credentials missing / mock / disconnected).
# The cloud states use the LOCAL STUB server (development fixture data, not real market data);
# every screenshot is declared as such in the candidate README.
#
# Usage: powershell -NoProfile -ExecutionPolicy Bypass -File smoke-evidence/m8-1-evidence.ps1

param(
    [int]$BackendPort = 8010,
    [int]$FrontendPort = 3001,
    [int]$StubPort = 18991
)

$ErrorActionPreference = 'Stop'
$root = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$python = Join-Path $root 'backend\.venv\Scripts\python.exe'
$runDir = Join-Path $root '.run\m8-1-evidence'
$cfgDir = Join-Path $runDir 'config'
$outDir = Join-Path $root 'design-evidence\v0.8.0-candidate.1'
$probe = Join-Path $PSScriptRoot 'm8-1-page-probe.mjs'
$stubScript = Join-Path $root 'backend\tests\fixtures\m8_1_stub_provider_server.py'
$stubProcess = $null
$results = New-Object System.Collections.ArrayList

function Probe {
    param([string]$Page, [string]$Slug, [string]$Viewport)
    $json = Join-Path $outDir "probe-$Slug.json"
    $png = Join-Path $outDir "$Slug.png"
    $log = Join-Path $root "smoke-evidence\m8-1-probe-$Slug.log"
    & node $probe "http://127.0.0.1:$FrontendPort" $Page $json $png $Viewport *> $log
    $measured = Get-Content $json -Raw -Encoding UTF8 | ConvertFrom-Json
    [void]$results.Add([ordered]@{
        slug       = $Slug
        page       = $Page
        viewport   = $Viewport
        statusPill = $measured.statusPill
        newsRows   = $measured.newsRows
        overflowX  = $measured.overflowX
        elementOverflowX = $measured.elementOverflowX
        error      = $measured.error
    })
    Write-Output ("[evidence] {0} pill='{1}' rows={2} overflowX={3} elementOverflowX={4}" -f `
        $Slug, $measured.statusPill, $measured.newsRows, $measured.overflowX, $measured.elementOverflowX)
}

function Wait-Backend {
    param([int]$TimeoutSeconds = 60)
    $deadline = (Get-Date).AddSeconds($TimeoutSeconds)
    while ((Get-Date) -lt $deadline) {
        try {
            $r = Invoke-WebRequest -Uri "http://127.0.0.1:$BackendPort/api/health" -TimeoutSec 3 -UseBasicParsing
            if ($r.StatusCode -eq 200) { return $true }
        } catch { }
        Start-Sleep -Milliseconds 400
    }
    return $false
}

function Stop-Stack {
    & powershell.exe -NoProfile -ExecutionPolicy Bypass -File (Join-Path $root 'scripts\stop-web.ps1') *> (Join-Path $root 'smoke-evidence\m8-1-evidence-stop.log')
    Start-Sleep -Seconds 2
}

function Start-Cloud {
    param([string]$ExtraEnvFile, [string]$DatabasePath)
    $args = @(
        '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', (Join-Path $root 'scripts\start-web.ps1'),
        '-Mode', 'cloud', '-BackendPort', "$BackendPort", '-FrontendPort', "$FrontendPort"
    )
    if ($DatabasePath) { $args += @('-DatabasePath', $DatabasePath) }
    if ($ExtraEnvFile) { $args += @('-ExtraEnvFile', $ExtraEnvFile) }
    & powershell.exe @args *> (Join-Path $root 'smoke-evidence\m8-1-evidence-start.log')
    return ($LASTEXITCODE -eq 0)
}

try {
    if (Test-Path $runDir) { Remove-Item -Recurse -Force $runDir -ErrorAction SilentlyContinue }
    New-Item -ItemType Directory -Path $runDir | Out-Null
    New-Item -ItemType Directory -Path $cfgDir | Out-Null
    New-Item -ItemType Directory -Path $outDir -Force | Out-Null

    # fast intervals so the stub news shows up quickly during capture
    Copy-Item (Join-Path $root 'config\*.yaml') $cfgDir
    $newsYaml = Join-Path $cfgDir 'news.yaml'
    $newsText = [System.IO.File]::ReadAllText($newsYaml, [System.Text.Encoding]::UTF8)
    $newsText = $newsText -replace 'alpaca_interval_seconds: 120', 'alpaca_interval_seconds: 3'
    $newsText = $newsText -replace 'finnhub_news_interval_seconds: 300', 'finnhub_news_interval_seconds: 3'
    $newsText = $newsText -replace 'finnhub_quote_poll_seconds: 30', 'finnhub_quote_poll_seconds: 3'
    [System.IO.File]::WriteAllText($newsYaml, $newsText, (New-Object System.Text.UTF8Encoding($true)))

    # ---- stub (fixture data) ----
    $stubLog = Join-Path $root 'smoke-evidence\m8-1-evidence-stub.log'
    $stubProcess = Start-Process -FilePath $python `
        -ArgumentList @($stubScript, '--port', "$StubPort") `
        -WorkingDirectory $root -WindowStyle Hidden -RedirectStandardOutput $stubLog -RedirectStandardError ($stubLog + '.err') -PassThru
    Start-Sleep -Seconds 2

    # ---- A. cloud + stub credentials (healthy) ----
    $extraEnvFile = Join-Path $runDir 'stub-env.txt'
    [System.IO.File]::WriteAllLines($extraEnvFile, @(
        'MNR_ALPACA_API_KEY_ID=stub-key-id',
        'MNR_ALPACA_API_SECRET_KEY=stub-secret',
        'MNR_FINNHUB_API_KEY=stub-finnhub-key',
        "MNR_ALPACA_BASE_URL=http://127.0.0.1:$StubPort",
        "MNR_FINNHUB_BASE_URL=http://127.0.0.1:$StubPort/api/v1",
        "MNR_CONFIG_DIR=$cfgDir"
    ), (New-Object System.Text.UTF8Encoding($true)))
    if (-not (Start-Cloud -ExtraEnvFile $extraEnvFile -DatabasePath (Join-Path $runDir 'cloud.db'))) { throw 'cloud (with stub credentials) failed to start' }
    Start-Sleep -Seconds 12
    Probe '/' 'cloud-healthy-overview-1440x900' '1440x900'
    Probe '/system' 'cloud-healthy-system-1440x900' '1440x900'
    Probe '/' 'cloud-healthy-overview-390x844' '390x844'
    Stop-Stack

    # ---- B. cloud without credentials（同样使用临时库：绝不触碰 data\market.db） ----
    if (-not (Start-Cloud -ExtraEnvFile $null -DatabasePath (Join-Path $runDir 'cloud-nocreds.db'))) { throw 'cloud (without credentials) failed to start' }
    Start-Sleep -Seconds 8
    Probe '/' 'credentials-missing-overview-1440x900' '1440x900'
    Probe '/system' 'credentials-missing-system-1440x900' '1440x900'
    Stop-Stack

    # ---- C. mock mode（临时库） ----
    & powershell.exe -NoProfile -ExecutionPolicy Bypass -File (Join-Path $root 'scripts\start-web.ps1') `
        -Mode mock -BackendPort $BackendPort -FrontendPort $FrontendPort -DatabasePath (Join-Path $runDir 'mock.db') *> (Join-Path $root 'smoke-evidence\m8-1-evidence-start.log')
    if ($LASTEXITCODE -ne 0) { throw 'mock mode failed to start' }
    Start-Sleep -Seconds 8
    Probe '/' 'mock-overview-1440x900' '1440x900'
    Probe '/' 'mock-overview-390x844' '390x844'
    Stop-Stack

    # ---- D. backend disconnected ----
    & powershell.exe -NoProfile -ExecutionPolicy Bypass -File (Join-Path $root 'scripts\start-web.ps1') `
        -FrontendOnly -BackendPort $BackendPort -FrontendPort $FrontendPort *> (Join-Path $root 'smoke-evidence\m8-1-evidence-start.log')
    if ($LASTEXITCODE -ne 0) { throw 'frontend-only start failed' }
    Start-Sleep -Seconds 6
    Probe '/' 'disconnected-overview-1440x900' '1440x900'
} finally {
    Stop-Stack
    if ($null -ne $stubProcess -and -not $stubProcess.HasExited) {
        Stop-Process -Id $stubProcess.Id -Force -ErrorAction SilentlyContinue
    }
    foreach ($proc in (Get-Process -Name python -ErrorAction SilentlyContinue)) {
        try {
            $cim = Get-CimInstance Win32_Process -Filter ("ProcessId=" + $proc.Id) -ErrorAction SilentlyContinue
            if ($cim -and $cim.CommandLine -and $cim.CommandLine -like '*m8_1_stub_provider_server.py*') {
                Stop-Process -Id $proc.Id -Force -ErrorAction SilentlyContinue
            }
        } catch { }
    }
    $results | ConvertTo-Json -Depth 5 | Set-Content -Path (Join-Path $outDir 'probe-metrics.json') -Encoding UTF8
    Remove-Item -Recurse -Force $runDir -ErrorAction SilentlyContinue
    Write-Output ("[evidence] captures={0} out={1}" -f $results.Count, $outDir)
    $bad = @($results | Where-Object { $_.error -or $_.overflowX -or $_.elementOverflowX }).Count
    Write-Output ("M8-1-EVIDENCE: {0}" -f $(if ($bad -eq 0) { 'PASS' } else { "FAIL ($bad)" }))
    if ($bad -ne 0) { exit 1 }
}
