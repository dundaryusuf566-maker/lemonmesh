param(
    [string]$DataRoot = '',
    [string]$Version = '2026.50.5'
)
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot '_paths.ps1')
$DataRoot = Resolve-LemonMeshDataRoot $DataRoot
$runtime = Join-Path $DataRoot "runtime\lemonade-$Version\lemonade-embeddable-$Version-windows-x64\lemond.exe"
if (-not (Test-Path -LiteralPath $runtime)) {
    throw "Lemonade runtime not found at $runtime. See README.md."
}
Sync-LemonadeModelsDir $DataRoot
$env:HF_HOME = Join-Path $DataRoot 'cache\huggingface'
# Foreground process: Ctrl+C stops this server. No automatic model download.
& $runtime (Join-Path $DataRoot 'cache') (Join-Path $DataRoot 'config') --host 127.0.0.1 --port 13305 --no-broadcast
