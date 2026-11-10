# soak-web.ps1 — M6 全离线 Mock 持续运行验证（只允许 -Mode mock）
#
# 用途：用可重复的方式验证桌面 production 入口能长期稳定运行：
#   - 全程 Mock provider：不连接 OpenD、WallstreetCN 或任何公网；
#   - 使用 .run/soak/<run-id>/market.db 临时数据库，不触碰默认 data/market.db；
#   - 每个采样周期检查 health、production 页面、runtime-status 契约与边界、行情行数、provider 映射；
#   - 运行中至少两次 backend-only 停止/重启（frontend 保持、断开可观察、恢复后 uptime 重置）；
#   - 结束时对临时 SQLite 执行 PRAGMA quick_check，必须为 ok；
#   - 无论成功失败都清理本工具创建的进程/记录并验证端口释放。
#
# 采样节拍（M6 返修 1）：按“计划绝对时刻”单调调度——第 i 次采样固定在
# startedAt + i × SampleSeconds（i = 1..floor(时长/间隔)），等待用 Start-Sleep -Milliseconds
# 补足到该时刻；重启周期占用的槽位显式计入 skipped_slots，绝不无等待地补采样。
param(
    [ValidateSet('mock')][string]$Mode = 'mock',
    [int]$DurationMinutes = 30,
    [int]$SampleSeconds = 10,
    [int]$BackendPort = 8010,
    [int]$FrontendPort = 3001,
    [int]$Restarts = 2,
    [int]$ReadyTimeoutSeconds = 90,
    [string]$DatabasePath,
    [string]$RunId,
    [switch]$ValidateOnly,
    [switch]$ScheduleCheck,
    [switch]$SelfTest
)

$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'web-common.ps1')

$root = Get-ProjectRoot
$soakRoot = Join-Path (Get-RunDirPath $root) 'soak'

# ---------- 参数校验（确定性、可自测） ----------
$paramErrors = @()
if ($DurationMinutes -lt 1 -or $DurationMinutes -gt 1440) {
    $paramErrors += "-DurationMinutes 必须在 1..1440（收到 $DurationMinutes）"
}
if ($SampleSeconds -lt 2 -or $SampleSeconds -gt 600) {
    $paramErrors += "-SampleSeconds 必须在 2..600（过小采样会污染证据；收到 $SampleSeconds）"
}
if ($SampleSeconds -gt ($DurationMinutes * 60)) {
    $paramErrors += "-SampleSeconds 大于总时长，无法采样"
}
if ($BackendPort -lt 1024 -or $BackendPort -gt 65535) { $paramErrors += "-BackendPort 非法（$BackendPort）" }
if ($FrontendPort -lt 1024 -or $FrontendPort -gt 65535) { $paramErrors += "-FrontendPort 非法（$FrontendPort）" }
if ($BackendPort -eq $FrontendPort) { $paramErrors += "-BackendPort 与 -FrontendPort 不能相同" }
if ($Restarts -lt 2) { $paramErrors += "-Restarts 至少为 2（任务要求至少两次断开/恢复；收到 $Restarts）" }

