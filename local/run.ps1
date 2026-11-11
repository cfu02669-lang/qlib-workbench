param([ValidateSet("check","backtest")][string]$Action = "check", [string]$Model = "lightgbm")
$ErrorActionPreference = "Stop"
$localPython = Join-Path $PSScriptRoot '..\.venv\Scripts\python.exe'
$localRunner = Join-Path $PSScriptRoot 'run.py'
& $localPython $localRunner $Action --model $Model
exit $LASTEXITCODE
