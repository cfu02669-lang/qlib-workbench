$ErrorActionPreference = 'Stop'
$mlPython = Join-Path $PSScriptRoot '..\.venv\Scripts\python.exe'
& $mlPython -m pip install xgboost==3.2.0 catboost==1.2.10
if ($LASTEXITCODE -ne 0) { throw 'Tree model dependencies failed' }
& $mlPython -m pip install 'torch==2.15.0+cpu' --index-url https://download.pytorch.org/whl/cpu
if ($LASTEXITCODE -ne 0) { throw 'CPU PyTorch installation failed' }
& $mlPython -m pip check
if ($LASTEXITCODE -ne 0) { throw 'Dependency consistency check failed' }
