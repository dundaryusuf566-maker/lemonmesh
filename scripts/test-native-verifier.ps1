param(
    [string]$RuntimeDir = '',
    [string]$ModelPath,
    [string]$ReportPath
)
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot '_paths.ps1')
$dataRoot = Resolve-LemonMeshDataRoot ''
if (-not $RuntimeDir) { $RuntimeDir = Join-Path $dataRoot 'cache\bin\llamacpp\cpu' }
$projectRoot = Split-Path -Parent $PSScriptRoot
if (-not $ModelPath) {
    $models = @(Get-ChildItem (Join-Path $dataRoot 'models') -Recurse -Filter 'Qwen3-0.6B-Q4_0.gguf')
    if ($models.Count -ne 1) { throw 'Supply -ModelPath with one local Qwen3-0.6B Q4_0 GGUF' }
    $ModelPath = $models[0].FullName
}
if (-not $ReportPath) {
    $ReportPath = Join-Path $projectRoot ('artifacts\native-verification-' + (Get-Date -Format 'yyyyMMdd-HHmmss') + '.json')
}
if (Test-Path -LiteralPath $ReportPath) { throw 'Report already exists; choose a fresh path' }
$ReportPath = [System.IO.Path]::GetFullPath($ReportPath)
New-Item -ItemType Directory -Force -Path (Split-Path -Parent $ReportPath) | Out-Null
$versionProbe = Start-Process -FilePath (Join-Path $RuntimeDir 'llama-server.exe') -ArgumentList '--version' `
    -WindowStyle Hidden -Wait -PassThru -RedirectStandardOutput ($ReportPath + '.version.stdout.log') `
    -RedirectStandardError ($ReportPath + '.version.stderr.log')
$version = (Get-Content ($ReportPath + '.version.stdout.log'),($ReportPath + '.version.stderr.log') -Raw) -join "`n"
if ($versionProbe.ExitCode -ne 0 -or $version -notmatch '59b716523') { throw 'Unsupported engine version' }
$python = Get-Command python -ErrorAction Stop
$memoryCheck = "import sys; from lemonmesh.hardware import memory_snapshot; m=memory_snapshot(); sys.exit(0 if m and m['available_bytes'] >= 1024**3 else 1)"
Push-Location $projectRoot
$originalPath = $env:PATH
try {
    & $python.Source -c $memoryCheck
    if ($LASTEXITCODE -ne 0) { throw 'At least 1 GiB of available RAM is required' }
    $env:PATH = $RuntimeDir + ';' + $env:PATH
    $exe = Join-Path $projectRoot 'artifacts\native\verify-probe.exe'
    $log = $ReportPath + '.log'
    # Native library diagnostics stay in an artifact, not in the API server logs.
    $native = Start-Process -FilePath $exe -ArgumentList @('"' + $RuntimeDir + '"', '"' + $ModelPath + '"', '"' + $ReportPath + '"') `
        -WindowStyle Hidden -PassThru -RedirectStandardError $log -RedirectStandardOutput ($ReportPath + '.stdout.log')
    # Windows PowerShell 5.1 needs the process handle retained to read ExitCode
    # reliably after a nonblocking Start-Process has exited.
    $native.Handle | Out-Null
    if (-not $native.WaitForExit(120000)) {
        $native.Kill()
        throw 'Native verification timed out; test process stopped'
    }
    $native.Refresh()
    if ($native.ExitCode -ne 0) { throw "Native verification failed; see $log" }
    $report = Get-Content -LiteralPath $ReportPath -Raw | ConvertFrom-Json
    $report | Add-Member -NotePropertyName model_sha256 -NotePropertyValue (Get-FileHash -LiteralPath $ModelPath -Algorithm SHA256).Hash
    $report | Add-Member -NotePropertyName llama_dll_sha256 -NotePropertyValue (Get-FileHash -LiteralPath (Join-Path $RuntimeDir 'llama.dll') -Algorithm SHA256).Hash
    $report | Add-Member -NotePropertyName verifier_sha256 -NotePropertyValue (Get-FileHash -LiteralPath $exe -Algorithm SHA256).Hash
    $report | Add-Member -NotePropertyName engine_version -NotePropertyValue $version.Trim()
    [System.IO.File]::WriteAllText($ReportPath, ($report | ConvertTo-Json -Depth 8), [System.Text.UTF8Encoding]::new($false))
    Get-Content -LiteralPath ($ReportPath + '.stdout.log')
    Write-Output "Report: $ReportPath"
} finally {
    $env:PATH = $originalPath
    Pop-Location
}
