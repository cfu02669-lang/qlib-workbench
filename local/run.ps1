param([ValidateSet("check","backtest")][string]$Action = "check")
$ErrorActionPreference = "Stop"
& "$PSScriptRoot\..\.venv\Scripts\python.exe" "$PSScriptRootun.py" $Action
exit $LASTEXITCODE
