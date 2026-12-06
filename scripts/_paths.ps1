# Shared data-root resolution; mirrors lemonmesh/paths.py.
# Order: -DataRoot argument, $env:LEMONMESH_DATA_ROOT, '<repo>\LemonMesh Ekstra', 'D:\LemonMesh'.
function Resolve-LemonMeshDataRoot([string]$DataRoot) {
    if ($DataRoot) { return $DataRoot }
    if ($env:LEMONMESH_DATA_ROOT) { return $env:LEMONMESH_DATA_ROOT }
    $bundled = Join-Path (Split-Path -Parent $PSScriptRoot) 'LemonMesh Ekstra'
    if (Test-Path -LiteralPath $bundled -PathType Container) { return $bundled }
    return 'D:\LemonMesh'
}

# Lemonade stores an absolute models_dir in config\config.json. After the data folder
# moves to another PC/drive, point it at <DataRoot>\models (only if that folder exists).
function Sync-LemonadeModelsDir([string]$DataRoot) {
    $configFile = Join-Path $DataRoot 'config\config.json'
    $modelsDir = Join-Path $DataRoot 'models'
    if (-not (Test-Path -LiteralPath $configFile) -or -not (Test-Path -LiteralPath $modelsDir -PathType Container)) { return }
    $config = Get-Content -LiteralPath $configFile -Raw | ConvertFrom-Json
    if ($config.models_dir -and ([System.IO.Path]::GetFullPath($config.models_dir) -eq [System.IO.Path]::GetFullPath($modelsDir))) { return }
    $config | Add-Member -NotePropertyName models_dir -NotePropertyValue $modelsDir -Force
    # UTF-8 without BOM: Windows PowerShell 5.1 Set-Content would prepend one.
    [System.IO.File]::WriteAllText($configFile, ($config | ConvertTo-Json -Depth 8), (New-Object System.Text.UTF8Encoding $false))
    Write-Output "Lemonade models_dir updated to $modelsDir"
}
