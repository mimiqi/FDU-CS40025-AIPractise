# Keep this launcher ASCII-only for Windows PowerShell 5.1 without a UTF-8 BOM.
param(
    [ValidateSet('inspect', 'offline', 'smoke', 'run', 'round1', 'round2', 'validate', 'test')]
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