$dbFull = $null
if ($DatabasePath) {
    $dbFull = [System.IO.Path]::GetFullPath($DatabasePath)
    $allowRoot = [System.IO.Path]::GetFullPath($soakRoot)
    if (-not $allowRoot.EndsWith('\')) { $allowRoot = $allowRoot + '\' }
    if (-not $dbFull.StartsWith($allowRoot, [System.StringComparison]::OrdinalIgnoreCase)) {
        $paramErrors += "-DatabasePath 必须位于 $soakRoot 内（收到 $dbFull）"
    }
}

# ---------- 自测：验证参数拒绝逻辑本身可确定复现 ----------
if ($SelfTest) {
    $selfFail = @()
    $scriptPath = $PSCommandPath
    function Invoke-ChildScript {
        # 子进程 stderr 会被 PowerShell 视为错误流；显式降级 EAP，避免“参数被拒绝”
        # 这类预期失败把父脚本变成终止错误。
        param([string[]]$ChildArgs)
        $previous = $ErrorActionPreference
        $ErrorActionPreference = 'Continue'
        try {
            $out = & powershell.exe -NoProfile -ExecutionPolicy Bypass -File $scriptPath @ChildArgs 2>&1
            $code = $LASTEXITCODE
        } finally {
            $ErrorActionPreference = $previous
        }
        return @{ Code = $code; Output = ($out -join ' ') }
    }
    $outsideDb = Join-Path ([System.IO.Path]::GetTempPath()) 'mnr-soak-outside.db'
    $cases = @(
        @{ Name = 'moomoo 模式被拒绝'; Args = @('-Mode', 'moomoo') },
        @{ Name = '负时长被拒绝'; Args = @('-DurationMinutes', '-5') },
        @{ Name = '零时长被拒绝'; Args = @('-DurationMinutes', '0') },
        @{ Name = '过小采样间隔被拒绝'; Args = @('-SampleSeconds', '1') },
        @{ Name = '项目外数据库路径被拒绝'; Args = @('-DatabasePath', $outsideDb) },
        @{ Name = '重启次数不足被拒绝'; Args = @('-Restarts', '0') }
    )
    foreach ($case in $cases) {
        $childArgs = @($case.Args) + @('-ValidateOnly')
        $result = Invoke-ChildScript -ChildArgs $childArgs
        if ($result.Code -eq 0) { $selfFail += "$($case.Name)：期望非零退出，实际 0" }
        else { Write-Output ("[selftest] OK  " + $case.Name + " -> exit " + $result.Code) }
    }
    $okResult = Invoke-ChildScript -ChildArgs @('-DurationMinutes', '1', '-SampleSeconds', '5', '-ValidateOnly')
    if ($okResult.Code -ne 0) { $selfFail += "合法参数组合应通过校验，实际 exit $($okResult.Code)" }
    else { Write-Output '[selftest] OK  合法参数组合通过校验 -> exit 0' }

    # 节拍自测：1 分钟 / 5 秒必须恰好 12 次采样（正是 PM 复现“计划 12 实际 17”的用例）
    Write-Output '[selftest] 运行采样节拍检查：-ScheduleCheck -DurationMinutes 1 -SampleSeconds 5（计划 12 次）'
    $scheduleResult = Invoke-ChildScript -ChildArgs @('-ScheduleCheck', '-DurationMinutes', '1', '-SampleSeconds', '5')
    if ($scheduleResult.Code -ne 0) {
        $selfFail += "采样节拍检查失败：$($scheduleResult.Output)"
    } else {
        Write-Output ("[selftest] OK  采样节拍检查 -> " + $scheduleResult.Output)
    }

    if ($selfFail.Count -gt 0) {
        foreach ($f in $selfFail) { Write-Output "[selftest][FAIL] $f" }
        exit 1
    }
    Write-Output 'SOAK-SELFTEST: PASS'
    exit 0
}

if ($paramErrors.Count -gt 0) {
    foreach ($e in $paramErrors) { Write-Output "[soak][参数错误] $e" }
    exit 2
}

# ---------- 采样节拍检查（无需服务/网络，短时可复现） ----------
if ($ScheduleCheck) {
    $checkStarted = Get-Date
    $requestedSeconds = [double]($DurationMinutes * 60)
    $plannedTotal = [int][math]::Floor($requestedSeconds / $SampleSeconds)
    $deadline = $checkStarted.AddSeconds($requestedSeconds)
    $slot = 0
    $count = 0
    $minGap = [double]::MaxValue
    $maxGap = 0.0
    $lastAt = $null
    Write-Output "[schedule] 开始：计划 $plannedTotal 次采样，间隔 ${SampleSeconds}s，请求时长 ${DurationMinutes}m"
    while ($true) {
        $slot++
        $target = $checkStarted.AddSeconds($slot * $SampleSeconds)
        if ($target -gt $deadline) { break }
        $waitMs = [int][math]::Round(($target - (Get-Date)).TotalMilliseconds)
        if ($waitMs -gt 0) { Start-Sleep -Milliseconds $waitMs }
        $nowAt = Get-Date
        if ($null -ne $lastAt) {
            $gap = ($nowAt - $lastAt).TotalSeconds
            if ($gap -lt $minGap) { $minGap = $gap }
            if ($gap -gt $maxGap) { $maxGap = $gap }
        }
        $lastAt = $nowAt
        $count++
    }
    $remainingMs = [int][math]::Round(($deadline - (Get-Date)).TotalMilliseconds)
    if ($remainingMs -gt 0) { Start-Sleep -Milliseconds $remainingMs }
    $elapsed = ((Get-Date) - $checkStarted).TotalSeconds
    $problems = @()
    if ($count -ne $plannedTotal) { $problems += "采样次数 $count != 计划 $plannedTotal" }
    if ($count -gt $plannedTotal) { $problems += "过采样（$count > $plannedTotal）" }
    if ($elapsed -lt ($requestedSeconds - 1)) { $problems += "真实经过 $([math]::Round($elapsed,1))s 少于请求 ${requestedSeconds}s" }
    if ($minGap -ne [double]::MaxValue -and $minGap -lt ($SampleSeconds * 0.5)) {
        $problems += "最短采样间隔 $([math]::Round($minGap,2))s 过小（疑似忙循环）"
    }
    Write-Output ("[schedule] 结果：count=$count planned=$plannedTotal elapsed=$([math]::Round($elapsed,1))s minGap=$([math]::Round($minGap,2))s maxGap=$([math]::Round($maxGap,2))s")
    if ($problems.Count -gt 0) {
        foreach ($p in $problems) { Write-Output "[schedule][FAIL] $p" }
        exit 1
    }
    Write-Output "SCHEDULE-CHECK: PASS（$count/$plannedTotal 次，无末段忙循环）"
    exit 0
}

if ($ValidateOnly) {
    Write-Output "[soak] 参数校验通过：Mode=$Mode DurationMinutes=$DurationMinutes SampleSeconds=$SampleSeconds backend=$BackendPort frontend=$FrontendPort restart=$Restarts"
    exit 0
}

# ---------- 运行目录 / 临时数据库 ----------
if (-not $RunId) { $RunId = Get-Date -Format 'yyyyMMdd-HHmmss' }
if ($RunId -notmatch '^[0-9A-Za-z._-]{1,64}$') {
    Write-Output "[soak][参数错误] -RunId 只允许字母数字与 . _ -（收到 $RunId）"
    exit 2
}
$runDir = Join-Path $soakRoot $RunId
if (-not (Test-Path $runDir)) { New-Item -ItemType Directory -Path $runDir -Force | Out-Null }
if (-not $dbFull) { $dbFull = Join-Path $runDir 'market.db' }
$samplesPath = Join-Path $runDir 'samples.jsonl'
$restartsPath = Join-Path $runDir 'restarts.jsonl'
$logPath = Join-Path $runDir 'soak.log'
$summaryPath = Join-Path $runDir 'summary.json'
$backendUrl = "http://127.0.0.1:$BackendPort"
$frontendUrl = "http://127.0.0.1:$FrontendPort"
$python = Get-VenvPython $root

$script:failures = @()
$script:logLines = @()
$script:restartCount = 0

function Add-TextLine {
    # 追加 UTF-8（无 BOM）文本行，供 jsonl/log 证据使用
    param([string]$Path, [string]$Text)
    $full = [System.IO.Path]::GetFullPath($Path)
    $dir = Split-Path -Parent $full
    if ($dir -and -not (Test-Path $dir)) { New-Item -ItemType Directory -Path $dir -Force | Out-Null }
    [System.IO.File]::AppendAllText($full, $Text + "`r`n", (New-Object System.Text.UTF8Encoding($false)))
}

function Write-Soak {
    param([string]$Message)
    $line = "[{0}] {1}" -f (Get-Date -Format 'yyyy-MM-dd HH:mm:ss'), $Message
    Write-Output $line
    $script:logLines += $line
    Add-TextLine -Path $logPath -Text $line
}

function Add-Failure {
    param([string]$Message)
    $script:failures += $Message
    Write-Soak "FAIL $Message"
}

function Get-JsonBody {
    param([string]$Url, [int]$TimeoutSec = 10)
    $resp = Invoke-WebRequest -Uri $Url -UseBasicParsing -TimeoutSec $TimeoutSec
    $text = [System.Text.Encoding]::UTF8.GetString($resp.RawContentStream.ToArray())
    return @{ Status = [int]$resp.StatusCode; Body = ($text | ConvertFrom-Json); Raw = $text }
}

function Test-HttpOk {
    param([string]$Url, [int]$TimeoutSec = 10)
    try {
        $resp = Invoke-WebRequest -Uri $Url -UseBasicParsing -TimeoutSec $TimeoutSec
        return ($resp.StatusCode -eq 200)
    } catch {
        return $false
    }
}

function Test-IsoOrNull {
    param($Value, [string]$Field, [string]$Where)
    if ($null -eq $Value) { return $true }
    $text = "$Value"
    if ([string]::IsNullOrWhiteSpace($text)) { return $true }
    try { $parsed = [datetime]::Parse($text, [System.Globalization.CultureInfo]::InvariantCulture) } catch {
        Add-Failure "$Where 的 $Field 不是可解析时间：$text"
        return $false
    }
    if (-not $text.EndsWith('+00:00') -and -not $text.EndsWith('Z')) {
        Add-Failure "$Where 的 $Field 不是 UTC ISO-8601：$text"
        return $false
    }
    return $true
}

function Invoke-MnrScript {
    # 子进程调用 start/stop，避免其 exit 终止 soak 自身；stderr 显式降级为普通输出。
    param([string]$ScriptName, [string[]]$ScriptArgs)
    $path = Join-Path $PSScriptRoot $ScriptName
    $previous = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        $out = & powershell.exe -NoProfile -ExecutionPolicy Bypass -File $path @ScriptArgs 2>&1
        $code = $LASTEXITCODE
    } finally {
        $ErrorActionPreference = $previous
    }
    return @{ Code = $code; Output = @($out) }
}

# 预检：端口必须为空（绝不结束占用者）
foreach ($port in @($BackendPort, $FrontendPort)) {
    $owner = Get-PortOwnerInfo -Port $port
    if ($owner.InUse) {
        Write-Output "[soak][FAIL] 端口 $port 已被占用，拒绝启动：$(Format-PortOwner $owner)"
        exit 2
    }
}

$startedAt = Get-Date
$requestedSeconds = [double]($DurationMinutes * 60)
$deadline = $startedAt.AddSeconds($requestedSeconds)
$totalSamples = [int][math]::Floor($requestedSeconds / $SampleSeconds)
# 重启按“已过时间”调度（而不是采样序号）：即使某轮采样变慢或被主机挂起，
# 只要时间到了就会执行重启，不会静默跳过。
$restartPlan = @()
for ($i = 1; $i -le $Restarts; $i++) {
    $restartPlan += [double]($DurationMinutes * 60 * $i / ($Restarts + 1))
}
$restartPlan = @($restartPlan | Sort-Object)
$restartPoints = @($restartPlan | ForEach-Object { [int][math]::Round($_ / $SampleSeconds) })

Write-Soak "SOAK START runId=$RunId mode=$Mode duration=${DurationMinutes}m sample=${SampleSeconds}s backend=$backendUrl frontend=$frontendUrl db=$dbFull"
Write-Soak "计划采样数=$totalSamples 重启时刻（秒）=$($restartPlan -join ',') 重启点（采样序号）=$($restartPoints -join ',')"

$sampleCount = 0
$restartCount = 0
$maxQueue = 0
$maxOverflow = 0
$maxDropped = 0
$maxQuoteRows = 0
$maxWorkingSetMb = 0
$uptimeEpochBase = 0.0
$previousDropped = 0
$maxSampleGapSeconds = 0.0
$minSampleGapSeconds = [double]::MaxValue
$skippedSlots = 0
$lastSampleAt = $null
# 采样间隔异常阈值：正常为 SampleSeconds；重启周期会有一次明显变长，留固定 60s 预算
$restartBudgetSeconds = 60.0
$gapLimitSeconds = ($SampleSeconds * 2.0) + $restartBudgetSeconds
# 重启实际耗时（秒）累计；跳过槽位的上界由“实测重建耗时 + 15s 容差”换算，不写死比例
$restartSecondsTotal = 0.0
$allowedSkippedSlots = 0  # 循环结束后按实测值计算

# ---------- 启动（首次由 soak 创建，身份可核验） ----------
$startResult = Invoke-MnrScript -ScriptName 'start-web.ps1' -ScriptArgs @(
    '-Mode', 'mock', '-BackendPort', "$BackendPort", '-FrontendPort', "$FrontendPort",
    '-DatabasePath', $dbFull, '-ReadyTimeoutSeconds', "$ReadyTimeoutSeconds"
)
if ($startResult.Code -ne 0) {
    Write-Soak ($startResult.Output -join "`n")
    Add-Failure "首次启动失败（exit=$($startResult.Code)）"
}

function Get-BackendWorkingSetMb {
    $recordPath = Get-RecordPath 'backend' $root -NoCreate
    if (-not (Test-Path $recordPath)) { return 0 }
    $record = Read-JsonFile $recordPath
    if ($null -eq $record) { return 0 }
    $children = Get-CimInstance Win32_Process -Filter ("ParentProcessId=" + [int]$record.pid) -ErrorAction SilentlyContinue
    $mb = 0
    foreach ($child in $children) {
        $proc = Get-Process -Id $child.ProcessId -ErrorAction SilentlyContinue
        if ($null -ne $proc -and $proc.WorkingSet64 -gt $mb) { $mb = $proc.WorkingSet64 }
    }
    return [math]::Round($mb / 1MB, 1)
}

function Invoke-RestartCycle {
    param([int]$Index, [int]$AfterSample)
    $cycleStarted = Get-Date
    Write-Soak "RESTART $Index 开始（backend-only 停止/重启）"
    $stop = Invoke-MnrScript -ScriptName 'stop-web.ps1' -ScriptArgs @('-BackendPort', "$BackendPort", '-FrontendPort', "$FrontendPort", '-BackendOnly')
    if ($stop.Code -ne 0) { Add-Failure "restart $Index：stop-web.ps1 -BackendOnly exit=$($stop.Code)" }

    $downDeadline = (Get-Date).AddSeconds(15)
    while ((Get-Date) -lt $downDeadline) {
        if (-not (Test-HttpOk "$backendUrl/api/health" 3)) { break }
        Start-Sleep -Milliseconds 300
    }
    $backendDown = -not (Test-HttpOk "$backendUrl/api/health" 3)
    $frontendAlive = Test-HttpOk $frontendUrl 10
    if (-not $backendDown) { Add-Failure "restart $Index：backend 停止后仍可访问 health" }
    if (-not $frontendAlive) { Add-Failure "restart $Index：backend 停止期间 frontend 不可用（应保持）" }
    $frontendOwner = Get-PortOwnerInfo -Port $FrontendPort
    if (-not $frontendOwner.InUse) { Add-Failure "restart $Index：frontend 端口 $FrontendPort 未监听" }

    $start = Invoke-MnrScript -ScriptName 'start-web.ps1' -ScriptArgs @(
        '-Mode', 'mock', '-BackendPort', "$BackendPort", '-FrontendPort', "$FrontendPort",
        '-DatabasePath', $dbFull, '-BackendOnly', '-ReadyTimeoutSeconds', "$ReadyTimeoutSeconds"
    )
    if ($start.Code -ne 0) {
        Write-Soak ($start.Output -join "`n")
        Add-Failure "restart $Index：backend 重启失败（exit=$($start.Code)）"
    }

    $recovered = $false
    $recoverDeadline = (Get-Date).AddSeconds($ReadyTimeoutSeconds)
    $runtimeAfter = $null
    while ((Get-Date) -lt $recoverDeadline) {
        try {
            $runtimeAfter = (Get-JsonBody "$backendUrl/api/runtime-status" 5).Body
            $recovered = $true
            break
        } catch { Start-Sleep -Milliseconds 500 }
    }
    if (-not $recovered) {
        Add-Failure "restart $Index：重启后 runtime-status 未恢复"
    } else {
        $provider = "$($runtimeAfter.quote.provider)"
        if ($provider -ne 'mock') { Add-Failure "restart $Index：恢复后 quote provider=$provider，应为 mock" }
        $state = "$($runtimeAfter.quote.state)"
        if ($state -ne 'connected') { Add-Failure "restart $Index：恢复后 quote state=$state，应为 connected" }
        $uptime = [double]$runtimeAfter.uptime_seconds
        if ($uptime -gt ($ReadyTimeoutSeconds + 30)) {
            Add-Failure "restart $Index：恢复后 uptime=$uptime 未重置（疑似复用旧进程）"
        }
        $script:uptimeEpochBase = $uptime
    }

    $entry = @{
        index          = $Index
        after_sample   = $AfterSample
        at_utc         = (Get-Date).ToUniversalTime().ToString('o')
        backend_down   = $backendDown
        frontend_alive = $frontendAlive
        recovered      = $recovered
        stop_exit      = $stop.Code
        start_exit     = $start.Code
        frontend_owner = "$($frontendOwner.Pid)"
    } | ConvertTo-Json -Compress
    Add-TextLine -Path $restartsPath -Text $entry
    $script:restartCount += 1
    $script:restartSecondsTotal += ((Get-Date) - $cycleStarted).TotalSeconds
    Write-Soak ("RESTART $Index 完成：backend_down=$backendDown frontend_alive=$frontendAlive recovered=$recovered" +
        " 耗时=$([math]::Round(((Get-Date) - $cycleStarted).TotalSeconds,1))s")
}

try {
    if ($script:failures.Count -eq 0) {
        # 按计划绝对时刻调度：第 i 次采样固定在 startedAt + i × SampleSeconds。
        # 等待用 Start-Sleep -Milliseconds 补足到该时刻；绝不无等待补采样（末段忙循环）。
        $slot = 0
        while ($true) {
            $slot++
            $target = $startedAt.AddSeconds($slot * $SampleSeconds)
            if ($target -gt $deadline) { break }

            # 到期重启（按绝对时间；即使采样被拖慢也不静默跳过计划中的断开-恢复）
            while ($script:restartCount -lt $restartPlan.Count -and
                   (((Get-Date) - $startedAt).TotalSeconds -ge $restartPlan[$script:restartCount])) {
                Invoke-RestartCycle -Index ($script:restartCount + 1) -AfterSample $sampleCount
            }

            # 若重启周期已经越过本槽位（明显晚于计划时刻），显式跳过并计入 skipped_slots
            $lateBy = ((Get-Date) - $target).TotalSeconds
            if ($lateBy -gt ($SampleSeconds * 0.5)) {
                $skippedSlots++
                Write-Soak "SKIP slot $slot（计划 $($target.ToString('HH:mm:ss'))，重启占用后已晚 $([math]::Round($lateBy,1))s）"
                continue
            }

            $waitMs = [int][math]::Round(($target - (Get-Date)).TotalMilliseconds)
            if ($waitMs -gt 0) { Start-Sleep -Milliseconds $waitMs }
            $sampleCount++

            $nowAt = Get-Date
            if ($null -ne $lastSampleAt) {
                $gap = ($nowAt - $lastSampleAt).TotalSeconds
                if ($gap -gt $maxSampleGapSeconds) { $maxSampleGapSeconds = $gap }
                if ($gap -lt $minSampleGapSeconds) { $minSampleGapSeconds = $gap }
            }
            $lastSampleAt = $nowAt

            $sample = [ordered]@{
                index                = $sampleCount
                at_utc               = (Get-Date).ToUniversalTime().ToString('o')
                health_ok            = $false
                frontend_ok          = $false
                frontend_production  = $false
                runtime_ok           = $false
                quote_provider       = $null
                quote_state          = $null
                search_provider      = $null
                search_state         = $null
                flash_provider       = $null
                uptime_seconds       = $null
                queue_size           = $null
                queue_capacity       = $null
                overflow_count       = $null
                dropped_messages     = $null
                connected_clients    = $null
                quote_rows           = $null
                last_received_at_utc = $null
                backend_working_mb   = (Get-BackendWorkingSetMb)
            }

            # 1) backend health
            try {
                $health = Get-JsonBody "$backendUrl/api/health" 8
                $sample.health_ok = ($health.Status -eq 200 -and "$($health.Body.status)" -eq 'ok')
            } catch { Add-Failure "sample $sampleCount：health 请求失败：$($_.Exception.Message)" }

            # 2) frontend production 页面
            try {
                $page = Invoke-WebRequest -Uri $frontendUrl -UseBasicParsing -TimeoutSec 10
                $sample.frontend_ok = ($page.StatusCode -eq 200)
                $isDev = ($page.Content -match 'next-dev') -or ($page.Content -match 'nextjs-portal')
                $sample.frontend_production = (-not $isDev) -and ($page.Content -match '_next/static')
                if (-not $sample.frontend_production) { Add-Failure "sample $sampleCount：frontend 不是 production 产物" }
            } catch { Add-Failure "sample $sampleCount：frontend 请求失败：$($_.Exception.Message)" }

            # 3) runtime-status 契约与边界
            try {
                $runtime = Get-JsonBody "$backendUrl/api/runtime-status" 8
                $body = $runtime.Body
                $sample.runtime_ok = ($runtime.Status -eq 200)
                $sample.quote_provider = "$($body.quote.provider)"
                $sample.quote_state = "$($body.quote.state)"
                $sample.search_provider = "$($body.news.provider_statuses.search.provider)"
                $sample.search_state = "$($body.news.provider_statuses.search.state)"
                $sample.flash_provider = "$($body.news.provider_statuses.flash.provider)"
                $sample.uptime_seconds = [double]$body.uptime_seconds
                $sample.queue_size = [int]$body.news.queue_size
                $sample.queue_capacity = [int]$body.news.queue_capacity
                $sample.overflow_count = [int]$body.news.overflow_count
                $sample.dropped_messages = [int]$body.websocket.dropped_messages
                $sample.connected_clients = [int]$body.websocket.connected_clients
                $sample.last_received_at_utc = $body.quote.last_received_at_utc

                if ([double]$body.uptime_seconds -lt 0) { Add-Failure "sample $sampleCount：uptime 为负" }
                if ([int]$body.news.queue_size -lt 0 -or [int]$body.news.queue_size -gt [int]$body.news.queue_capacity) {
                    Add-Failure "sample $sampleCount：queue_size 越界（$($body.news.queue_size)/$($body.news.queue_capacity)）"
                }
                if ([int]$body.news.queue_capacity -le 0) { Add-Failure "sample $sampleCount：queue_capacity 非法" }
                if ([int]$body.websocket.connected_clients -lt 0) { Add-Failure "sample $sampleCount：connected_clients 为负" }
                if ([int]$body.websocket.dropped_messages -lt $previousDropped) {
                    Add-Failure "sample $sampleCount：dropped_messages 回退（$previousDropped -> $($body.websocket.dropped_messages)）"
                }
                $previousDropped = [int]$body.websocket.dropped_messages
                if ($sample.quote_provider -ne 'mock') { Add-Failure "sample $sampleCount：quote provider=$($sample.quote_provider)，mock 模式必须为 mock" }
                if ($sample.search_provider -ne 'mock') { Add-Failure "sample $sampleCount：search provider=$($sample.search_provider)，mock 模式必须为 mock" }
                if ($sample.flash_provider -ne 'mock_flash') { Add-Failure "sample $sampleCount：flash provider=$($sample.flash_provider)，mock 模式必须为 mock_flash" }
                if ($sample.quote_state -ne 'connected') { Add-Failure "sample $sampleCount：quote state=$($sample.quote_state)，应为 connected" }
                $null = Test-IsoOrNull $body.generated_at_utc 'generated_at_utc' "sample $sampleCount"
                $null = Test-IsoOrNull $body.quote.last_received_at_utc 'quote.last_received_at_utc' "sample $sampleCount"
                $null = Test-IsoOrNull $body.news.last_investigation_started_at_utc 'news.last_investigation_started_at_utc' "sample $sampleCount"
                $null = Test-IsoOrNull $body.news.last_investigation_finished_at_utc 'news.last_investigation_finished_at_utc' "sample $sampleCount"
                $null = Test-IsoOrNull $body.news.last_usable_news_at_utc 'news.last_usable_news_at_utc' "sample $sampleCount"
                $raw = $runtime.Raw
                foreach ($forbidden in @('C:\Users', 'last_price', 'token', 'password')) {
                    if ($raw -match [regex]::Escape($forbidden)) { Add-Failure "sample $sampleCount：runtime-status 泄露敏感/越界字段（$forbidden）" }
                }
                if ($script:uptimeEpochBase -gt 0 -and [double]$body.uptime_seconds -lt ($script:uptimeEpochBase - 5)) {
                    Add-Failure "sample $sampleCount：uptime 异常回退（$($body.uptime_seconds) < $script:uptimeEpochBase）"
                }
            } catch { Add-Failure "sample $sampleCount：runtime-status 请求失败：$($_.Exception.Message)" }

            # 4) 行情行数（mock 应覆盖完整 watchlist）
            try {
                $quotes = Get-JsonBody "$backendUrl/api/quotes" 8
                $rows = @($quotes.Body.quotes)
                $sample.quote_rows = $rows.Count
                if ($rows.Count -lt 1) { Add-Failure "sample $sampleCount：/api/quotes 返回 0 行" }
                foreach ($row in $rows) {
                    if (-not $row.available) { Add-Failure "sample $sampleCount：$($row.symbol) 行情不可用（mock 模式不应发生）" }
                    elseif ("$($row.quote.provider)" -ne 'mock') { Add-Failure "sample $sampleCount：$($row.symbol) provider=$($row.quote.provider)" }
                }
            } catch { Add-Failure "sample $sampleCount：/api/quotes 请求失败：$($_.Exception.Message)" }

            if ($sample.queue_size -gt $maxQueue) { $maxQueue = [int]$sample.queue_size }
            if ($sample.overflow_count -gt $maxOverflow) { $maxOverflow = [int]$sample.overflow_count }
            if ($sample.dropped_messages -gt $maxDropped) { $maxDropped = [int]$sample.dropped_messages }
            if ($sample.quote_rows -gt $maxQuoteRows) { $maxQuoteRows = [int]$sample.quote_rows }
            if ($sample.backend_working_mb -gt $maxWorkingSetMb) { $maxWorkingSetMb = [double]$sample.backend_working_mb }

            Add-TextLine -Path $samplesPath -Text ($sample | ConvertTo-Json -Compress)
            if (($sampleCount % 12) -eq 1) {
                Write-Soak "sample $sampleCount/$totalSamples slot=$slot uptime=$($sample.uptime_seconds)s queue=$($sample.queue_size)/$($sample.queue_capacity) dropped=$($sample.dropped_messages) quotes=$($sample.quote_rows)"
            }
        }

        # 收尾：保证真实经过时长不少于请求时长（等待不计入采样）
        $tailMs = [int][math]::Round(($deadline - (Get-Date)).TotalMilliseconds)
        if ($tailMs -gt 0) { Start-Sleep -Milliseconds $tailMs }
    }

    $actualElapsedSeconds = ((Get-Date) - $startedAt).TotalSeconds
    # 跳过槽位的上界：由实测重启耗时 + 15s 容差换算（可解释、可核对，不写死比例）
    $allowedSkippedSlots = [int][math]::Ceiling(($restartSecondsTotal + 15.0) / $SampleSeconds)

    # ---------- 计划完成度校验（挂起/中断/错误节拍必须显式失败，绝不静默 PASS） ----------
    if ($script:failures.Count -eq 0) {
        if ($script:restartCount -lt $Restarts) {
            Add-Failure "实际重启数 $($script:restartCount) 少于计划 $Restarts（运行被中断/挂起？）"
        }
        if ($sampleCount -gt $totalSamples) {
            Add-Failure "过采样：实际 $sampleCount 次多于计划 $totalSamples 次（采样节拍错误）"
        }
        if ($skippedSlots -gt $allowedSkippedSlots) {
            Add-Failure "跳过的采样槽位 $skippedSlots 超过上界 $allowedSkippedSlots（按实测重启耗时 $([math]::Round($restartSecondsTotal,1))s + 15s 容差换算）"
        }
        $expectedSamples = $totalSamples - $skippedSlots
        if ($sampleCount -lt $expectedSamples) {
            Add-Failure "采样数不足：实际 $sampleCount，期望 $expectedSamples（计划 $totalSamples - 重启跳过 $skippedSlots）"
        }
        if ($actualElapsedSeconds -lt ($requestedSeconds - 1)) {
            Add-Failure "真实经过 $([math]::Round($actualElapsedSeconds,1))s 少于请求 $([math]::Round($requestedSeconds,0))s"
        }
        if ($maxSampleGapSeconds -gt $gapLimitSeconds) {
            Add-Failure "采样间隔异常：最大 $([math]::Round($maxSampleGapSeconds,1))s 超过上界 $([math]::Round($gapLimitSeconds,1))s（疑似主机挂起）"
        }
        if ($minSampleGapSeconds -ne [double]::MaxValue -and $minSampleGapSeconds -lt ($SampleSeconds * 0.5)) {
            Add-Failure "最短采样间隔 $([math]::Round($minSampleGapSeconds,2))s 过小（疑似忙循环）"
        }
        Write-Soak ("完成度：samples=$sampleCount/$totalSamples（重启跳过 $skippedSlots，上界 $allowedSkippedSlots）" +
            " restarts=$($script:restartCount)/$Restarts elapsed=$([math]::Round($actualElapsedSeconds,1))s/$([math]::Round($requestedSeconds,0))s" +
            " minGap=$([math]::Round($minSampleGapSeconds,2))s maxGap=$([math]::Round($maxSampleGapSeconds,1))s（上界 $([math]::Round($gapLimitSeconds,1))s）")
    }
} finally {
    # ---------- 清理（无论成败）：只结束本工具创建且可核验身份的进程 ----------
    Write-Soak 'CLEANUP 开始：停止本项目 backend/frontend 并验证端口释放'
    $stopAll = Invoke-MnrScript -ScriptName 'stop-web.ps1' -ScriptArgs @('-BackendPort', "$BackendPort", '-FrontendPort', "$FrontendPort")
    if ($stopAll.Code -ne 0) { Add-Failure "清理：stop-web.ps1 exit=$($stopAll.Code)" }
    Start-Sleep -Seconds 2
    $portsReleased = $true
    foreach ($port in @($BackendPort, $FrontendPort)) {
        $owner = Get-PortOwnerInfo -Port $port
        if ($owner.InUse) {
            $portsReleased = $false
            Add-Failure "清理：端口 $port 仍被占用：$(Format-PortOwner $owner)"
        }
    }
    $recordsLeft = @()
    foreach ($name in @('backend', 'frontend')) {
        if (Test-Path (Get-RecordPath $name $root -NoCreate)) { $recordsLeft += $name }
    }
    if ($recordsLeft.Count -gt 0) { Add-Failure "清理：运行记录未清除（$($recordsLeft -join ',')）" }
    Write-Soak "CLEANUP 完成：ports_released=$portsReleased records_left=$($recordsLeft -join ',')"
}

# ---------- SQLite quick_check ----------
$quickCheck = 'not-run'
if (Test-Path $dbFull) {
    $code = "import sqlite3,sys;con=sqlite3.connect(sys.argv[1]);print(con.execute('PRAGMA quick_check').fetchone()[0]);con.close()"
    $previousEap = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        $out = & $python -c $code $dbFull 2>&1
    } finally {
        $ErrorActionPreference = $previousEap
    }
    $quickCheck = ($out -join ' ').Trim()
} else {
    Add-Failure "临时数据库不存在：$dbFull"
}
if ($quickCheck -ne 'ok') { Add-Failure "PRAGMA quick_check=$quickCheck，应为 ok" }

