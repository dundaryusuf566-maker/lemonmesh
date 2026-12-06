# Start a second, independent Lemonade node that runs the same model on the GPU (Vulkan).
# Vulkan works on AMD Radeon and NVIDIA alike. The existing CPU node on 13305 is not touched.
param(
    [string]$DataRoot = '',
    [string]$Version = '2026.50.5',
    [int]$Port = 13306,
    [string]$Model = 'Qwen3-0.6B-GGUF',
    [int]$CtxSize = 4096,
    [int]$Parallel = 2,
    [int]$Threads = 2,        # host threads for the GPU process; llama.cpp's default (all cores) starves a CPU node on the same PC
    [string]$LlamaBuild = 'b12973',
    [string]$VulkanZip = '',  # optional: path to an already downloaded llama-<build>-bin-win-vulkan-x64.zip
    [string]$Device = '',     # optional: pin one GPU, e.g. Vulkan0 or Vulkan1 (see: llama-server --list-devices).
                              # Lemonade reserves --device, so the pin is applied with GGML_VK_VISIBLE_DEVICES.
    [string]$Instance = 'gpu' # folder suffix, so several GPU nodes can run side by side
)
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot '_paths.ps1')
$DataRoot = Resolve-LemonMeshDataRoot $DataRoot
$projectRoot = Split-Path -Parent $PSScriptRoot
$runtime = Join-Path $DataRoot "runtime\lemonade-$Version\lemonade-embeddable-$Version-windows-x64\lemond.exe"
$cacheDir = Join-Path $DataRoot "cache-$Instance"      # separate cache: its own logs and backend binaries
$configDir = Join-Path $DataRoot "config-$Instance"
$vulkanDir = Join-Path $cacheDir 'bin\llamacpp\vulkan'
$base = "http://127.0.0.1:$Port/v1"
$logDir = Join-Path $projectRoot ("artifacts\$Instance-node-" + (Get-Date -Format 'yyyyMMdd-HHmmss'))
if (-not (Test-Path -LiteralPath $runtime)) { throw "Missing Lemonade runtime: $runtime" }
New-Item -ItemType Directory -Force -Path $configDir, $vulkanDir, $logDir | Out-Null

# 1) Vulkan llama.cpp backend, same build as the CPU backend Lemonade already uses.
$sharedVulkan = Join-Path $DataRoot 'cache-gpu\bin\llamacpp\vulkan'
if (-not (Test-Path -LiteralPath (Join-Path $vulkanDir 'llama-server.exe')) -and
    (Test-Path -LiteralPath (Join-Path $sharedVulkan 'llama-server.exe'))) {
    Write-Output "Reusing the Vulkan backend from $sharedVulkan"
    Copy-Item -Path (Join-Path $sharedVulkan '*') -Destination $vulkanDir -Recurse -Force
}
if (-not (Test-Path -LiteralPath (Join-Path $vulkanDir 'llama-server.exe'))) {
    $zip = $VulkanZip
    if (-not $zip) {
        $zip = Join-Path $logDir "llama-$LlamaBuild-bin-win-vulkan-x64.zip"
        $url = "https://github.com/ggml-org/llama.cpp/releases/download/$LlamaBuild/llama-$LlamaBuild-bin-win-vulkan-x64.zip"
        Write-Output "Downloading Vulkan backend: $url"
        try { Invoke-WebRequest $url -UseBasicParsing -OutFile $zip }
        catch { throw "Download failed. Open the URL above in a browser, then rerun with -VulkanZip <path-to-zip>." }
    }
    Write-Output ("Backend zip SHA256: " + (Get-FileHash -LiteralPath $zip -Algorithm SHA256).Hash)
    Expand-Archive -LiteralPath $zip -DestinationPath $vulkanDir -Force
    $nested = Get-ChildItem $vulkanDir -Recurse -Filter 'llama-server.exe' | Select-Object -First 1
    if (-not $nested) { throw 'llama-server.exe not found in the Vulkan zip' }
    if ($nested.DirectoryName -ne (Resolve-Path $vulkanDir).Path) {
        Get-ChildItem $nested.DirectoryName | Move-Item -Destination $vulkanDir -Force
    }
    [System.IO.File]::WriteAllText((Join-Path $vulkanDir 'version.txt'), $LlamaBuild, (New-Object System.Text.UTF8Encoding $false))
}

