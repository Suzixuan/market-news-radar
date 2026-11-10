# stop-web.ps1 — 只停止本启动器创建且身份可核验的进程（幂等）
param(
    [int]$BackendPort = 8010,
    [int]$FrontendPort = 3001,
    [switch]$BackendOnly,
    [switch]$FrontendOnly
)

$ErrorActionPreference = 'Continue'
. (Join-Path $PSScriptRoot 'web-common.ps1')

if ($BackendOnly -and $FrontendOnly) {
    Write-Error "[stop] -BackendOnly 与 -FrontendOnly 不能同时使用"
    exit 1
}

$root = Get-ProjectRoot
$ok = $true

# 停止前先读出记录里的 pid：用于区分“本项目进程没停掉”（算失败）与
# “端口被非本项目进程占用”（只告警，绝不处理，也不算失败）。
$frontRecord = Read-JsonFile (Get-RecordPath 'frontend' $root)
$backRecord = Read-JsonFile (Get-RecordPath 'backend' $root)
$frontRecordPid = $null
$backRecordPid = $null
if ($null -ne $frontRecord) { $frontRecordPid = [int]$frontRecord.pid }
if ($null -ne $backRecord) { $backRecordPid = [int]$backRecord.pid }

# 先停 frontend，再停 backend
if (-not $BackendOnly) {
    if (-not (Stop-RecordedProcess -Name 'frontend' -Root $root)) { $ok = $false }
}
if (-not $FrontendOnly) {
    if (-not (Stop-RecordedProcess -Name 'backend' -Root $root)) { $ok = $false }
}

# 释放结果（只报告，不结束任何非本项目进程）
if (-not $BackendOnly) {
    $frontOwner = Get-PortOwnerInfo -Port $FrontendPort
    if ($frontOwner.InUse) {
        if ($null -ne $frontRecordPid -and $frontOwner.Pid -eq $frontRecordPid) {
            Write-Warning "[stop] frontend 端口仍被本项目记录进程占用：$(Format-PortOwner $frontOwner)"
            $ok = $false
        } else {
            Write-Warning "[stop] frontend 端口 $FrontendPort 被非本项目进程占用，未处理：$(Format-PortOwner $frontOwner)"
        }
    } else {
        Write-Output "[stop] frontend 端口 $FrontendPort 已释放"
    }
}
if (-not $FrontendOnly) {
    $backOwner = Get-PortOwnerInfo -Port $BackendPort
    if ($backOwner.InUse) {
        if ($null -ne $backRecordPid -and $backOwner.Pid -eq $backRecordPid) {
            Write-Warning "[stop] backend 端口仍被本项目记录进程占用：$(Format-PortOwner $backOwner)"
            $ok = $false
        } else {
            Write-Warning "[stop] backend 端口 $BackendPort 被非本项目进程占用，未处理：$(Format-PortOwner $backOwner)"
        }
    } else {
        Write-Output "[stop] backend 端口 $BackendPort 已释放"
    }
}

if ($ok) {
    Write-Output "[stop] 完成（重复执行安全）"
    exit 0
}
Write-Warning "[stop] 存在未完成项，请查看上面的告警"
exit 1
