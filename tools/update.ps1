# Installs a new version of Smart Website ChatBot over this folder WITHOUT closing the server window.
#   - dashboard / widget files work right away (press Ctrl+F5 in the browser)
#   - Python code: the server restarts by itself right away. A running scan is paused and continues
#     after the restart from the same page (its place is saved after every page). AI learning continues too.
#     With -Wait it waits until the scan and the AI learning finish, then restarts.
# Usage:  update.bat            (takes the newest smart-website-chatbot*.zip from Downloads)
#         update.bat -Wait
#         update.bat -Zip C:\path\smart-website-chatbot.zip
param([string]$Zip = "", [switch]$Now, [switch]$Wait)
$ErrorActionPreference = "Stop"
$root = Split-Path $PSScriptRoot -Parent

if (-not $Zip) {
  $places = @("$HOME\Downloads", (Split-Path $root -Parent), $root) | Where-Object { Test-Path $_ }
  $found = Get-ChildItem $places -Filter "smart-website-chatbot*.zip" -File -ErrorAction SilentlyContinue |
           Sort-Object LastWriteTime -Descending | Select-Object -First 1
  if (-not $found) { Write-Host "No smart-website-chatbot*.zip found in Downloads. Run: update.bat -Zip <path to zip>" -ForegroundColor Red; exit 1 }
  $Zip = $found.FullName
}
Write-Host "Installing from: $Zip  ($((Get-Item $Zip).LastWriteTime))"

$tmp = Join-Path $env:TEMP ("scb-update-" + [guid]::NewGuid().ToString("N"))
Expand-Archive -Path $Zip -DestinationPath $tmp -Force
$src = Join-Path $tmp "smart-website-chatbot"
if (-not (Test-Path $src)) { $src = $tmp }

$changed = @()
Get-ChildItem $src -Recurse -File | ForEach-Object {
  $rel = $_.FullName.Substring($src.Length).TrimStart('\', '/')
  if ($rel -match '^(\.env$|data[\\/]|\.venv[\\/])' -or $rel -match '__pycache__') { return }
  $dest = Join-Path $root $rel
  $same = (Test-Path $dest) -and ((Get-FileHash $dest -Algorithm SHA1).Hash -eq (Get-FileHash $_.FullName -Algorithm SHA1).Hash)
  if (-not $same) {
    New-Item -ItemType Directory -Force -Path (Split-Path $dest -Parent) | Out-Null
    Copy-Item $_.FullName $dest -Force
    $changed += $rel
  }
}
Remove-Item $tmp -Recurse -Force -ErrorAction SilentlyContinue

if (-not $changed) { Write-Host "Already up to date, nothing changed." -ForegroundColor Green; exit 0 }
Write-Host "$($changed.Count) file(s) updated:"
$changed | ForEach-Object { Write-Host "  $_" }

$code = $changed | Where-Object { $_ -match '\.py$' -or $_ -match '^requirements.*\.txt$' }
if (-not $code) {
  Write-Host ""
  Write-Host "Only dashboard / widget files changed: no restart needed. Press Ctrl+F5 in the browser." -ForegroundColor Green
  exit 0
}

# New requirements: installed before the restart (start.bat does the same when it starts the server)
if ($changed | Where-Object { $_ -eq 'requirements.txt' }) {
  $py = Join-Path $root ".venv\Scripts\python.exe"
  if (Test-Path $py) {
    Write-Host "Installing new requirements..."
    & $py -m pip install --disable-pip-version-check -q -r (Join-Path $root "requirements.txt")
    if ($LASTEXITCODE -eq 0) { Copy-Item (Join-Path $root "requirements.txt") (Join-Path $root ".venv\requirements.installed") -Force }
    else { Write-Host "Installing the requirements failed: run start.bat once (it installs them)." -ForegroundColor Yellow }
  }
}

# Python code changed: ask the running server to restart itself.
$envFile = Join-Path $root ".env"
$token = ""; $base = "http://localhost:8080"
if (Test-Path $envFile) {
  foreach ($line in Get-Content $envFile -Encoding UTF8) {
    if ($line -match '^\s*ADMIN_TOKEN\s*=\s*(.*)$') { $token = $Matches[1].Trim().Trim('"', "'") }
    if ($line -match '^\s*PUBLIC_BASE_URL\s*=\s*(.*)$') { $u = [uri]$Matches[1].Trim().Trim('"', "'"); $base = "http://localhost:$($u.Port)" }
  }
}
$mode = if ($Wait -and -not $Now) { "idle" } else { "now" }
try {
  $r = Invoke-RestMethod -Method Post -Uri "$base/api/v1/admin/restart?mode=$mode" -Headers @{ Authorization = "Bearer $token" } -TimeoutSec 10
} catch {
  Write-Host ""
  Write-Host "The server is not running (or ADMIN_TOKEN in .env is wrong). Start it with start.bat - the new version is already in place." -ForegroundColor Yellow
  exit 0
}
$busy = @($r.scans) + @($r.learning) | Where-Object { $_ }
Write-Host ""
if ($mode -eq "idle" -and $busy) {
  Write-Host "A scan / AI learning is running ($($busy -join ', ')). The server restarts by itself when it finishes." -ForegroundColor Green
  Write-Host "Want it now? Run: update.bat   (without -Wait). The scan continues from the same page after the restart."
} else {
  Write-Host "The server is restarting with the new version in its own window (a few seconds)." -ForegroundColor Green
  if ($busy) { Write-Host "The scan was paused and continues by itself after the restart, from the same page where it stopped." -ForegroundColor Green }
}
Write-Host "Then press Ctrl+F5 in the browser."
