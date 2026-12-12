param([ValidateSet("check","backtest")][string]$Action = "check", [string]$Model = "lightgbm")
$env:PYTHONPATH = $null
$env:PYTHONNOUSERSITE = '1'
$ErrorActionPreference = "Stop"
$localPython = Join-Path $PSScriptRoot '..\.venv-repaired\Scripts\python.exe'
$localRunner = Join-Path $PSScriptRoot 'run.py'
& $localPython $localRunner $Action --model $Model
exit $LASTEXITCODE
