# start-web.ps1 — Windows production 一键启动（next start，非 dev）
param(
    [int]$BackendPort = 8010,
    [int]$FrontendPort = 3001,
    [ValidateSet('mock', 'cloud', 'moomoo')][string]$Mode = 'mock',
    [string]$OpenDHost = '127.0.0.1',
    [int]$OpenDPort = 11111,
    [int]$ReadyTimeoutSeconds = 60,
    # M6：可选隔离数据库（仅显式指定时注入 MNR_DATABASE_PATH；省略时沿用默认 data\market.db）
    [string]$DatabasePath,
    # M8.1：可选额外后端环境变量（键值对）。WMI 启动的进程不继承调用方环境变量，
    # 因此离线 stub smoke / 本地覆盖必须走这里；不要用它在命令行传入真实密钥。
    [hashtable]$ExtraEnv = @{},
    # M8.1：等价的 KEY=VALUE 文本文件（-File 调用方式无法传 hashtable）；只打印键名。
    [string]$ExtraEnvFile,
    [switch]$OpenBrowser,
    [switch]$BackendOnly,
    [switch]$FrontendOnly
)

$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'web-common.ps1')

if ($BackendOnly -and $FrontendOnly) {
    Write-Error "[start] -BackendOnly 与 -FrontendOnly 不能同时使用"
    exit 1
}

$root = Get-ProjectRoot
$backendDir = Get-BackendDir $root
$frontendDir = Get-FrontendDir $root
$python = Get-VenvPython $root
$node = Get-NodeExe
$apiBase = New-ApiBase $BackendPort
$frontendUrl = "http://127.0.0.1:$FrontendPort"
$backendUrl = "http://127.0.0.1:$BackendPort"
$startBackend = -not $FrontendOnly
$startFrontend = -not $BackendOnly