# 2) Config for the second instance: own port and backend, shared (read-only) model folder.
$source = Join-Path $DataRoot 'config\config.json'
$config = if (Test-Path -LiteralPath $source) { Get-Content -LiteralPath $source -Raw | ConvertFrom-Json } else { [pscustomobject]@{} }
foreach ($pair in @(@('port', $Port), @('host', '127.0.0.1'), @('models_dir', (Join-Path $DataRoot 'models')),
                    @('max_loaded_models', 1), @('broadcast', $false), @('ctx_size', $CtxSize),
                    @('auto_check_model_updates', $false), @('websocket_port', 'auto'))) {
    $config | Add-Member -NotePropertyName $pair[0] -NotePropertyValue $pair[1] -Force
}
$config | Add-Member -NotePropertyName llamacpp -NotePropertyValue ([pscustomobject]@{ backend = 'vulkan'; prefer_system = $false }) -Force
[System.IO.File]::WriteAllText((Join-Path $configDir 'config.json'), ($config | ConvertTo-Json -Depth 8), (New-Object System.Text.UTF8Encoding $false))

function Get-Health { try { Invoke-RestMethod "$base/health" -TimeoutSec 2 } catch { $null } }

$visible = $null
if ($Device) {
    if ($Device -notmatch '^Vulkan(\d+)$') { throw "-Device must look like Vulkan0 or Vulkan1" }
    $visible = $Matches[1]
    if (Get-Health) { throw "A Lemonade node is already running on port $Port; stop it first so the device pin applies" }
}

# 3) Start Lemonade #2 (hidden, logs under artifacts) unless it is already running.
$health = Get-Health
if (-not $health) {
    # Only the Lemonade process started here (and the llama-server it launches) sees this variable.
    $previousVisible = $env:GGML_VK_VISIBLE_DEVICES
    if ($null -ne $visible) { $env:GGML_VK_VISIBLE_DEVICES = $visible }
    try {
    $process = Start-Process -FilePath $runtime -ArgumentList @(('"' + $cacheDir + '"'), ('"' + $configDir + '"'),
        '--host', '127.0.0.1', '--port', "$Port", '--no-broadcast') -WindowStyle Hidden -PassThru `
        -RedirectStandardOutput (Join-Path $logDir 'lemonade.stdout.log') -RedirectStandardError (Join-Path $logDir 'lemonade.stderr.log')
    } finally {
        $env:GGML_VK_VISIBLE_DEVICES = $previousVisible
    }
    $deadline = (Get-Date).AddSeconds(60)
    while (-not ($health = Get-Health)) {
        if ($process.HasExited) { throw "Lemonade #2 exited; see $logDir" }
        if ((Get-Date) -gt $deadline) { throw "Lemonade #2 did not start; see $logDir" }
        Start-Sleep -Milliseconds 300
    }
}

# 4) Load the model on the GPU and verify it is really there.
if (-not ($health.all_models_loaded | Where-Object { $_.model_name -eq $Model -and $_.backend_health -eq 'ready' })) {
    $body = @{ model_name = $Model; llamacpp_backend = 'vulkan'; ctx_size = $CtxSize; llamacpp_args = "--parallel $Parallel --threads $Threads" } | ConvertTo-Json
    Invoke-RestMethod "$base/load" -Method Post -ContentType 'application/json' -Body $body -TimeoutSec 300 | Out-Null
}
$entry = (Get-Health).all_models_loaded | Where-Object { $_.model_name -eq $Model -and $_.backend_health -eq 'ready' } | Select-Object -First 1
if (-not $entry) { throw "Model did not become ready on the GPU node; see $logDir" }
Write-Output ("Ready: $base  model=$Model  device=" + $entry.device + "  ctx_size=" + $entry.recipe_options.ctx_size)
Write-Output ("Launch: " + ($entry.launch_command -join ' '))
if ($Device) { Write-Output "Pinned: $Device only (GGML_VK_VISIBLE_DEVICES=$visible for this Lemonade process)" }
Write-Output "Logs: $logDir"
