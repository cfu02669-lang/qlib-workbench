param([int]$Port = 8765)
$env:PYTHONPATH = $null
$env:PYTHONNOUSERSITE = '1'
$ErrorActionPreference = 'Stop'
$env:PYTHONUTF8 = '1'
$python = "$PSScriptRoot\.venv-repaired\Scripts\python.exe"
& $python "$PSScriptRoot\local\runtime_identity.py" --require-checkout
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
& $python "$PSScriptRoot\local\research_cli.py" serve --port $Port
exit $LASTEXITCODE
