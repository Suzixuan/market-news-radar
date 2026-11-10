# Market News Radar — Windows 桌面 Web 运行公共助手
# 被 build/start/stop/doctor 脚本 dot-source；只使用 Windows 原生 PowerShell。

function Get-ProjectRoot {
    return (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
}

function Get-RunDirPath {
    # 只计算 `.run` 路径，不创建目录（doctor 等只读检查不得因检查而改盘）
    param([string]$Root = (Get-ProjectRoot))
    return (Join-Path $Root '.run')
}

function Get-RunDir {
    param([string]$Root = (Get-ProjectRoot))
    $runDir = Get-RunDirPath $Root
    if (-not (Test-Path $runDir)) { New-Item -ItemType Directory -Path $runDir | Out-Null }
    return $runDir
}

function Get-LogDir {
    param([string]$Root = (Get-ProjectRoot))
    $logDir = Join-Path (Get-RunDir $Root) 'logs'
    if (-not (Test-Path $logDir)) { New-Item -ItemType Directory -Path $logDir | Out-Null }
    return $logDir
}

function Get-LogDirPath {
    # 只计算启动器日志目录（.run\logs），不创建
    param([string]$Root = (Get-ProjectRoot))
    return (Join-Path (Get-RunDirPath $Root) 'logs')
}

function Get-AppLogDirPath {
    # 后端应用日志目录（logs/，由 logging 配置写入；M6 三个轮转文件在这里）
    param([string]$Root = (Get-ProjectRoot))
    return (Join-Path $Root 'logs')
}

function Get-RecordPath {
    param([string]$Name, [string]$Root = (Get-ProjectRoot), [switch]$NoCreate)
    if ($NoCreate) { return (Join-Path (Get-RunDirPath $Root) "$Name.json") }
    return (Join-Path (Get-RunDir $Root) "$Name.json")
}

function Get-BuildMetaPath {
    param([string]$Root = (Get-ProjectRoot), [switch]$NoCreate)
    if ($NoCreate) { return (Join-Path (Get-RunDirPath $Root) 'frontend-build.json') }
    return (Join-Path (Get-RunDir $Root) 'frontend-build.json')
}

function Get-BackendDir { param([string]$Root = (Get-ProjectRoot)); return (Join-Path $Root 'backend') }
function Get-FrontendDir { param([string]$Root = (Get-ProjectRoot)); return (Join-Path $Root 'frontend') }
function Get-VenvPython { param([string]$Root = (Get-ProjectRoot)); return (Join-Path (Get-BackendDir $Root) '.venv\Scripts\python.exe') }
function Get-NodeExe {
    $cmd = Get-Command node -ErrorAction SilentlyContinue
    if ($null -eq $cmd) { return $null }
    return $cmd.Source
}
function Get-NpmCmd {
    $cmd = Get-Command npm.cmd -ErrorAction SilentlyContinue
    if ($null -eq $cmd) { return $null }
    return $cmd.Source
}

function Get-ModeProviderEnvironment {
    # 纯函数：模式 -> backend 环境变量（唯一映射来源，start/doctor/离线校验共用）。
    # - mock  ：quote/search/flash 全 mock，完全离线；
    # - cloud ：quote=finnhub，news=alpaca（主）+ finnhub（补充），flash=wallstreetcn；
    #           完全不检查 OpenD，缺凭证时 backend 仍可启动并如实报 credentials_missing；
    # - moomoo：quote/search 用真实 Moomoo，flash 用固定公开页 WallstreetCN。
    # 三个模式都显式写全 provider 变量，绝不留下“部分真实 + 部分 mock”的混合状态，
    # 也不做任何静默回退（真实源失败由 backend 如实报 unavailable/credentials_missing）。
    param(
        [Parameter(Mandatory = $true)][ValidateSet('mock', 'cloud', 'moomoo')][string]$Mode,
        [string]$OpenDHost = '127.0.0.1',
        [int]$OpenDPort = 11111
    )
    if ($Mode -eq 'moomoo') {
        return [ordered]@{
            MNR_PROVIDER_MODE       = 'moomoo'
            MNR_QUOTE_PROVIDER      = 'moomoo'
            MNR_NEWS_PROVIDER       = 'moomoo'
            MNR_NEWS_SUPPLEMENT_PROVIDER = 'disabled'
            MNR_FLASH_NEWS_PROVIDER = 'wallstreetcn'
            MNR_MOOMOO_HOST         = $OpenDHost
            MNR_MOOMOO_PORT         = "$OpenDPort"
        }
    }
    if ($Mode -eq 'cloud') {
        return [ordered]@{
            MNR_PROVIDER_MODE       = 'cloud'
            MNR_QUOTE_PROVIDER      = 'finnhub'
            MNR_NEWS_PROVIDER       = 'alpaca'
            MNR_NEWS_SUPPLEMENT_PROVIDER = 'finnhub'
            MNR_FLASH_NEWS_PROVIDER = 'wallstreetcn'
        }
    }
    return [ordered]@{
        MNR_PROVIDER_MODE       = 'mock'
        MNR_QUOTE_PROVIDER      = 'mock'
        MNR_NEWS_PROVIDER       = 'mock'
        MNR_NEWS_SUPPLEMENT_PROVIDER = 'disabled'
        MNR_FLASH_NEWS_PROVIDER = 'mock'
    }
}

function Get-DotEnvValuePresence {
    # 只读：判断某个变量名是否已在“进程环境变量”/backend\.env/-ExtraEnvFile 中赋值。
    # 只返回 @{ Present = $true/$false }，**绝不返回变量值本身**（避免密钥进入日志/回显）。
    param(
        [Parameter(Mandatory = $true)][string]$Name,
        [string]$DotEnvPath,
        [string]$ExtraEnvFile
    )
    if (-not [string]::IsNullOrWhiteSpace([System.Environment]::GetEnvironmentVariable($Name))) {
        return @{ Present = $true; Source = 'process' }
    }
    foreach ($candidate in @(
        @{ Path = $DotEnvPath; Label = 'backend/.env' },
        @{ Path = $ExtraEnvFile; Label = 'ExtraEnvFile' }
    )) {
        $path = $candidate.Path
        if ([string]::IsNullOrWhiteSpace($path)) { continue }
        if (-not (Test-Path $path)) { continue }
        foreach ($line in (Get-Content -Path $path -Encoding UTF8 -ErrorAction SilentlyContinue)) {
            $text = $line.Trim()
            if ($text.Length -eq 0 -or $text.StartsWith('#')) { continue }
            $idx = $text.IndexOf('=')
            if ($idx -le 0) { continue }
            $key = $text.Substring(0, $idx).Trim()
            if ($key -ne $Name) { continue }
            $value = $text.Substring($idx + 1).Trim().Trim('"').Trim("'")
            if (-not [string]::IsNullOrWhiteSpace($value)) {
                return @{ Present = $true; Source = $candidate.Label }
            }
            return @{ Present = $false; Source = $null }
        }
    }
    return @{ Present = $false; Source = $null }
}

function Get-CloudCredentialReport {
    # 只读：cloud 模式所需凭证的“是否已配置”报告（绝不返回任何值）。
    param(
        [string]$Root = (Get-ProjectRoot),
        [string]$ExtraEnvFile
    )
    $dotEnv = Join-Path (Get-BackendDir $Root) '.env'
    $items = @()
    foreach ($spec in @(
        @{ Name = 'MNR_ALPACA_API_KEY_ID'; Role = 'Alpaca News（主新闻源）' },
        @{ Name = 'MNR_ALPACA_API_SECRET_KEY'; Role = 'Alpaca News（主新闻源）' },
        @{ Name = 'MNR_FINNHUB_API_KEY'; Role = 'Finnhub News/Quote' }
    )) {
        $presence = Get-DotEnvValuePresence -Name $spec.Name -DotEnvPath $dotEnv -ExtraEnvFile $ExtraEnvFile
        $items += @{
            Name    = $spec.Name
            Role    = $spec.Role
            Present = $presence.Present
            Source  = $presence.Source
        }
    }
    return $items
}

function Get-PortOwnerInfo {
    param([int]$Port)
    $info = @{ Port = $Port; InUse = $false; Address = $null; Pid = $null; Name = $null; Path = $null; CommandLine = $null }
    $conn = Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue |
        Select-Object -First 1
    if ($null -eq $conn) { return $info }
    $info.InUse = $true
    $info.Address = "$($conn.LocalAddress)"
    $info.Pid = [int]$conn.OwningProcess
    $proc = Get-Process -Id $info.Pid -ErrorAction SilentlyContinue
    if ($null -ne $proc) {
        $info.Name = $proc.ProcessName
        $info.Path = $proc.Path
    }
    try {
        $cim = Get-CimInstance Win32_Process -Filter ("ProcessId=" + $info.Pid) -ErrorAction SilentlyContinue
        if ($null -ne $cim) { $info.CommandLine = $cim.CommandLine }
    } catch { }
    return $info
}

function Format-PortOwner {
    param($Info)
    if (-not $Info.InUse) { return "port $($Info.Port) 空闲" }
    $line = "port $($Info.Port) 被占用：address=$($Info.Address) pid=$($Info.Pid) name=$($Info.Name)"
    if ($Info.Path) { $line += " path=$($Info.Path)" }
    if ($Info.CommandLine) { $line += " cmd=$($Info.CommandLine)" }
    return $line
}

function Write-JsonFile {
    param([string]$Path, $Object)
    $Object | ConvertTo-Json -Depth 6 | Set-Content -Path $Path -Encoding UTF8
}

function Read-JsonFile {
    param([string]$Path)
    if (-not (Test-Path $Path)) { return $null }
    try { return (Get-Content -Path $Path -Raw -Encoding UTF8 | ConvertFrom-Json) } catch { return $null }
}

function New-ApiBase {
    param([int]$BackendPort)
    return "http://127.0.0.1:$BackendPort"
}

function New-CorsOriginsJson {
    param([int]$FrontendPort)
    $origins = @("http://127.0.0.1:$FrontendPort", "http://localhost:$FrontendPort")
    return ($origins | ConvertTo-Json -Compress)
}

function Test-OpenDReachable {
    param([string]$HostName = '127.0.0.1', [int]$Port = 11111, [int]$TimeoutMs = 1500)
    $client = New-Object System.Net.Sockets.TcpClient
    try {
        $async = $client.BeginConnect($HostName, $Port, $null, $null)
        if (-not $async.AsyncWaitHandle.WaitOne($TimeoutMs, $false)) { return $false }
        $client.EndConnect($async)
        return $true
    } catch {
        return $false
    } finally {
        $client.Close()
    }
}

function New-ProcessRecord {
    param(
        [string]$Name,
        [int]$ProcessId,
        [int]$Port,
        [string]$Url,
        [string]$ExpectedCommandPattern,
        [string]$Root = (Get-ProjectRoot)
    )
    $proc = $null
    $deadline = (Get-Date).AddSeconds(10)
    while ((Get-Date) -lt $deadline) {
        $proc = Get-Process -Id $ProcessId -ErrorAction SilentlyContinue
        if ($null -ne $proc) { break }
        Start-Sleep -Milliseconds 100
    }
    if ($null -eq $proc) { throw "进程 $ProcessId 未在预期时间内出现，无法写入运行记录" }
    $path = $null
    try { $path = $proc.Path } catch { }
    $startTime = $null
    try { $startTime = $proc.StartTime.ToString('o') } catch { }
    $cmd = $null
    try {
        $cim = Get-CimInstance Win32_Process -Filter ("ProcessId=" + $ProcessId) -ErrorAction SilentlyContinue
        if ($null -ne $cim) { $cmd = $cim.CommandLine }
    } catch { }
    $record = @{
        name                   = $Name
        pid                    = [int]$ProcessId
        startedAt              = (Get-Date).ToString('o')
        processStartTime       = $startTime
        exePath                = $path
        commandLine            = $cmd
        port                   = $Port
        url                    = $Url
        expectedCommandPattern = $ExpectedCommandPattern
        projectRoot            = $Root
    }
    Write-JsonFile -Path (Get-RecordPath $Name $Root) -Object $record
    return $record
}

function Test-ProcessDescendsFrom {
    # 判断 $ProcessId 是否为 $AncestorId 的后代（用于识别“监听端口的服务进程
    # 确实是本启动器用 bat 包裹起来的子进程”，而不是同端口的无关进程）。
    param([int]$ProcessId, [int]$AncestorId, [int]$MaxDepth = 8)
    $current = $ProcessId
    for ($i = 0; $i -lt $MaxDepth; $i++) {
        if ($current -eq $AncestorId) { return $true }
        $cim = Get-CimInstance Win32_Process -Filter ("ProcessId=" + $current) -ErrorAction SilentlyContinue
        if ($null -eq $cim) { return $false }
        $parent = [int]$cim.ParentProcessId
        if ($parent -eq $AncestorId) { return $true }
        if ($parent -eq 0 -or $parent -eq $current) { return $false }
        $current = $parent
    }
    return $false
}

function Test-ProcessRecordIdentity {
    param($Record)
    if ($null -eq $Record) { return @{ Match = $false; Reason = 'no-record' } }
    $proc = Get-Process -Id ([int]$Record.pid) -ErrorAction SilentlyContinue
    if ($null -eq $proc) { return @{ Match = $false; Reason = 'process-not-running' } }
    if ($Record.processStartTime) {
        $recordedStart = [datetime]::Parse($Record.processStartTime)
        $delta = [math]::Abs(($proc.StartTime - $recordedStart).TotalSeconds)
        if ($delta -gt 5) { return @{ Match = $false; Reason = 'start-time-mismatch' } }
    }
    $cmd = $null
    try {
        $cim = Get-CimInstance Win32_Process -Filter ("ProcessId=" + $proc.Id) -ErrorAction SilentlyContinue
        if ($null -ne $cim) { $cmd = $cim.CommandLine }
    } catch { }
    if ([string]::IsNullOrWhiteSpace($cmd)) { return @{ Match = $false; Reason = 'command-line-unavailable' } }
    if ($Record.commandLine -and ($cmd -ne $Record.commandLine)) {
        return @{ Match = $false; Reason = 'command-line-mismatch' }
    }
    if ($Record.expectedCommandPattern -and ($cmd -notmatch $Record.expectedCommandPattern)) {
        return @{ Match = $false; Reason = 'pattern-mismatch' }
    }
    return @{ Match = $true; Reason = 'ok' }
}

function Stop-RecordedProcess {
    param([string]$Name, [string]$Root = (Get-ProjectRoot), [switch]$Quiet)
    $path = Get-RecordPath $Name $Root
    if (-not (Test-Path $path)) {
        if (-not $Quiet) { Write-Output "[stop] $Name：无运行记录（已停止或未启动）" }
        return $true
    }
    $record = Read-JsonFile $path
    $identity = Test-ProcessRecordIdentity $record
    if (-not $identity.Match) {
        if ($identity.Reason -eq 'process-not-running') {
            Remove-Item $path -Force -ErrorAction SilentlyContinue
            if (-not $Quiet) { Write-Output "[stop] $Name：记录已过期（进程不存在），仅清理本项目运行记录" }
            return $true
        }
        # 身份不匹配：绝不结束该进程，只清理本项目运行记录并告警
        Write-Warning "[stop] $Name：运行记录与进程身份不匹配（$($identity.Reason)），拒绝结束 pid=$($record.pid)；仅清理记录。"
        Remove-Item $path -Force -ErrorAction SilentlyContinue
        return $false
    }
    $kill = Stop-ProcessTree -ProcessId ([int]$record.pid)
    if (-not $kill.Ok) {
        Write-Warning "[stop] $Name：无法结束 pid=$($record.pid)：$($kill.Message)"
        return $false
    }
    $deadline = (Get-Date).AddSeconds(10)
    while ((Get-Date) -lt $deadline) {
        if ($null -eq (Get-Process -Id ([int]$record.pid) -ErrorAction SilentlyContinue)) { break }
        Start-Sleep -Milliseconds 300
    }
    if ($null -ne (Get-Process -Id ([int]$record.pid) -ErrorAction SilentlyContinue)) {
        Write-Warning "[stop] $Name：pid=$($record.pid) 仍未退出"
        return $false
    }
    Remove-Item $path -Force -ErrorAction SilentlyContinue
    if (-not $Quiet) { Write-Output "[stop] $Name：已停止 pid=$($record.pid)（端口 $($record.port)）" }
    return $true
}

function ConvertTo-CommandLineArgument {
    param([string]$Value)
    if ($Value -match '[\s"]') { return '"' + ($Value -replace '"', '\"') + '"' }
    return $Value
}

function ConvertTo-BatchPath {
    # 批处理位于 .run 下；把路径改写成相对 %~dp0 的形式，使批处理内容保持纯 ASCII，
    # 不受项目路径中的中文与 cmd 代码页影响。
    param([string]$Path, [string]$BaseDir)
    if ([string]::IsNullOrWhiteSpace($Path)) { return $Path }
    $full = [System.IO.Path]::GetFullPath($Path)
    $base = [System.IO.Path]::GetFullPath($BaseDir)
    if (-not $base.EndsWith('\')) { $base = $base + '\' }
    if ($full.StartsWith($base, [System.StringComparison]::OrdinalIgnoreCase)) {
        return '%~dp0' + $full.Substring($base.Length)
    }
    try {
        $baseUri = New-Object System.Uri($base)
        $fullUri = New-Object System.Uri($full)
        if ($baseUri.Scheme -eq $fullUri.Scheme -and $baseUri.Host -eq $fullUri.Host) {
            $rel = [System.Uri]::UnescapeDataString($baseUri.MakeRelativeUri($fullUri).ToString()) -replace '/', '\'
            return '%~dp0' + $rel
        }
    } catch { }
    return $full
}

function New-LaunchBatchFile {
    # 生成启动批处理：显式设置环境变量并重定向 stdout/stderr。
    # 为什么需要批处理：WMI 创建进程时不继承调用方环境变量，而把 env 直接写进命令行
    # 又要面对 cmd 的多层引号转义；写成批处理既精确又便于人工核对。
    param(
        [string]$Path,
        [string]$WorkingDirectory,
        [hashtable]$Environment = @{},
        [string]$FilePath,
        [string[]]$Arguments = @(),
        [string]$StdOutPath,
        [string]$StdErrPath
    )
    $baseDir = Split-Path -Parent ([System.IO.Path]::GetFullPath($Path))
    $lines = @('@echo off', 'chcp 65001 >nul')
    if ($WorkingDirectory) {
        $lines += ('cd /d "' + (ConvertTo-BatchPath -Path $WorkingDirectory -BaseDir $baseDir) + '"')
    }
    foreach ($key in ($Environment.Keys | Sort-Object)) {
        $lines += ('set "' + $key + '=' + [string]$Environment[$key] + '"')
    }
    $cmd = '"' + (ConvertTo-BatchPath -Path $FilePath -BaseDir $baseDir) + '"'
    foreach ($arg in $Arguments) {
        $value = $arg
        if ([System.IO.Path]::IsPathRooted($arg)) {
            $value = ConvertTo-BatchPath -Path $arg -BaseDir $baseDir
            $cmd = $cmd + ' "' + $value + '"'
            continue
        }
        $cmd = $cmd + ' ' + (ConvertTo-CommandLineArgument $value)
    }
    if ($StdOutPath) { $cmd = $cmd + ' > "' + (ConvertTo-BatchPath -Path $StdOutPath -BaseDir $baseDir) + '"' }
    if ($StdErrPath) { $cmd = $cmd + ' 2> "' + (ConvertTo-BatchPath -Path $StdErrPath -BaseDir $baseDir) + '"' }
    $lines += $cmd
    $text = ($lines -join "`r`n") + "`r`n"
    # 数据库等路径可含中文；先切换 cmd 代码页，再按无 BOM 的 UTF-8 写入。
    [System.IO.File]::WriteAllText($Path, $text, (New-Object System.Text.UTF8Encoding($false)))
    return $Path
}

function Start-DetachedCommand {
    # 通过 WMI 创建进程：新进程由 WMI 服务创建，完全不继承当前 PowerShell 的标准句柄，
    # 也不会成为它的子进程。因此无论调用方的标准输出是否被重定向/管道捕获，脚本都能
    # 立即返回，后台服务在脚本退出后继续正常运行。
    # ShowWindow=0：隐藏窗口启动，绝不弹出 CMD 控制台窗口。
    param(
        [string]$CommandLine,
        [string]$WorkingDirectory,
        [switch]$Visible
    )
    $startup = $null
    if (-not $Visible) {
        try {
            $startup = New-CimInstance -ClassName Win32_ProcessStartup -Namespace root/cimv2 -ClientOnly `
                -Property @{ ShowWindow = [uint16]0 } -ErrorAction Stop
        } catch {
            $startup = $null
        }
    }
    $createArgs = @{ CommandLine = $CommandLine }
    if ($WorkingDirectory) { $createArgs['CurrentDirectory'] = $WorkingDirectory }
    if ($null -ne $startup) { $createArgs['ProcessStartupInformation'] = $startup }
    $result = Invoke-CimMethod -ClassName Win32_Process -MethodName Create -Arguments $createArgs
    if ($null -eq $result) { throw "无法创建进程（WMI 无返回）：$CommandLine" }
    if ($result.ReturnValue -ne 0) {
        throw "WMI Win32_Process.Create 失败（ReturnValue=$($result.ReturnValue)）：$CommandLine"
    }
    return [int]$result.ProcessId
}

function Stop-ProcessTree {
    # 结束记录中的进程及其子进程（启动用 cmd 包裹，服务进程是它的子进程）。
    param([int]$ProcessId)
    $output = & taskkill.exe /PID $ProcessId /T /F 2>&1
    $code = $LASTEXITCODE
    if ($code -eq 0) { return @{ Ok = $true; Message = ($output -join '; ') } }
    # taskkill 失败时回退为单进程结束（例如进程已退出或 taskkill 不可用）
    try {
        Stop-Process -Id $ProcessId -Force -ErrorAction Stop
        return @{ Ok = $true; Message = 'taskkill 失败，已回退 Stop-Process' }
    } catch {
        return @{ Ok = $false; Message = (($output -join '; ') + ' | ' + $_.Exception.Message) }
    }
}

function Wait-HttpOk {
    param([string]$Url, [int]$TimeoutSeconds = 60)
    $deadline = (Get-Date).AddSeconds($TimeoutSeconds)
    while ((Get-Date) -lt $deadline) {
        try {
            $resp = Invoke-WebRequest -Uri $Url -TimeoutSec 3 -UseBasicParsing
            if ($resp.StatusCode -eq 200) { return $true }
        } catch { }
        Start-Sleep -Milliseconds 500
    }
    return $false
}

function Get-FileTail {
    param([string]$Path, [int]$Lines = 20)
    if (-not (Test-Path $Path)) { return '' }
    return ((Get-Content -Path $Path -Tail $Lines -ErrorAction SilentlyContinue) -join "`n")
}
