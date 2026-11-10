param(
    [Parameter(Mandatory=$true)][string]$AnalysisPath,
    [string]$ContextPath,
    [string]$EvidenceIndexPath,
    [string]$ReviewScopePath,
    [int]$SavedStoryCount=0,
    [string]$OutputDirectory=(Join-Path $PSScriptRoot '.run\local-reading')
)
$ErrorActionPreference='Stop'
$taskPython=Join-Path (Split-Path $PSScriptRoot -Parent) 'market-news-radar\backend\.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $taskPython)) { throw 'Existing project Python runtime not found.' }
$oldPythonPath=$env:PYTHONPATH
try {
    $env:PYTHONPATH=Join-Path $PSScriptRoot 'backend'
    $taskArgs=@('-m','app.catchup','--render-analysis',(Resolve-Path -LiteralPath $AnalysisPath).Path,'--workspace',$OutputDirectory)
    if ($ContextPath) { $taskArgs+=@('--archived-context',(Resolve-Path -LiteralPath $ContextPath).Path) }
    if ($EvidenceIndexPath) { $taskArgs+=@('--evidence-index',(Resolve-Path -LiteralPath $EvidenceIndexPath).Path) }
    if ($ReviewScopePath) { $taskArgs+=@('--review-scope',(Resolve-Path -LiteralPath $ReviewScopePath).Path) }
    if ($SavedStoryCount -gt 0) { $taskArgs+=@('--saved-story-count',[string]$SavedStoryCount) }
    & $taskPython @taskArgs
    if ($LASTEXITCODE -ne 0) { throw 'Local digest rendering failed; existing production services were not changed.' }
} finally {
    $env:PYTHONPATH=$oldPythonPath
}
