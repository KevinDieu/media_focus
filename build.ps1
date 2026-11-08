# Builds release\MediaFocus\MediaFocus.exe (git-ignored). Then run install.ps1 to (re)install.
#   powershell -ExecutionPolicy Bypass -File build.ps1 [-Python <path to python.exe>]
param([string]$Python = $(if ($env:VIRTUAL_ENV) { "$env:VIRTUAL_ENV\Scripts\python.exe" } else { 'python' }))
$ErrorActionPreference = 'Stop'
Set-Location $PSScriptRoot

& $Python -m pip install -q -r requirements.txt pyinstaller
if ($LASTEXITCODE -ne 0) { throw "pip install failed" }

& $Python -m PyInstaller --noconfirm --clean --onedir --noconsole --name MediaFocus `
    --icon "$PSScriptRoot\media_focus.ico" --collect-submodules winrt `
    --distpath "$PSScriptRoot\release" --workpath "$PSScriptRoot\build" --specpath "$PSScriptRoot\build" `
    media_focus.py
if ($LASTEXITCODE -ne 0) { throw "PyInstaller failed" }

Write-Host "Built $PSScriptRoot\release\MediaFocus\MediaFocus.exe"
