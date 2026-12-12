$ErrorActionPreference = "Stop"

$projectRoot = Split-Path -Parent $PSScriptRoot
$requirementsPath = Join-Path $projectRoot "requirements.txt"
$python = Get-Command python.exe -ErrorAction SilentlyContinue

if ($null -eq $python) {
    throw "Python was not found on PATH. Install Python and try again."
}

& $python.Source -m pip install -r $requirementsPath
if ($LASTEXITCODE -ne 0) {
    exit $LASTEXITCODE
}

$vswherePath = Join-Path ${env:ProgramFiles(x86)} `
    "Microsoft Visual Studio\Installer\vswhere.exe"
$vsInstallPath = $null
if (Test-Path -LiteralPath $vswherePath) {
    $vsInstallPath = & $vswherePath `
        -latest `
        -products "*" `
        -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 `
        -property installationPath
}

$cmakePath = $null
if ($vsInstallPath) {
    $vsCmakePath = Join-Path $vsInstallPath `
        "Common7\IDE\CommonExtensions\Microsoft\CMake\CMake\bin\cmake.exe"
    if (Test-Path -LiteralPath $vsCmakePath) {
        $cmakePath = $vsCmakePath
    }
}
if (-not $cmakePath) {
    $cmakeCommand = Get-Command cmake.exe -ErrorAction SilentlyContinue
    if ($null -ne $cmakeCommand) {
        $cmakePath = $cmakeCommand.Source
    }
}
if (-not $cmakePath) {
    throw "CMake was not found. Install the Visual Studio 2022 C++ and CMake tools."
}

$nativeSourcePath = Join-Path $projectRoot "native"
$nativeBuildPath = Join-Path $nativeSourcePath "build"
& $cmakePath `
    -S $nativeSourcePath `
    -B $nativeBuildPath `
    -G "Visual Studio 17 2022" `
    -A x64
if ($LASTEXITCODE -ne 0) {
    exit $LASTEXITCODE
}

& $cmakePath --build $nativeBuildPath --config Release
if ($LASTEXITCODE -ne 0) {
    exit $LASTEXITCODE
}

Write-Host "HyprQuickPaper dependencies and native search bar installed successfully."