$finishedAt = Get-Date
$status = if ($script:failures.Count -eq 0) { 'PASS' } else { 'FAIL' }
$minGapValue = if ($minSampleGapSeconds -eq [double]::MaxValue) { $null } else { [math]::Round($minSampleGapSeconds, 2) }
$summary = [ordered]@{
    status                        = $status
    run_id                        = $RunId
    mode                          = $Mode
    started_at_local              = $startedAt.ToString('yyyy-MM-dd HH:mm:ss')
    finished_at_local             = $finishedAt.ToString('yyyy-MM-dd HH:mm:ss')
    requested_duration_minutes    = $DurationMinutes
    requested_duration_seconds    = $requestedSeconds
    actual_elapsed_seconds        = [math]::Round($actualElapsedSeconds, 1)
    actual_elapsed_minutes        = [math]::Round($actualElapsedSeconds / 60.0, 2)
    sample_seconds                = $SampleSeconds
    samples                       = $sampleCount
    planned_samples               = $totalSamples
    skipped_slots                 = $skippedSlots
    allowed_skipped_slots         = $allowedSkippedSlots
    restart_seconds_total         = [math]::Round($restartSecondsTotal, 1)
    restarts                      = $restartCount
    planned_restarts              = $restartPlan.Count
    max_queue_size                = $maxQueue
    max_overflow_count            = $maxOverflow
    max_dropped_messages          = $maxDropped
    max_quote_rows                = $maxQuoteRows
    max_backend_working_mb        = $maxWorkingSetMb
    min_sample_gap_seconds        = $minGapValue
    max_sample_gap_seconds        = [math]::Round($maxSampleGapSeconds, 1)
    max_sample_gap_limit_seconds  = [math]::Round($gapLimitSeconds, 1)
    quick_check                   = $quickCheck
    ports_released                = $portsReleased
    database_path                 = $dbFull
    samples_file                  = $samplesPath
    restarts_file                 = $restartsPath
    log_file                      = $logPath
    failures                      = @($script:failures)
}
($summary | ConvertTo-Json -Depth 4) | Set-Content -Path $summaryPath -Encoding UTF8

