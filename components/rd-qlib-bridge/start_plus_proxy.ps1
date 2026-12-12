$ErrorActionPreference = 'Stop'
$venv = Join-Path $PSScriptRoot '.venv-plus-proxy'
$launcher = Join-Path $venv 'Scripts/litellm.exe'
$authDir = Join-Path $PSScriptRoot 'runs/.plus-auth'
$envFile = Join-Path $PSScriptRoot 'agent.plus.env'

if (-not (Test-Path -LiteralPath $launcher)) { throw 'LiteLLM Proxy is not installed in .venv-plus-proxy' }
$authPath = Join-Path $authDir 'auth.json'
if (-not (Test-Path -LiteralPath $authPath)) { throw 'Complete the LiteLLM ChatGPT device login first' }
$authState = Get-Content -LiteralPath $authPath -Raw | ConvertFrom-Json
if (-not ($authState.access_token -or $authState.refresh_token)) { throw 'Complete the LiteLLM ChatGPT device login first' }
$keyLine = Get-Content -LiteralPath $envFile | Where-Object { $_.StartsWith('OPENAI_API_KEY=') } | Select-Object -First 1
if (-not $keyLine) { throw 'OPENAI_API_KEY is missing from agent.plus.env' }
$key = $keyLine.Substring('OPENAI_API_KEY='.Length)

$modelsUri = 'http://127.0.0.1:4000/v1/models'
$headers = @{ Authorization = "Bearer $key" }
if (Get-NetTCPConnection -LocalPort 4000 -State Listen -ErrorAction SilentlyContinue) {
    $models = Invoke-RestMethod -Uri $modelsUri -Headers $headers -TimeoutSec 5
    if ($models.data.id -notcontains 'gpt-6.2-astra') { throw 'Port 4000 is in use by a different model gateway' }
    Write-Output 'Plus proxy is already listening on http://127.0.0.1:4000'
    return
}

$previousKey = $env:LITELLM_MASTER_KEY
$previousAuthDir = $env:CHATGPT_TOKEN_DIR
try {
    $env:LITELLM_MASTER_KEY = $key
    $env:CHATGPT_TOKEN_DIR = $authDir
    $proxy = Start-Process -FilePath $launcher -WorkingDirectory $PSScriptRoot -ArgumentList @(
        '--config', 'plus-proxy.yaml', '--host', '127.0.0.1', '--port', '4000'
    ) -WindowStyle Hidden -PassThru -RedirectStandardOutput (Join-Path $venv 'proxy.out.log') `
        -RedirectStandardError (Join-Path $venv 'proxy.err.log')
} finally {
    $env:LITELLM_MASTER_KEY = $previousKey
    $env:CHATGPT_TOKEN_DIR = $previousAuthDir
}

for ($attempt = 0; $attempt -lt 25; $attempt++) {
    $proxy.Refresh()
    if ($proxy.HasExited) { throw 'LiteLLM Proxy exited. Check .venv-plus-proxy/proxy.err.log' }
    try {
        $models = Invoke-RestMethod -Uri $modelsUri -Headers $headers -TimeoutSec 2
        if ($models.data.id -contains 'gpt-6.2-astra') {
            Write-Output 'Plus proxy is listening on http://127.0.0.1:4000'
            return
        }
    } catch {
        Start-Sleep -Seconds 1
    }
}
throw 'LiteLLM Proxy did not advertise gpt-6.2-astra. Check .venv-plus-proxy/proxy.err.log'
