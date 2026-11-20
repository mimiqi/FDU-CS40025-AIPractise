# Keep this launcher ASCII-only for Windows PowerShell 5.1 without a UTF-8 BOM.
param(
    [ValidateSet('inspect', 'offline', 'smoke', 'run', 'round1', 'round2', 'round3', 'round3-smoke', 'round4', 'round5', 'round5-compare', 'round5-audit', 'round5-replay', 'round6', 'round7', 'combine-rounds', 'pdf-grid-audit', 'pdf-row-audit', 'review-prepare', 'review-score', 'stage-review', 'scope-review', 'structure-check', 'structure-source-recover', 'image-ocr-prepare', 'image-grid-audit', 'year-cell-audit', 'cell-source-audit', 'literal-source-audit', 'schedule-source-audit', 'calculation-source-audit', 'material-cell-audit', 'disagreement-audit', 'answer-scope-audit', 'answer-consistency-audit', 'source-review-audit', 'ranking-source-audit', 'submission-format-trial', 'validate', 'test')]
    [string]$Action = 'offline',
    [Parameter(ValueFromRemainingArguments = $true)]
    [string[]]$ExtraArgs
)

$ErrorActionPreference = 'Stop'
$pjPython = Join-Path $PSScriptRoot '.venv/Scripts/python.exe'
if (-not (Test-Path -LiteralPath $pjPython)) {
    throw 'Missing .venv/Scripts/python.exe. Follow README.md to create the venv and install dependencies.'
}
$pjOriginalEncoding = $env:PYTHONIOENCODING
try {
    $env:PYTHONIOENCODING = 'utf-8'
    & $pjPython (Join-Path $PSScriptRoot 'manage.py') $Action @ExtraArgs
    $pjResultCode = $LASTEXITCODE
} finally {
    $env:PYTHONIOENCODING = $pjOriginalEncoding
}
exit $pjResultCode