Write-Output ''
Write-Output "===== SOAK $status ====="
Write-Output "runId=$RunId mode=$Mode 起止：$($summary.started_at_local) -> $($summary.finished_at_local)"
Write-Output "请求时长=$($summary.requested_duration_minutes) 分钟（$([math]::Round($requestedSeconds,0))s），真实经过=$($summary.actual_elapsed_seconds)s（$($summary.actual_elapsed_minutes) 分钟），采样间隔=${SampleSeconds}s"
Write-Output "采样数=$sampleCount/$totalSamples（重启跳过槽位=$skippedSlots，上界=$allowedSkippedSlots） 重启数=$restartCount/$($restartPlan.Count)"
Write-Output "采样间隔：min=$($summary.min_sample_gap_seconds)s max=$($summary.max_sample_gap_seconds)s（上界 $($summary.max_sample_gap_limit_seconds)s）"
Write-Output "max queue=$maxQueue overflow=$maxOverflow dropped=$maxDropped quotes=$maxQuoteRows backendWorkingSet=${maxWorkingSetMb}MB（观察值）"
Write-Output "quick_check=$quickCheck ports_released=$portsReleased db=$dbFull"
Write-Output "证据：$summaryPath / $samplesPath / $restartsPath / $logPath"
if ($script:failures.Count -gt 0) {
    Write-Output "失败项（$($script:failures.Count)）："
    foreach ($f in $script:failures) { Write-Output "  - $f" }
    exit 1
}
exit 0
