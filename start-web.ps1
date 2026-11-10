param([int]$Port = 8765)
$ErrorActionPreference = 'Stop'
$env:PYTHONUTF8 = '1'
& "$PSScriptRoot\.venv\Scripts\python.exe" "$PSScriptRoot\local\web\server.py" --port $Port
exit $LASTEXITCODE
