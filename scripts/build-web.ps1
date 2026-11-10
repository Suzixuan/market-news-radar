# build-web.ps1 — Windows production 构建（明确注入 API base）
param(
    [int]$BackendPort = 8010,
    [int]$FrontendPort = 3001
)

$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'web-common.ps1')

$root = Get-ProjectRoot
$backendDir = Get-BackendDir $root
$frontendDir = Get-FrontendDir $root
$python = Get-VenvPython $root
$npm = Get-NpmCmd

Write-Output "[build] 项目根：$root"
Write-Output "[build] API base（构建期注入）：$(New-ApiBase $BackendPort)"
Write-Output "[build] 前端访问 origin：http://127.0.0.1:$FrontendPort"

if (-not (Test-Path $python)) {
    Write-Error "[build] 缺少 backend\.venv\Scripts\python.exe；请先在 backend 执行： python -m venv .venv"
    exit 1
}
if ($null -eq $npm) { Write-Error "[build] 未找到 npm.cmd"; exit 1 }
if (-not (Test-Path (Join-Path $frontendDir 'node_modules\next\package.json'))) {
    Write-Error "[build] 缺少 frontend\node_modules；请先执行： cd frontend; npm.cmd ci --ignore-scripts"
    exit 1
}

$env:NEXT_PUBLIC_API_BASE_URL = (New-ApiBase $BackendPort)
$env:NEXT_TELEMETRY_DISABLED = '1'

Push-Location $frontendDir
try {
    & $npm run build
    $code = $LASTEXITCODE
} finally {
    Pop-Location
}
if ($code -ne 0) {
    Write-Error "[build] next build 失败（exit=$code）"
    exit $code
}

$buildIdPath = Join-Path $frontendDir '.next\BUILD_ID'
if (-not (Test-Path $buildIdPath)) {
    Write-Error "[build] 未找到 .next\BUILD_ID，production 构建不完整"
    exit 1
}

$meta = @{
    apiBase     = (New-ApiBase $BackendPort)
    backendPort = $BackendPort
    frontendPort = $FrontendPort
    builtAt     = (Get-Date).ToString('o')
    buildId     = (Get-Content $buildIdPath -Raw).Trim()
}
Write-JsonFile -Path (Get-BuildMetaPath $root) -Object $meta
Write-Output "[build] 完成：buildId=$($meta.buildId) 元数据=$((Get-BuildMetaPath $root))"
exit 0
