param([string]$RuntimeDir = '')
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot '_paths.ps1')
if (-not $RuntimeDir) { $RuntimeDir = Join-Path (Resolve-LemonMeshDataRoot '') 'cache\bin\llamacpp\cpu' }
$projectRoot = Split-Path -Parent $PSScriptRoot
$buildRoot = Join-Path $projectRoot 'artifacts\native'
$includeDir = Join-Path $buildRoot 'include'
$commit = '59b716523'
Get-Command g++ -ErrorAction Stop | Out-Null
New-Item -ItemType Directory -Force -Path $includeDir | Out-Null
$versionProbe = Start-Process -FilePath (Join-Path $RuntimeDir 'llama-server.exe') -ArgumentList '--version' `
    -WindowStyle Hidden -Wait -PassThru -RedirectStandardOutput (Join-Path $buildRoot 'version.stdout.log') `
    -RedirectStandardError (Join-Path $buildRoot 'version.stderr.log')
$version = (Get-Content (Join-Path $buildRoot 'version.stdout.log'),(Join-Path $buildRoot 'version.stderr.log') -Raw) -join "`n"
if ($versionProbe.ExitCode -ne 0 -or $version -notmatch $commit) {
    throw "This experimental adapter requires llama.cpp commit $commit. Found: $version"
}
$headers = @{'llama.h'='include/llama.h'}
foreach ($name in @('ggml.h','ggml-cpu.h','ggml-backend.h','ggml-opt.h','gguf.h','ggml-alloc.h')) {
    $headers[$name] = "ggml/include/$name"
}
foreach ($name in $headers.Keys) {
    $target = Join-Path $includeDir $name
    if (-not (Test-Path -LiteralPath $target)) {
        Invoke-WebRequest "https://raw.githubusercontent.com/ggml-org/llama.cpp/$commit/$($headers[$name])" -UseBasicParsing -OutFile $target
    }
}
$output = Join-Path $buildRoot 'verify-probe.exe'
& g++ -std=c++17 -O2 -Wall -Wextra -Wno-deprecated-declarations -static-libgcc -static-libstdc++ `
    -I $includeDir (Join-Path $projectRoot 'native\greedy_verifier.cpp') `
    (Join-Path $projectRoot 'native\verify_probe.cpp') `
    (Join-Path $RuntimeDir 'llama.dll') (Join-Path $RuntimeDir 'ggml.dll') -o $output
if ($LASTEXITCODE -ne 0) { throw 'Native verifier build failed' }
Write-Output "Built: $output"
$worker = Join-Path $buildRoot 'verify-worker.exe'
& g++ -std=c++17 -O2 -Wall -Wextra -Wno-deprecated-declarations -static-libgcc -static-libstdc++ `
    -I $includeDir (Join-Path $projectRoot 'native\greedy_verifier.cpp') `
    (Join-Path $projectRoot 'native\verify_worker.cpp') `
    (Join-Path $RuntimeDir 'llama.dll') (Join-Path $RuntimeDir 'ggml.dll') -o $worker
if ($LASTEXITCODE -ne 0) { throw 'Native worker build failed' }
Write-Output "Built: $worker"
