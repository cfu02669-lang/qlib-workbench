$env:PYTHONPATH = $null
$env:PYTHONNOUSERSITE = '1'
$ErrorActionPreference = 'Stop'
$env:PYTHONUTF8 = '1'
$python = Join-Path $PSScriptRoot '..\.venv-repaired\Scripts\python.exe'
& $python (Join-Path $PSScriptRoot 'check.py') @args
exit $LASTEXITCODE
