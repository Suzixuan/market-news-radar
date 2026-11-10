# doctor-web.ps1 — 只读诊断（不结束任何进程、不修改任何文件）
param(
    [int]$BackendPort = 8010,
    [int]$FrontendPort = 3001,
    [ValidateSet('auto', 'mock', 'cloud', 'moomoo')][string]$Mode = 'auto',
    [string]$OpenDHost = '127.0.0.1',
    [int]$OpenDPort = 11111
)

$ErrorActionPreference = 'Continue'
. (Join-Path $PSScriptRoot 'web-common.ps1')

$root = Get-ProjectRoot
$backendDir = Get-BackendDir $root
$frontendDir = Get-FrontendDir $root
$problems = 0
$warnings = 0

function Report {
    param([string]$Level, [string]$Name, [string]$Detail)
    $tag = switch ($Level) { 'OK' { '[OK]  ' } 'WARN' { '[WARN]' } 'FAIL' { '[FAIL]' } default { '[?]   ' } }
    Write-Output "$tag $Name — $Detail"
}

Write-Output "Market News Radar doctor（只读）"
Write-Output "项目根：$root"
Write-Output "默认端口：backend 127.0.0.1:$BackendPort / frontend 127.0.0.1:$FrontendPort（端口覆盖需成对使用）"
Write-Output ""

# Python / venv
$python = Get-VenvPython $root
if (Test-Path $python) {
    try {
        $ver = (& $python --version 2>&1) -join ' '
        Report OK 'backend venv' "$python（$ver）"
    } catch {
        Report FAIL 'backend venv' "存在但无法执行：$($_.Exception.Message)"; $problems++
    }
} else {
    Report FAIL 'backend venv' "缺少 $python；请执行： cd backend; python -m venv .venv"; $problems++
}

# 后端依赖健康（只读 pip check；失败不阻断 doctor 其余检查）
if (Test-Path $python) {
    try {
        $pipOut = (& $python -m pip check 2>&1) -join ' '
        if ($LASTEXITCODE -eq 0) { Report OK 'backend deps' 'pip check 通过' }
        else { Report WARN 'backend deps' "pip check：$pipOut"; $warnings++ }
    } catch {
        Report WARN 'backend deps' "pip check 无法执行：$($_.Exception.Message)"; $warnings++
    }
}

# Node / npm
$node = Get-NodeExe
$npm = Get-NpmCmd
if ($null -ne $node) { Report OK 'node' "$((& $node --version 2>&1) -join '')" } else { Report FAIL 'node' '未找到 node'; $problems++ }
if ($null -ne $npm) { Report OK 'npm' "$((& $npm --version 2>&1) -join '')" } else { Report FAIL 'npm' '未找到 npm.cmd'; $problems++ }

# node_modules 与 production build
$nextPkg = Join-Path $frontendDir 'node_modules\next\package.json'
if (Test-Path $nextPkg) { Report OK 'frontend deps' 'node_modules/next 存在' } else { Report FAIL 'frontend deps' '缺少 node_modules；请执行 npm.cmd ci --ignore-scripts'; $problems++ }
$buildId = Join-Path $frontendDir '.next\BUILD_ID'
if (Test-Path $buildId) { Report OK 'production build' ".next/BUILD_ID=$((Get-Content $buildId -Raw).Trim())" } else { Report FAIL 'production build' '缺少 .next/BUILD_ID；请执行 scripts\build-web.ps1'; $problems++ }

# 构建元数据与 API base 一致性（-NoCreate：只读检查不得创建 .run）
$meta = Read-JsonFile (Get-BuildMetaPath $root -NoCreate)
$expectedApi = New-ApiBase $BackendPort
if ($null -eq $meta) {
    Report WARN 'build metadata' '无 .run/frontend-build.json（start 会要求在 build-web.ps1 后启动）'; $warnings++
} elseif ($meta.apiBase -ne $expectedApi) {
    Report FAIL 'API base 一致性' "build=$($meta.apiBase) expected=$expectedApi；需重新 build-web.ps1 -BackendPort $BackendPort"; $problems++
} else {
    Report OK 'API base 一致性' "$expectedApi"
}

