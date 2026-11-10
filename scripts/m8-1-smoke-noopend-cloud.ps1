# M8.1 no-OpenD smoke (cloud mode against a local stub; no real credentials, no public network).
#
# Steps:
#   1. record whether 127.0.0.1:11111 (OpenD) is listening (never touched either way);
#   2. start the offline stub server (Alpaca News / Finnhub News / Finnhub Quote)
#      from backend/tests/fixtures/m8_1_stub_provider_server.py;
#   3. build a temp config dir with fast intervals + temp database, inject FAKE credentials;
#   4. start the production stack with -Mode cloud (must not check or need OpenD);
#   5. verify health/runtime/provider-status/quotes/news and the page (stub news visible, pill honest);
#   6. take Finnhub down -> verify honest degraded state + other providers keep working;
#   7. restore -> verify recovery;
#   8. stop everything, free ports, clean temp run dirs (user database untouched).
#
# Usage: powershell -NoProfile -ExecutionPolicy Bypass -File scripts\m8-1-smoke-noopend-cloud.ps1

param(
    [int]$BackendPort = 8010,
    [int]$FrontendPort = 3001,
    [int]$StubPort = 18990,
    [int]$OpenDPort = 11111
)

$ErrorActionPreference = 'Stop'
$root = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$python = Join-Path $root 'backend\.venv\Scripts\python.exe'
$runDir = Join-Path $root '.run\m8-1-smoke'
$cfgDir = Join-Path $runDir 'config'
$outDir = Join-Path $root 'smoke-evidence\m8-1-evidence'
$stubLog = Join-Path $root 'smoke-evidence\m8-1-stub-server.log'
$stubScript = Join-Path $root 'backend\tests\fixtures\m8_1_stub_provider_server.py'
$probeScript = Join-Path $PSScriptRoot 'm8-1-page-probe.mjs'
$checks = New-Object System.Collections.ArrayList
$stubProcess = $null

function Check {
    param([string]$Name, [bool]$Pass, [string]$Detail = '')
    $entry = @{ check = $Name; pass = $Pass; detail = $Detail }
    [void]$checks.Add($entry)
    $tag = if ($Pass) { 'OK  ' } else { 'FAIL' }
    Write-Output ("{0} {1}{2}" -f $tag, $Name, $(if ($Detail) { " :: $Detail" } else { '' }))
}

function Get-Json {
    param([string]$Url)
    return Invoke-RestMethod -Uri $Url -TimeoutSec 15
}

function Try-GetJson {
    param([string]$Url)
    try { return @{ ok = $true; body = (Get-Json $Url) } } catch { return @{ ok = $false; body = $null; error = $_.Exception.Message } }
}

function Wait-Http {
    param([string]$Url, [int]$TimeoutSeconds = 60)
    $deadline = (Get-Date).AddSeconds($TimeoutSeconds)
    while ((Get-Date) -lt $deadline) {
        try {
            $resp = Invoke-WebRequest -Uri $Url -TimeoutSec 4 -UseBasicParsing
            if ($resp.StatusCode -eq 200) { return $true }
        } catch { }
        Start-Sleep -Milliseconds 500
    }
    return $false
}

