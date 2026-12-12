$ErrorActionPreference = "Stop"

$bundlePath = Join-Path $PSScriptRoot "HyprQuickPaper"
$executablePath = Join-Path $bundlePath "HyprQuickPaper.exe"
if (-not (Test-Path -LiteralPath $executablePath -PathType Leaf)) {
    throw "No se encontró HyprQuickPaper.exe. Extrae todos los archivos del ZIP y vuelve a intentarlo."
}

$installPath = Join-Path $env:LOCALAPPDATA "Programs\HyprQuickPaper"
New-Item -ItemType Directory -Path $installPath -Force | Out-Null
Copy-Item -Path (Join-Path $bundlePath "*") -Destination $installPath -Recurse -Force

$startMenuPath = Join-Path ([Environment]::GetFolderPath("StartMenu")) "Programs\HyprQuickPaper"
New-Item -ItemType Directory -Path $startMenuPath -Force | Out-Null
$shortcutPath = Join-Path $startMenuPath "HyprQuickPaper.lnk"
$shell = New-Object -ComObject WScript.Shell
$shortcut = $shell.CreateShortcut($shortcutPath)
$shortcut.TargetPath = Join-Path $installPath "HyprQuickPaper.exe"
$shortcut.WorkingDirectory = $installPath
$shortcut.Save()

Write-Host "HyprQuickPaper quedó instalado. Puedes abrirlo desde el menú Inicio."
