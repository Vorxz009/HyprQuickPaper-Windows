$ErrorActionPreference = "Stop"

$projectRoot = Split-Path -Parent $PSScriptRoot
$outputRoot = Join-Path $projectRoot "dist\release"
$workRoot = Join-Path $projectRoot "build\release"
$stagingRoot = Join-Path $outputRoot "package"
$archivePath = Join-Path $outputRoot "HyprQuickPaper-Windows-x64.zip"
$specPath = Join-Path $PSScriptRoot "HyprQuickPaper.spec"
$venvPython = Join-Path $projectRoot ".venv\Scripts\python.exe"
$pythonExecutable = if (Test-Path -LiteralPath $venvPython -PathType Leaf) {
    $venvPython
} else {
    (Get-Command python.exe -ErrorAction SilentlyContinue).Source
}

if ([string]::IsNullOrWhiteSpace($pythonExecutable)) {
    throw "No se encontró Python. Instala Python y PyInstaller para preparar el paquete."
}

New-Item -ItemType Directory -Path $outputRoot -Force | Out-Null
New-Item -ItemType Directory -Path $workRoot -Force | Out-Null

& $pythonExecutable -m PyInstaller `
    --clean `
    --noconfirm `
    --distpath $outputRoot `
    --workpath $workRoot `
    $specPath
if ($LASTEXITCODE -ne 0) {
    exit $LASTEXITCODE
}

$resolvedOutputRoot = [System.IO.Path]::GetFullPath($outputRoot)
$resolvedStagingRoot = [System.IO.Path]::GetFullPath($stagingRoot)
if (-not $resolvedStagingRoot.StartsWith(
    $resolvedOutputRoot + [System.IO.Path]::DirectorySeparatorChar,
    [System.StringComparison]::OrdinalIgnoreCase
)) {
    throw "La carpeta temporal está fuera del directorio de salida esperado."
}
if (Test-Path -LiteralPath $stagingRoot) {
    Remove-Item -LiteralPath $stagingRoot -Recurse -Force
}

$bundleSource = Join-Path $outputRoot "HyprQuickPaper"
$bundleDestination = Join-Path $stagingRoot "HyprQuickPaper"
if (-not (Test-Path -LiteralPath (Join-Path $bundleSource "HyprQuickPaper.exe"))) {
    throw "La compilación no produjo HyprQuickPaper.exe."
}

New-Item -ItemType Directory -Path $bundleDestination -Force | Out-Null
Copy-Item -Path (Join-Path $bundleSource "*") -Destination $bundleDestination -Recurse -Force
Copy-Item -LiteralPath (Join-Path $PSScriptRoot "Install-HyprQuickPaper.ps1") -Destination $stagingRoot
Copy-Item -LiteralPath (Join-Path $PSScriptRoot "Install-HyprQuickPaper.bat") -Destination $stagingRoot
Copy-Item -LiteralPath (Join-Path $projectRoot "README.md") -Destination $stagingRoot

if (Test-Path -LiteralPath $archivePath -PathType Leaf) {
    Remove-Item -LiteralPath $archivePath -Force
}
Compress-Archive `
    -Path (Join-Path $stagingRoot "*") `
    -DestinationPath $archivePath `
    -CompressionLevel Optimal
Remove-Item -LiteralPath $stagingRoot -Recurse -Force

Write-Host "Paquete creado: $archivePath"
