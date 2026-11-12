$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot
$env:PYTHONUTF8 = '1'
$env:PYTHONPATH = 'web;.'
$testPython = Join-Path $PSScriptRoot '..\.venv\Scripts\python.exe'
& $testPython -m unittest test_ml_cache test_ml_sequence test_market_backtest test_execution_safety test_ml_governance test_data_safety web.test_safety test_ml test_engineering test_job_manager test_code_strategy test_minute_backtest test_minute_source test_pit test_rsi_strategy strategies.test_dual_ma web.test_independent web.test_results web.test_settlement
if ($LASTEXITCODE -ne 0) { throw 'Python regression checks failed' }
foreach ($testScript in @('web/test_ml.cjs','web/test_ml_progress.cjs','web/test_engineering.cjs','web/test_subdatabase_workspaces.cjs','web/test_chart_interaction.cjs')) {
    & node $testScript
    if ($LASTEXITCODE -ne 0) { throw "Frontend checks failed: $testScript" }
}
& $testPython -m pip check
if ($LASTEXITCODE -ne 0) { throw 'Dependency checks failed' }
Write-Output 'All local workbench checks passed.'
