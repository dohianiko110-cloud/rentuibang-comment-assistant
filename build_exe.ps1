$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

$name = "任推邦评论助手"
$stageRoot = Join-Path $PSScriptRoot "build\_dist_stage"
$stageDir = Join-Path $stageRoot $name
$dist = Join-Path $PSScriptRoot "dist\$name"

if (Test-Path $stageRoot) {
    Remove-Item $stageRoot -Recurse -Force
}

python -m PyInstaller `
  --noconfirm `
  --clean `
  --windowed `
  --distpath $stageRoot `
  --name $name `
  --collect-all playwright `
  --add-data "config.json;." `
  --hidden-import tkinter `
  --hidden-import PIL._tkinter_finder `
  --hidden-import openpyxl `
  gui.py

if ($LASTEXITCODE -ne 0) {
    throw "PyInstaller failed with exit code $LASTEXITCODE"
}

if (-not (Test-Path $dist)) {
    New-Item -ItemType Directory -Path $dist -Force | Out-Null
}

$distInternal = Join-Path $dist "_internal"
if (Test-Path $distInternal) {
    Remove-Item $distInternal -Recurse -Force
}

Move-Item (Join-Path $stageDir "_internal") $distInternal -Force
Copy-Item (Join-Path $stageDir "$name.exe") (Join-Path $dist "$name.exe") -Force

$distCfg = Join-Path $dist "config.json"
if (-not (Test-Path $distCfg)) {
    Copy-Item "config.json" $distCfg -Force
}

Copy-Item "README.md" (Join-Path $dist "使用说明.md") -Force

if (Test-Path $stageRoot) {
    Remove-Item $stageRoot -Recurse -Force
}

Write-Host ""
Write-Host "Build OK: $dist\$name.exe"
