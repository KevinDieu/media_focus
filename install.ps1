# Installs MediaFocus to Program Files and sets it to start at login.
# Run as your normal user; it requests elevation (UAC) only for the copy step.
#   powershell -ExecutionPolicy Bypass -File install.ps1
$ErrorActionPreference = 'Stop'
$src     = Join-Path $PSScriptRoot 'release\MediaFocus'
$dest    = Join-Path $env:ProgramFiles 'MediaFocus'
$exe     = Join-Path $dest 'MediaFocus.exe'
$dataDir = Join-Path $env:APPDATA 'MediaFocus'
$runKey  = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Run'

if (-not (Test-Path (Join-Path $src 'MediaFocus.exe'))) { throw "Build not found at $src - run build.ps1 first." }

# 1. Stop any running copy (packaged or dev script).
Get-Process MediaFocus -ErrorAction SilentlyContinue | Stop-Process -Force
Get-CimInstance Win32_Process -Filter "name='pythonw.exe'" |
    Where-Object CommandLine -like '*media_focus.py*' | ForEach-Object { Stop-Process -Id $_.ProcessId -Force }
Start-Sleep -Milliseconds 500

# 2. Elevated: copy files + all-users Start Menu shortcut.
$elevated = @"
`$ErrorActionPreference = 'Stop'
if (Test-Path '$dest') { Remove-Item '$dest' -Recurse -Force }
Copy-Item '$src' '$dest' -Recurse
`$lnk = (New-Object -ComObject WScript.Shell).CreateShortcut('$env:ProgramData\Microsoft\Windows\Start Menu\Programs\MediaFocus.lnk')
`$lnk.TargetPath = '$exe'; `$lnk.WorkingDirectory = '$dest'; `$lnk.Description = 'Pin media keys to one app'; `$lnk.Save()
"@
$p = Start-Process powershell -Verb RunAs -Wait -PassThru -ArgumentList @(
    '-NoProfile', '-ExecutionPolicy', 'Bypass', '-EncodedCommand',
    [Convert]::ToBase64String([Text.Encoding]::Unicode.GetBytes($elevated)))
if ($p.ExitCode -ne 0 -or -not (Test-Path $exe)) { throw "Elevated copy failed (exit $($p.ExitCode))." }

# 3. Per-user: migrate old dev config, register autostart, launch.
New-Item -ItemType Directory -Force $dataDir | Out-Null
$oldCfg = Join-Path $PSScriptRoot 'config.json'
# (The app converts config.json to config.yaml itself on first start.)
if ((Test-Path $oldCfg) -and -not (Test-Path "$dataDir\config.json") -and -not (Test-Path "$dataDir\config.yaml")) {
    Copy-Item $oldCfg "$dataDir\config.json"
}
Set-ItemProperty $runKey -Name 'MediaFocus' -Value "`"$exe`""
Start-Process $exe

Write-Host "Installed to $dest, set to start at login, and launched."
