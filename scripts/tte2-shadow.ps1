param(
    [ValidateSet('Start','Stop','Status')][string]$Action='Status',
    [switch]$Enable,
    [switch]$Resume,
    [string]$RunRoot,
    [string]$Python,
    [string]$MarketDb,
    [string]$StateDb
)
$ErrorActionPreference='Stop'
$repoRoot=(Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '..')).Path
$originalRepo=Join-Path (Split-Path -Parent $repoRoot) 'market-news-radar'
if (-not $RunRoot) {$RunRoot=Join-Path $repoRoot '.run\tte2-continuous-shadow-r1'}
if (-not $Python) {$Python=Join-Path $originalRepo 'backend\.venv\Scripts\python.exe'}
if (-not (Test-Path -LiteralPath $Python -PathType Leaf)) {throw 'Project Python missing; pass -Python explicitly.'}
$arguments=@((Join-Path $PSScriptRoot 'run-tte2-continuous-shadow.py'),$Action.ToLower(),'--run-root',$RunRoot)
if ($Action -eq 'Start') {
    if (-not $MarketDb) {$MarketDb=Join-Path $originalRepo '.run\tg4-new-pc-20261001\market.db'}
    if (-not $StateDb) {$StateDb=Join-Path $originalRepo '.run\tg4-new-pc-20261001\state.sqlite'}
    $arguments+=@('--market-db',$MarketDb,'--state-db',$StateDb)
    if ($Enable) {$arguments+='--enable'}
    if ($Resume) {$arguments+='--resume'}
}
& $Python -X utf8 @arguments
exit $LASTEXITCODE