try {
    # ---- 0. cleanup any previous run ----
    if (Test-Path $runDir) { Remove-Item -Recurse -Force $runDir -ErrorAction SilentlyContinue }
    New-Item -ItemType Directory -Path $runDir | Out-Null
    New-Item -ItemType Directory -Path $cfgDir | Out-Null
    New-Item -ItemType Directory -Path $outDir -Force | Out-Null

    # ---- 1. OpenD must be absent ----
    $openDListener = Get-NetTCPConnection -LocalPort $OpenDPort -State Listen -ErrorAction SilentlyContinue
    # D 不触碰用户进程：若 OpenD 恰在监听，只如实记录（cloud 模式必须完全不使用它）。
    $openDOwner = $null
    if ($null -ne $openDListener) {
        $ownerProc = Get-Process -Id $openDListener.OwningProcess -ErrorAction SilentlyContinue
        $openDOwner = "pid=$($openDListener.OwningProcess) name=$($ownerProc.ProcessName)"
    }
    Check "OpenD $OpenDPort 状态已如实记录（cloud 不依赖）" $true "listening=$($null -ne $openDListener) $openDOwner"

    # ---- 2. stub server（fixture：backend/tests/fixtures） ----
    $stubArgs = @($stubScript, '--port', "$StubPort")
    $stubProcess = Start-Process -FilePath $python -ArgumentList $stubArgs -WorkingDirectory $root `
        -WindowStyle Hidden -RedirectStandardOutput $stubLog -RedirectStandardError ($stubLog + '.err') -PassThru
    $stubReady = Wait-Http -Url "http://127.0.0.1:$StubPort/__control/state" -TimeoutSeconds 20
    Check 'stub server 启动' $stubReady "pid=$($stubProcess.Id) port=$StubPort"

    # ---- 3. temp config dir: same files, faster intervals (config stays configurable) ----
    Copy-Item (Join-Path $root 'config\*.yaml') $cfgDir
    $newsYaml = Join-Path $cfgDir 'news.yaml'
    $newsText = [System.IO.File]::ReadAllText($newsYaml, [System.Text.Encoding]::UTF8)
    $newsText = $newsText -replace 'alpaca_interval_seconds: 120', 'alpaca_interval_seconds: 3'
    $newsText = $newsText -replace 'finnhub_news_interval_seconds: 300', 'finnhub_news_interval_seconds: 3'
    $newsText = $newsText -replace 'finnhub_quote_poll_seconds: 30', 'finnhub_quote_poll_seconds: 3'
    $newsText = $newsText -replace 'priority_cooldown_seconds: 60', 'priority_cooldown_seconds: 5'
    $newsText = $newsText -replace 'retry_base_seconds: 60', 'retry_base_seconds: 5'
    [System.IO.File]::WriteAllText($newsYaml, $newsText, (New-Object System.Text.UTF8Encoding($true)))
    Check '临时 config（快速周期，无需改仓库配置）' ((Select-String -Path $newsYaml -Pattern 'alpaca_interval_seconds: 3').Count -eq 1)

    # ---- 4. FAKE credentials + stub base URLs 仅通过 -ExtraEnvFile 注入
    #         （WMI 启动不继承调用方环境；-File 无法传 hashtable）
    #         该文件只含 stub 假值，随临时运行目录一起删除；绝不在命令行传真实密钥，
    #         也绝不写入 backend/.env。 ----
    $extraEnvFile = Join-Path $runDir 'stub-env.txt'
    $extraEnvLines = @(
        'MNR_ALPACA_API_KEY_ID=stub-key-id',
        'MNR_ALPACA_API_SECRET_KEY=stub-secret',
        'MNR_FINNHUB_API_KEY=stub-finnhub-key',
        "MNR_ALPACA_BASE_URL=http://127.0.0.1:$StubPort",
        "MNR_FINNHUB_BASE_URL=http://127.0.0.1:$StubPort/api/v1",
        "MNR_CONFIG_DIR=$cfgDir"
    )
    [System.IO.File]::WriteAllLines($extraEnvFile, $extraEnvLines, (New-Object System.Text.UTF8Encoding($true)))

    $startLog = Join-Path $root 'smoke-evidence\m8-1-start-cloud.log'
    $dbPath = Join-Path $runDir 'market.db'
    & powershell.exe -NoProfile -ExecutionPolicy Bypass -File (Join-Path $root 'scripts\start-web.ps1') `
        -Mode cloud -BackendPort $BackendPort -FrontendPort $FrontendPort -DatabasePath $dbPath -ExtraEnvFile $extraEnvFile *> $startLog
    $startExit = $LASTEXITCODE
    Check 'start-web.ps1 -Mode cloud 启动成功（不检查 OpenD）' ($startExit -eq 0) "exit=$startExit"
    if ($startExit -ne 0) { throw "cloud start failed (see $startLog)" }
    $startText = [System.IO.File]::ReadAllText($startLog, [System.Text.Encoding]::UTF8)
    Check 'cloud 启动日志声明不检查/不等待 OpenD' ($startText -like '*不检查也不等待 OpenD*')
    Check 'cloud 启动日志未出现 OpenD 预检通过/失败' (($startText -notlike '*OpenD 预检通过*') -and ($startText -notlike '*[start] UNAVAILABLE*'))
    Check '启动日志只打印额外变量的键名（不打印值）' (($startText -like '*MNR_FINNHUB_API_KEY*') -and ($startText -notlike '*stub-finnhub-key*'))

    # ---- 5. APIs ----
    $health = Get-Json "http://127.0.0.1:$BackendPort/api/health"
    Check 'health ok 且版本 0.8.0' ($health.status -eq 'ok' -and $health.version -eq '0.8.0') "version=$($health.version)"

    $status = Get-Json "http://127.0.0.1:$BackendPort/api/news-provider-status"
    $roles = @{}
    foreach ($entry in $status.providers) { $roles[$entry.role] = $entry }
    Check 'mode=cloud' ($status.mode -eq 'cloud') "mode=$($status.mode)"
    Check '无 Moomoo/OpenD 依赖' (($status.providers | Where-Object { $_.provider -eq 'moomoo' }).Count -eq 0)
    Check 'news_primary=alpaca' ($roles['news_primary'].provider -eq 'alpaca') "provider=$($roles['news_primary'].provider)"
    Check 'news_supplement=finnhub' ($roles['news_supplement'].provider -eq 'finnhub')
    Check 'flash=wallstreetcn' ($roles['flash'].provider -eq 'wallstreetcn')
    Check 'quote=finnhub' ($roles['quote'].provider -eq 'finnhub')
    Check '凭证已按配置注入（不再是 credentials_missing）' ($roles['news_primary'].status -ne 'credentials_missing') "status=$($roles['news_primary'].status)"

    # 等第一轮同步完成（间隔已调成 3s）
    $newsCount = 0
    $deadline = (Get-Date).AddSeconds(45)
    while ((Get-Date) -lt $deadline) {
        $news = Get-Json "http://127.0.0.1:$BackendPort/api/news?limit=50"
        $newsCount = $news.count
        if ($newsCount -gt 0) { break }
        Start-Sleep -Seconds 2
    }
    Check 'stub 新闻进入 NewsItem（无 MoveEvent）' ($newsCount -gt 0) "count=$newsCount"

    $providers = Get-Json "http://127.0.0.1:$BackendPort/api/news?provider=alpaca&limit=5"
    $supplement = Get-Json "http://127.0.0.1:$BackendPort/api/news?provider=finnhub&limit=5"
    Check 'Alpaca 主源条目已入库' ($providers.count -gt 0) "count=$($providers.count)"
    Check 'Finnhub 补充源条目已入库' ($supplement.count -gt 0) "count=$($supplement.count)"
    if ($providers.count -gt 0) {
        $first = $providers.news[0]
        Check '文章 id 落到 provider_id（alpaca:<id>）' ($first.id -like 'alpaca:*' -and $first.provider_id) "id=$($first.id)"
        Check '发布时间来自官方 created_at（UTC）' ($first.published_at_utc -match 'Z|\+00:00') "published=$($first.published_at_utc)"
        Check 'related_symbols 来自官方 symbols（单 symbol）' ($first.related_symbols.Count -eq 1) "symbols=$($first.related_symbols -join ',')"
    }
    Check '多 symbol 主源查询产生多条独立新闻（未被错误合并）' ($providers.count -ge 3) "alpaca_rows=$($providers.count)"

    $quotes = Get-Json "http://127.0.0.1:$BackendPort/api/quotes"
    $available = @($quotes.quotes | Where-Object { $_.available }).Count
    Check 'Finnhub 行情可用' ($available -ge 1) "available=$available/12"
    if ($available -ge 1) {
        $row = ($quotes.quotes | Where-Object { $_.available })[0]
        Check '行情 provider=finnhub' ($row.quote.provider -eq 'finnhub') "provider=$($row.quote.provider)"
        Check 'volume/turnover 保持 null（不造值）' ($null -eq $row.quote.volume -and $null -eq $row.quote.turnover)
        Check 'market_session=UNKNOWN（不猜时段）' ($row.quote.market_session -eq 'UNKNOWN')
        Check '来源时间来自 t' ($row.quote.source_time_utc -ne $null)
    }

    $runtime = Get-Json "http://127.0.0.1:$BackendPort/api/runtime-status"
    Check 'runtime-status 暴露 mode/providers/sync' ($runtime.mode -eq 'cloud' -and $runtime.providers.Count -eq 4 -and $runtime.news.sync.enabled) "rounds=$($runtime.news.sync.rounds) written=$($runtime.news.sync.written_total)"

    # ---- 6. page probe: stub news visible + honest pill ----
    $probeJson = Join-Path $outDir 'page-healthy-1440x900.json'
    $probePng = Join-Path $outDir 'page-healthy-1440x900.png'
    & node $probeScript "http://127.0.0.1:$FrontendPort" '/' $probeJson $probePng '1440x900' *> (Join-Path $root 'smoke-evidence\m8-1-page-probe.log')
    $probe = Get-Content $probeJson -Raw -Encoding UTF8 | ConvertFrom-Json
    Check '页面渲染出 stub 新闻行' ($probe.newsRows -gt 0) "rows=$($probe.newsRows)"
    Check '页面无横向越界' (-not $probe.elementOverflowX)
    Check '健康 stub 下状态胶囊为实时' ($probe.statusPill -like '*实时*') "pill=$($probe.statusPill)"
    Check '页面标题来自 stub 标题' ($probe.firstHeadline -ne $null) "headline=$($probe.firstHeadline)"

    # ---- 7. take Finnhub down: honest degraded + others keep working ----
    Invoke-RestMethod -Uri "http://127.0.0.1:$StubPort/__control/set?finnhub=down" -TimeoutSec 10 | Out-Null
    Start-Sleep -Seconds 12
    $downStatus = Get-Json "http://127.0.0.1:$BackendPort/api/news-provider-status"
    $downRoles = @{}
    foreach ($entry in $downStatus.providers) { $downRoles[$entry.role] = $entry }
    $finnhubState = $downRoles['news_supplement'].status
    Check 'Finnhub 掉线后状态诚实（unavailable/degraded/backoff）' ($finnhubState -ne 'ok' -and $finnhubState -ne 'connected') "status=$finnhubState"
    Check 'Finnhub 掉线不影响 REST/API' ((Get-Json "http://127.0.0.1:$BackendPort/api/health").status -eq 'ok')
    Check 'Finnhub 掉线不影响 Alpaca 主源条目' ((Get-Json "http://127.0.0.1:$BackendPort/api/news?provider=alpaca&limit=5").count -gt 0)
    $downRuntime = Get-Json "http://127.0.0.1:$BackendPort/api/runtime-status"
    Check 'runtime 仍可读' ($downRuntime.mode -eq 'cloud')

    # ---- 8. recovery ----
    Invoke-RestMethod -Uri "http://127.0.0.1:$StubPort/__control/set?finnhub=ok" -TimeoutSec 10 | Out-Null
    $recovered = $false
    $deadline = (Get-Date).AddSeconds(60)
    while ((Get-Date) -lt $deadline) {
        Start-Sleep -Seconds 3
        $recStatus = Get-Json "http://127.0.0.1:$BackendPort/api/news-provider-status"
        $recRoles = @{}
        foreach ($entry in $recStatus.providers) { $recRoles[$entry.role] = $entry }
        if ($recRoles['news_supplement'].status -eq 'ok') { $recovered = $true; break }
    }
    Check 'Finnhub 恢复后状态回到 ok' $recovered

    # ---- 9. evidence snapshot ----
    $evidence = [ordered]@{
        generated_at_utc = (Get-Date).ToUniversalTime().ToString('o')
        mode = $status.mode
        providers = $status.providers
        news_count = (Get-Json "http://127.0.0.1:$BackendPort/api/news?limit=50").count
        quotes_available = $available
        runtime = $runtime
        stub_state = (Get-Json "http://127.0.0.1:$StubPort/__control/state")
        checks = $checks
    }
    $evidence | ConvertTo-Json -Depth 8 | Set-Content -Path (Join-Path $outDir 'smoke-summary.json') -Encoding UTF8
} catch {
    Check 'smoke 未抛异常' $false $_.Exception.Message
} finally {
    # ---- cleanup: stop project processes, free ports, remove temp run dirs ----
    & powershell.exe -NoProfile -ExecutionPolicy Bypass -File (Join-Path $root 'scripts\stop-web.ps1') *> (Join-Path $root 'smoke-evidence\m8-1-stop.log')
    if ($null -ne $stubProcess -and -not $stubProcess.HasExited) {
        Stop-Process -Id $stubProcess.Id -Force -ErrorAction SilentlyContinue
    }
    $stubLeft = Get-NetTCPConnection -LocalPort $StubPort -State Listen -ErrorAction SilentlyContinue
    foreach ($proc in (Get-Process -Name python -ErrorAction SilentlyContinue)) {
        try {
            $cim = Get-CimInstance Win32_Process -Filter ("ProcessId=" + $proc.Id) -ErrorAction SilentlyContinue
            if ($cim -and $cim.CommandLine -and $cim.CommandLine -like '*m8_1_stub_provider_server.py*') {
                Stop-Process -Id $proc.Id -Force -ErrorAction SilentlyContinue
            }
        } catch { }
    }
    Start-Sleep -Seconds 1
    $ports = @{}
    foreach ($port in @($BackendPort, $FrontendPort, $StubPort)) {
        $owner = Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue
        $ports["$port"] = ($null -ne $owner)
    }
    Check '清理：backend/frontend/stub 端口已释放' (-not ($ports.Values -contains $true)) ($ports | ConvertTo-Json -Compress)
    Remove-Item -Recurse -Force $runDir -ErrorAction SilentlyContinue
    Check '清理：临时运行目录已删除' (-not (Test-Path $runDir))

    $failed = @($checks | Where-Object { -not $_.pass }).Count
    $checks | ConvertTo-Json -Depth 5 | Set-Content -Path (Join-Path $outDir 'checks.json') -Encoding UTF8
    Write-Output ("M8-1-NO-OPEND-SMOKE: {0} ({1} checks, {2} failed)" -f $(if ($failed -eq 0) { 'PASS' } else { 'FAIL' }), $checks.Count, $failed)
    if ($failed -gt 0) { exit 1 }
    exit 0
}
