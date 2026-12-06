param(
    [string]$DataRoot = '',
    [string]$Version = '2026.50.5',
    [int]$Threads = 0   # llama.cpp CPU threads; 0 = llama.cpp default. Leave cores free when a GPU node shares this PC.
)
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot '_paths.ps1')
$DataRoot = Resolve-LemonMeshDataRoot $DataRoot
$projectRoot = Split-Path -Parent $PSScriptRoot
$configPath = Join-Path $projectRoot 'config.local.toml'
$runtime = Join-Path $DataRoot "runtime\lemonade-$Version\lemonade-embeddable-$Version-windows-x64\lemond.exe"
$logDir = Join-Path $projectRoot ('artifacts\stack-' + (Get-Date -Format 'yyyyMMdd-HHmmss-fff'))
$python = (Get-Command python -ErrorAction Stop).Source
if (-not (Test-Path -LiteralPath $runtime)) { throw "Missing installed runtime: $runtime" }
if (-not (Test-Path -LiteralPath $configPath)) { throw 'Create config.local.toml from config.lemonade.toml first' }
if (-not (Get-ChildItem (Join-Path $DataRoot 'models') -Recurse -Filter 'Qwen3-0.6B-Q4_0.gguf')) {
    throw 'Install Qwen3-0.6B Q4_0 first; this launcher does not download models'
}

function Get-LocalHealth([string]$Uri) {
    $headers = @{}
    if ($Uri.StartsWith('http://127.0.0.1:8081/') -and $env:LEMONMESH_API_KEY) {
        $headers['Authorization'] = 'Bearer ' + $env:LEMONMESH_API_KEY
    }
    try { return Invoke-RestMethod $Uri -Headers $headers -TimeoutSec 2 } catch { return $null }
}
function Wait-LocalHealth([string]$Uri, $Process) {
    $deadline = (Get-Date).AddSeconds(60)
    do {
        if ($Process -and $Process.HasExited) { throw "Process exited; inspect $logDir" }
        $result = Get-LocalHealth $Uri
        if ($result) { return $result }
        Start-Sleep -Milliseconds 250
    } while ((Get-Date) -lt $deadline)
    throw "Readiness timeout: $Uri; inspect $logDir"
}

$startedLemonade = $null
$startedGateway = $null
$previousHfHome = $env:HF_HOME
Push-Location $projectRoot
try {
    # This launcher deliberately targets the documented single-PC setup.
    & $python -c "import sys; from lemonmesh.gateway import load_nodes; n=load_nodes(sys.argv[1]); assert any(x.base_url=='http://127.0.0.1:13305/v1' and 'Qwen3-0.6B-GGUF' in x.models and x.api_key_env is None for x in n), 'config.local.toml needs the local CPU node (http://127.0.0.1:13305/v1, Qwen3-0.6B-GGUF)'" $configPath
    if ($LASTEXITCODE -ne 0) { throw 'Unsupported local configuration' }
    New-Item -ItemType Directory -Force -Path $logDir | Out-Null
    $health = Get-LocalHealth 'http://127.0.0.1:13305/v1/health'
    if (-not $health) {
        & $python -c "import sys; from lemonmesh.hardware import memory_snapshot; m=memory_snapshot(); sys.exit(0 if m and m['available_bytes'] >= 1024**3 else 1)"
        if ($LASTEXITCODE -ne 0) { throw 'At least 1 GiB available RAM is required to start Lemonade' }
        Sync-LemonadeModelsDir $DataRoot
        $env:HF_HOME = Join-Path $DataRoot 'cache\huggingface'
        $startedLemonade = Start-Process -FilePath $runtime -ArgumentList @(
            ('"' + (Join-Path $DataRoot 'cache') + '"'), ('"' + (Join-Path $DataRoot 'config') + '"'),
            '--host', '127.0.0.1', '--port', '13305', '--no-broadcast') -WindowStyle Hidden -PassThru `
            -RedirectStandardOutput (Join-Path $logDir 'lemonade.stdout.log') `
            -RedirectStandardError (Join-Path $logDir 'lemonade.stderr.log')
        $health = Wait-LocalHealth 'http://127.0.0.1:13305/v1/health' $startedLemonade
    }
    if (-not $health.version -or $health.status -ne 'ok') { throw 'Unexpected service on Lemonade port' }
    if ($health.all_models_loaded | Where-Object { $_.is_busy -or $_.is_streaming }) { throw 'Lemonade is busy; retry after active requests finish' }
    $loaded = @($health.all_models_loaded | Where-Object { $_.model_name -eq 'Qwen3-0.6B-GGUF' -and $_.backend_health -eq 'ready' })
    if ($loaded.Count -eq 0) {
        if (@($health.all_models_loaded).Count -gt 0) { throw 'Another model is loaded; launcher will not replace it' }
        Invoke-RestMethod 'http://127.0.0.1:13305/v1/load' -Method Post -ContentType 'application/json' `
            -Body (@{ model_name = 'Qwen3-0.6B-GGUF'; llamacpp_backend = 'cpu'; ctx_size = 1024
                      llamacpp_args = ('--parallel 1' + $(if ($Threads -gt 0) { " --threads $Threads" } else { '' })) } | ConvertTo-Json) `
            -TimeoutSec 120 | Out-Null
    }
    $health = Get-LocalHealth 'http://127.0.0.1:13305/v1/health'
    if (-not ($health.all_models_loaded | Where-Object { $_.model_name -eq 'Qwen3-0.6B-GGUF' -and $_.backend_health -eq 'ready' })) {
        throw 'Model readiness could not be verified'
    }
    $gateway = Get-LocalHealth 'http://127.0.0.1:8081/health'
    if (-not $gateway) {
        $startedGateway = Start-Process -FilePath $python -ArgumentList @('-m', 'lemonmesh', 'serve', '--config',
            ('"' + $configPath + '"'), '--port', '8081') -WorkingDirectory $projectRoot -WindowStyle Hidden -PassThru `
            -RedirectStandardOutput (Join-Path $logDir 'gateway.stdout.log') `
            -RedirectStandardError (Join-Path $logDir 'gateway.stderr.log')
        $gateway = Wait-LocalHealth 'http://127.0.0.1:8081/health' $startedGateway
    }
    if ($gateway.service -ne 'lemonmesh') { throw 'Unexpected service on gateway port' }
    $status = Get-LocalHealth 'http://127.0.0.1:8081/mesh/status'
    $local = @($status.nodes | Where-Object { $_.healthy -and ('Qwen3-0.6B-GGUF' -in $_.ready_models) })
    if ($local.Count -eq 0) { throw 'Gateway reports no ready node for Qwen3-0.6B-GGUF' }
    Write-Output 'Ready: http://127.0.0.1:8081/v1 (Qwen3-0.6B-GGUF through Lemonade)'
    Write-Output "Logs: $logDir"
} catch {
    # Only processes created by this invocation are stopped on failure.
    if ($startedGateway -and -not $startedGateway.HasExited) { $startedGateway.Kill() }
    if ($startedLemonade -and -not $startedLemonade.HasExited) { $startedLemonade.Kill() }
    throw
} finally {
    $env:HF_HOME = $previousHfHome
    Pop-Location
}