# ---------- 可选隔离数据库：必须位于项目目录内，绝不越界写盘 ----------
$dbPathResolved = $null
if ($DatabasePath) {
    $dbPathResolved = [System.IO.Path]::GetFullPath($DatabasePath)
    $rootFull = [System.IO.Path]::GetFullPath($root)
    if (-not $rootFull.EndsWith('\')) { $rootFull = $rootFull + '\' }
    if (-not $dbPathResolved.StartsWith($rootFull, [System.StringComparison]::OrdinalIgnoreCase)) {
        Write-Error "[start] -DatabasePath 必须位于项目目录内：$dbPathResolved"
        exit 1
    }
    if (-not $startBackend) {
        Write-Error "[start] -DatabasePath 仅对 backend 生效，不能与 -FrontendOnly 同时使用"
        exit 1
    }
    $dbDir = Split-Path -Parent $dbPathResolved
    if ($dbDir -and -not (Test-Path $dbDir)) { New-Item -ItemType Directory -Path $dbDir | Out-Null }
}

Write-Output "[start] 模式=$Mode backend=$backendUrl frontend=$frontendUrl"
if ($dbPathResolved) {
    Write-Output "[start] 数据库（MNR_DATABASE_PATH，仅本次启动）：$dbPathResolved"
} else {
    Write-Output "[start] 数据库：默认 data\market.db"
}

Write-Output "[start] 模式=$Mode backend=$backendUrl frontend=$frontendUrl"
if ($Mode -eq 'mock') {
    Write-Output "[start] 当前为 mock 模式：使用本地 mock 行情/新闻数据，不连接真实 Moomoo。"
    Write-Output "[start] 如需真实 Moomoo：-Mode moomoo（需本机 OpenD 且具备权限）。"
}

# ---------- 前置检查（不结束任何占用进程） ----------
if ($startBackend) {
    if (-not (Test-Path $python)) {
        Write-Error "[start] 缺少 backend\.venv\Scripts\python.exe；请先创建 venv 并安装依赖。"
        exit 1
    }
    $owner = Get-PortOwnerInfo -Port $BackendPort
    if ($owner.InUse) {
        Write-Error "[start] 端口冲突：$(Format-PortOwner $owner)"
        exit 1
    }
}
if ($startFrontend) {
    if ($null -eq $node) { Write-Error "[start] 未找到 node"; exit 1 }
    $meta = Read-JsonFile (Get-BuildMetaPath $root)
    if ($null -eq $meta) {
        Write-Error "[start] 缺少 production 构建元数据；请先运行： scripts\build-web.ps1 -BackendPort $BackendPort"
        exit 1
    }
    if ($meta.apiBase -ne $apiBase) {
        Write-Error "[start] 构建期 API base 与实际不一致（build=$($meta.apiBase) expected=$apiBase）；请重新运行 build-web.ps1 -BackendPort $BackendPort"
        exit 1
    }
    if (-not (Test-Path (Join-Path $frontendDir '.next\BUILD_ID'))) {
        Write-Error "[start] 缺少 frontend\.next\BUILD_ID；请先运行 build-web.ps1"
        exit 1
    }
    $owner = Get-PortOwnerInfo -Port $FrontendPort
    if ($owner.InUse) {
        Write-Error "[start] 端口冲突：$(Format-PortOwner $owner)"
        exit 1
    }
}

# ---------- moomoo 模式：只做本地 OpenD 可达性预检，不读账号/权限/凭证 ----------
if ($Mode -eq 'moomoo') {
    $reachable = Test-OpenDReachable -HostName $OpenDHost -Port $OpenDPort
    if (-not $reachable) {
        Write-Error "[start] UNAVAILABLE：OpenD $OpenDHost`:$OpenDPort 不可达。moomoo 模式不会静默回退 mock；请启动 OpenD 或使用 -Mode mock/-Mode cloud。"
        exit 1
    }
    Write-Output "[start] OpenD 预检通过：$OpenDHost`:$OpenDPort（只检查可达性，不读取账号/凭证）"
}

# ---------- cloud 模式：不检查 OpenD；只做“凭证是否配置”的只读诊断 ----------
# 缺凭证不是启动失败：backend 照常启动并如实报 credentials_missing，绝不回退 mock、绝不生成假数据。
if ($Mode -eq 'cloud') {
    Write-Output "[start] cloud 模式：不检查也不等待 OpenD（Moomoo/OpenD 仅显式 -Mode moomoo 使用）。"
    $report = Get-CloudCredentialReport -Root $root -ExtraEnvFile $ExtraEnvFile
    $missing = @($report | Where-Object { -not $_.Present })
    foreach ($item in $report) {
        $state = if ($item.Present) { "已配置（$($item.Source)）" } else { '未配置' }
        Write-Output ("[start] 凭证 {0}（{1}）：{2}" -f $item.Name, $item.Role, $state)
    }
    if ($missing.Count -gt 0) {
        Write-Warning ("[start] 缺少 {0} 项 cloud 凭证：页面与 API 会显示「未配置数据源凭证」，不会显示「实时」，也不会回退 mock；填入 backend\.env 后重启即可。" -f $missing.Count)
    }
}

# provider 环境变量由纯函数唯一决定（mock 全 mock；cloud = finnhub+alpaca+wallstreetcn；moomoo 用真实 quote/search + wallstreetcn flash）
$providerEnv = Get-ModeProviderEnvironment -Mode $Mode -OpenDHost $OpenDHost -OpenDPort $OpenDPort
Write-Output "[start] provider 映射（Mode=$Mode）：quote=$($providerEnv['MNR_QUOTE_PROVIDER']) news=$($providerEnv['MNR_NEWS_PROVIDER']) supplement=$($providerEnv['MNR_NEWS_SUPPLEMENT_PROVIDER']) flash=$($providerEnv['MNR_FLASH_NEWS_PROVIDER'])"
if ($Mode -eq 'mock') {
    Write-Output "[start] mock 模式：quote/news/flash 全部为 mock，不连接 OpenD、不访问公网。"
} elseif ($Mode -eq 'cloud') {
    Write-Output "[start] cloud 模式：quote=finnhub，news=alpaca（主）+ finnhub（补充），flash=wallstreetcn（固定公开页）；真实源失败会如实 unavailable/credentials_missing，绝不静默回退 mock。"
} else {
    Write-Output "[start] moomoo 模式：quote/search=moomoo（OpenD $OpenDHost`:$OpenDPort），flash=wallstreetcn（固定公开页）；真实源失败会如实 unavailable，绝不静默回退 mock。"
}

$created = @()
$logDir = Get-LogDir $root
$runDir = Get-RunDir $root
$stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
$startLog = Join-Path $logDir "start-$stamp.log"

try {
    if ($startBackend) {
        $corsOrigins = New-CorsOriginsJson -FrontendPort $FrontendPort
        $env:MNR_CORS_ORIGINS = $corsOrigins
        $backendEnv = @{ MNR_CORS_ORIGINS = $corsOrigins }
        foreach ($key in $providerEnv.Keys) { $backendEnv[$key] = $providerEnv[$key] }
        if ($dbPathResolved) { $backendEnv['MNR_DATABASE_PATH'] = $dbPathResolved }
        # M8.1：额外环境变量（键名会打印，值绝不打印；用于离线 stub smoke / 本地覆盖）
        $extraKeys = @()
        foreach ($key in $ExtraEnv.Keys) {
            $backendEnv[$key] = [string]$ExtraEnv[$key]
            $extraKeys += $key
        }
        if ($ExtraEnvFile) {
            $envFilePath = [System.IO.Path]::GetFullPath($ExtraEnvFile)
            if (-not (Test-Path $envFilePath)) {
                Write-Error "[start] -ExtraEnvFile 不存在：$envFilePath"
                exit 1
            }
            foreach ($line in (Get-Content -Path $envFilePath -Encoding UTF8)) {
                $text = $line.Trim()
                if ($text.Length -eq 0 -or $text.StartsWith('#')) { continue }
                $idx = $text.IndexOf('=')
                if ($idx -le 0) { continue }
                $key = $text.Substring(0, $idx).Trim()
                $value = $text.Substring($idx + 1).Trim()
                if ($key.Length -eq 0) { continue }
                $backendEnv[$key] = $value
                $extraKeys += $key
            }
        }
        if ($extraKeys.Count -gt 0) {
            Write-Output ("[start] 额外注入环境变量（仅键名）：{0}" -f (($extraKeys | Sort-Object -Unique) -join ', '))
        }
        $backendOut = Join-Path $logDir "backend-$stamp.out.log"
        $backendErr = Join-Path $logDir "backend-$stamp.err.log"
        $backendBatch = Join-Path $runDir 'launch-backend.cmd'
        $null = New-LaunchBatchFile -Path $backendBatch -WorkingDirectory $backendDir -Environment $backendEnv `
            -FilePath $python -Arguments @('-m', 'uvicorn', 'app.main:app', '--host', '127.0.0.1', '--port', "$BackendPort") `
            -StdOutPath $backendOut -StdErrPath $backendErr
        Write-Output "[start] 启动 backend：$python -m uvicorn app.main:app --host 127.0.0.1 --port $BackendPort"
        Write-Output "[start] MNR_CORS_ORIGINS=$corsOrigins"
        Write-Output "[start] 注入 MNR_QUOTE_PROVIDER=$($backendEnv['MNR_QUOTE_PROVIDER']) MNR_NEWS_PROVIDER=$($backendEnv['MNR_NEWS_PROVIDER']) MNR_FLASH_NEWS_PROVIDER=$($backendEnv['MNR_FLASH_NEWS_PROVIDER'])"
        $backendPid = Start-DetachedCommand -CommandLine ('cmd.exe /c "' + $backendBatch + '"') -WorkingDirectory $backendDir
        $backendRecord = New-ProcessRecord -Name 'backend' -ProcessId $backendPid -Port $BackendPort -Url $backendUrl `
            -ExpectedCommandPattern ("launch-backend\.cmd") -Root $root
        $created += $backendRecord
        "[{0}] start backend launcher pid={1} log={2}" -f (Get-Date -Format 'o'), $backendPid, $backendOut | Add-Content -Path $startLog -Encoding UTF8
        if (-not (Wait-HttpOk -Url "$backendUrl/api/health" -TimeoutSeconds $ReadyTimeoutSeconds)) {
            Write-Error "[start] backend 未在 $ReadyTimeoutSeconds 秒内就绪（launcher pid=$backendPid）；日志：$backendOut / $backendErr`n$(Get-FileTail $backendErr)"
            throw "backend-not-ready"
        }
        Write-Output "[start] backend 就绪：$backendUrl/api/health 200（launcher pid=$backendPid）"

        # CORS 与前端 origin 成对校验（预检必须放行该 origin）
        try {
            $preflight = Invoke-WebRequest -Uri "$backendUrl/api/health" -Method Options -UseBasicParsing -TimeoutSec 5 `
                -Headers @{ Origin = $frontendUrl; 'Access-Control-Request-Method' = 'GET' }
            $allow = $preflight.Headers['Access-Control-Allow-Origin']
            if ($allow -ne $frontendUrl) {
                Write-Error "[start] CORS 校验失败：预检返回 Allow-Origin=$allow，期望 $frontendUrl"
                throw "cors-mismatch"
            }
            Write-Output "[start] CORS 校验通过：允许 origin $frontendUrl"
        } catch {
            if ($_.Exception.Message -like '*CORS*') { throw }
            Write-Error "[start] CORS 预检请求失败：$($_.Exception.Message)"
            throw "cors-preflight-failed"
        }
    }

    if ($startFrontend) {
        $nextBin = Join-Path $frontendDir 'node_modules\next\dist\bin\next'
        $frontendOut = Join-Path $logDir "frontend-$stamp.out.log"
        $frontendErr = Join-Path $logDir "frontend-$stamp.err.log"
        $frontendBatch = Join-Path $runDir 'launch-frontend.cmd'
        $null = New-LaunchBatchFile -Path $frontendBatch -WorkingDirectory $frontendDir `
            -FilePath $node -Arguments @($nextBin, 'start', '-p', "$FrontendPort", '-H', '127.0.0.1') `
            -StdOutPath $frontendOut -StdErrPath $frontendErr
        Write-Output "[start] 启动 frontend（production next start）：node $nextBin start -p $FrontendPort -H 127.0.0.1"
        $frontendPid = Start-DetachedCommand -CommandLine ('cmd.exe /c "' + $frontendBatch + '"') -WorkingDirectory $frontendDir
        $frontendRecord = New-ProcessRecord -Name 'frontend' -ProcessId $frontendPid -Port $FrontendPort -Url $frontendUrl `
            -ExpectedCommandPattern ("launch-frontend\.cmd") -Root $root
        $created += $frontendRecord
        "[{0}] start frontend launcher pid={1} log={2}" -f (Get-Date -Format 'o'), $frontendPid, $frontendOut | Add-Content -Path $startLog -Encoding UTF8
        if (-not (Wait-HttpOk -Url $frontendUrl -TimeoutSeconds $ReadyTimeoutSeconds)) {
            Write-Error "[start] frontend 未在 $ReadyTimeoutSeconds 秒内就绪（launcher pid=$frontendPid）；日志：$frontendOut / $frontendErr`n$(Get-FileTail $frontendErr)"
            throw "frontend-not-ready"
        }
        $page = Invoke-WebRequest -Uri $frontendUrl -UseBasicParsing -TimeoutSec 5
        if ($page.Content -match 'next-dev' -or $page.Content -match 'nextjs-portal') {
            Write-Error "[start] 检测到 Next dev overlay/资源，production 校验失败"
            throw "dev-artifact-detected"
        }
        if ($page.Content -notmatch '_next/static') {
            Write-Error "[start] frontend 响应不像 production build（缺少 _next/static）"
            throw "not-production-build"
        }
        Write-Output "[start] frontend 就绪：$frontendUrl 200（pid=$frontendPid，production）"
    }

    if ($OpenBrowser -and $startFrontend) {
        Start-Process $frontendUrl | Out-Null
        Write-Output "[start] 已打开浏览器：$frontendUrl"
    }

    Write-Output "[start] 启动成功。模式=$Mode"
    Write-Output "  provider: quote=$($providerEnv['MNR_QUOTE_PROVIDER']) search=$($providerEnv['MNR_NEWS_PROVIDER']) flash=$($providerEnv['MNR_FLASH_NEWS_PROVIDER'])"
    if ($startBackend) { Write-Output "  backend : $backendUrl  (health: $backendUrl/api/health)" }
    if ($startFrontend) { Write-Output "  frontend: $frontendUrl" }
    Write-Output "  停止： scripts\stop-web.ps1"
    exit 0
} catch {
    Write-Warning "[start] 启动失败：$($_.Exception.Message)；清理本次已创建的进程，避免半启动残留。"
    foreach ($record in $created) {
        $null = Stop-RecordedProcess -Name $record.name -Root $root -Quiet
    }
    exit 1
}