# M6：日志文件只报告存在/大小/最后修改/是否超出轮转边界，绝不读取或打印正文
$appLogDir = Get-AppLogDirPath $root
$logMaxBytes = 2 * 1024 * 1024
$logBackupCount = 3
$logConfigFile = Join-Path $backendDir '.env'
foreach ($name in @('app.log', 'provider.log', 'error.log')) {
    $path = Join-Path $appLogDir $name
    if (-not (Test-Path $path)) {
        Report WARN "日志 $name" '不存在（服务首次启动后生成）'; $warnings++
        continue
    }
    $info = Get-Item $path
    $size = $info.Length
    if ($size -gt $logMaxBytes) {
        Report WARN "日志 $name" "size=$size 超过轮转阈值 $logMaxBytes（保留 $logBackupCount 个备份）"; $warnings++
    } else {
        Report OK "日志 $name" "size=$size lastWrite=$($info.LastWriteTime.ToString('yyyy-MM-dd HH:mm:ss'))"
    }
    $rolled = @(Get-ChildItem ($path + '.*') -ErrorAction SilentlyContinue)
    if ($rolled.Count -gt $logBackupCount) {
        Report WARN "日志 $name 备份数" "$($rolled.Count) 个，超过预期 $logBackupCount"; $warnings++
    }
}
if (-not $appLogDir -or -not (Test-Path $appLogDir)) {
    Report WARN '日志目录' "$appLogDir 不存在（服务首次启动后生成）"; $warnings++
}

# 与本项目运行记录比对（只读）
$records = @{}
foreach ($name in @('backend', 'frontend')) {
    $record = Read-JsonFile (Get-RecordPath $name $root -NoCreate)
    $records[$name] = @{ Record = $record; Identity = $null }
    if ($null -eq $record) { Report OK "运行记录 $name" '无记录（未启动或在 stop 后）'; continue }
    $identity = Test-ProcessRecordIdentity $record
    $records[$name].Identity = $identity
    if ($identity.Match) { Report OK "运行记录 $name" "pid=$($record.pid) 身份匹配，$($record.url)" }
    else { Report WARN "运行记录 $name" "记录 pid=$($record.pid) 未匹配（$($identity.Reason)）；stop 只会清理记录、不会结束该进程"; $warnings++ }
}

# 端口占用（只读；不结束占用者；“本项目的记录进程”与“无关进程”分别报告）
$backOwner = Get-PortOwnerInfo -Port $BackendPort
$frontOwner = Get-PortOwnerInfo -Port $FrontendPort

function Test-IsOwnRecordProcess {
    param($Owner, $Entry)
    if (-not $Owner.InUse) { return $false }
    if ($null -eq $Entry.Record) { return $false }
    if ($null -eq $Entry.Identity -or -not $Entry.Identity.Match) { return $false }
    if ($Owner.Pid -eq [int]$Entry.Record.pid) { return $true }
    # 记录的是 bat 启动器（cmd.exe），真正监听端口的是它的子进程
    return (Test-ProcessDescendsFrom -ProcessId $Owner.Pid -AncestorId ([int]$Entry.Record.pid))
}

if ($backOwner.InUse) {
    if (Test-IsOwnRecordProcess $backOwner $records['backend']) {
        Report OK "端口 $BackendPort" "本启动器记录的 backend 正在监听（pid=$($backOwner.Pid)）"
    } else {
        Report WARN "端口 $BackendPort" (Format-PortOwner $backOwner); $warnings++
    }
} else { Report OK "端口 $BackendPort" '空闲' }
if ($frontOwner.InUse) {
    if (Test-IsOwnRecordProcess $frontOwner $records['frontend']) {
        Report OK "端口 $FrontendPort" "本启动器记录的 frontend 正在监听（pid=$($frontOwner.Pid)）"
    } else {
        Report WARN "端口 $FrontendPort" (Format-PortOwner $frontOwner); $warnings++
    }
} else { Report OK "端口 $FrontendPort" '空闲' }

