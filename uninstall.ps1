# Removes MediaFocus. Settings in %APPDATA%\MediaFocus are kept unless -Purge is given.
#   powershell -ExecutionPolicy Bypass -File uninstall.ps1 [-Purge]
param([switch]$Purge)
$ErrorActionPreference = 'Stop'
$dest = Join-Path $env:ProgramFiles 'MediaFocus'

Get-Process MediaFocus -ErrorAction SilentlyContinue | Stop-Process -Force
Remove-ItemProperty 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Run' -Name 'MediaFocus' -ErrorAction SilentlyContinue

$elevated = "Remove-Item '$dest' -Recurse -Force -ErrorAction SilentlyContinue; " +
            "Remove-Item '$env:ProgramData\Microsoft\Windows\Start Menu\Programs\MediaFocus.lnk' -Force -ErrorAction SilentlyContinue"
Start-Process powershell -Verb RunAs -Wait -ArgumentList @(
    '-NoProfile', '-EncodedCommand', [Convert]::ToBase64String([Text.Encoding]::Unicode.GetBytes($elevated)))

if ($Purge) { Remove-Item (Join-Path $env:APPDATA 'MediaFocus') -Recurse -Force -ErrorAction SilentlyContinue }
Write-Host "MediaFocus removed."