# 当前服务 health（若端口在监听则尝试请求，不依赖记录）
if ($backOwner.InUse) {
    try {
        $resp = Invoke-WebRequest -Uri "$expectedApi/api/health" -UseBasicParsing -TimeoutSec 4
        Report OK 'backend health' "HTTP $($resp.StatusCode) $($resp.Content.Trim())"
    } catch { Report WARN 'backend health' "端口占用但 health 请求失败：$($_.Exception.Message)"; $warnings++ }
} else { Report WARN 'backend health' '未运行（启动后可用）' ; $warnings++ }

if ($frontOwner.InUse) {
    try {
        $resp = Invoke-WebRequest -Uri "http://127.0.0.1:$FrontendPort" -UseBasicParsing -TimeoutSec 4
        $isDev = ($resp.Content -match 'next-dev') -or ($resp.Content -match 'nextjs-portal')
        if ($isDev) { Report FAIL 'frontend' '检测到 dev 资源/overlay，日用入口要求 production'; $problems++ }
        else { Report OK 'frontend' "HTTP $($resp.StatusCode) production 页面" }
    } catch { Report WARN 'frontend' "端口占用但页面请求失败：$($_.Exception.Message)"; $warnings++ }
} else { Report WARN 'frontend' '未运行（启动后可用）'; $warnings++ }

# OpenD 可达性（只测本地 TCP，不读账号）。M8.1：只有 moomoo 模式才需要 OpenD。
$openDNeeded = ($Mode -eq 'auto') -or ($Mode -eq 'moomoo')
if ($openDNeeded) {
    if (Test-OpenDReachable -HostName $OpenDHost -Port $OpenDPort) {
        Report OK 'OpenD' "$OpenDHost`:$OpenDPort 可达（是否具备行情/新闻权限由 PM 真实环境验收）"
    } elseif ($Mode -eq 'moomoo') {
        Report WARN 'OpenD' "UNAVAILABLE：$OpenDHost`:$OpenDPort 不可达（moomoo 模式会安全失败，不静默回退 mock）"; $warnings++
    } else {
        Report OK 'OpenD' "$OpenDHost`:$OpenDPort 不可达，但当前 auto 检查不阻塞；cloud/mock 模式不需要 OpenD（-Mode cloud 可跳过本项）"
    }
} else {
    Report OK 'OpenD' "当前模式 $Mode 不需要 OpenD（-Mode moomoo 才会检查，不自动探测切换）"
}

# 三个启动模式的 provider 映射（纯函数，不连接任何源、不读账号）
foreach ($m in @('mock', 'cloud', 'moomoo')) {
    $envMap = Get-ModeProviderEnvironment -Mode $m -OpenDHost $OpenDHost -OpenDPort $OpenDPort
    Report OK "模式 $m" "quote=$($envMap['MNR_QUOTE_PROVIDER']) news=$($envMap['MNR_NEWS_PROVIDER']) supplement=$($envMap['MNR_NEWS_SUPPLEMENT_PROVIDER']) flash=$($envMap['MNR_FLASH_NEWS_PROVIDER'])"
}

# cloud 凭证是否配置（只报告存在性，绝不打印任何值）
$credReport = Get-CloudCredentialReport -Root $root
$credMissing = @($credReport | Where-Object { -not $_.Present })
if ($credMissing.Count -eq 0) {
    Report OK 'cloud 凭证' 'Alpaca / Finnhub 变量均已配置（值不读取、不打印）'
} else {
    $names = ($credMissing | ForEach-Object { $_.Name }) -join ', '
    Report WARN 'cloud 凭证' "未配置：$names（cloud 模式仍可启动，页面会显示未配置数据源凭证，不回退 mock）"; $warnings++
}

# 特别提示：3000 属于其他应用
$other3000 = Get-PortOwnerInfo -Port 3000
if ($other3000.InUse) {
    Report OK '其他应用提示' "127.0.0.1:3000 被其他应用占用（$( $other3000.Name ) pid=$($other3000.Pid)）；本项目默认使用 3001，禁止误杀"
} else {
    Report OK '其他应用提示' '127.0.0.1:3000 当前空闲；本项目仍默认使用 3001'
}

Write-Output ""
Write-Output "doctor 结果：problems=$problems warnings=$warnings"
if ($problems -gt 0) { exit 1 }
exit 0
