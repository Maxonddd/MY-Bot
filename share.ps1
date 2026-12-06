# Smart Website ChatBot - a link for a partner on another network, opened with every start of the bot.
# Run this once. It turns on SHARE_LINK in .env: from then on every start of the bot (start.bat, the desktop
# shortcut, update.bat restarts) also opens a free Cloudflare link (no account) and shows it in the black
# window and in the dashboard sidebar ("קישור לשותף", with a copy button). Turn it off there.
#
#   powershell -ExecutionPolicy Bypass -File C:\chatbot\smart-website-chatbot\share.ps1

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $root
$envFile = Join-Path $root ".env"
$utf8 = New-Object Text.UTF8Encoding($false)

function Env-Get($key) {
    if (-not (Test-Path $envFile)) { return "" }
    $line = Get-Content $envFile -Encoding UTF8 | Where-Object { $_ -match "^\s*$key\s*=" } | Select-Object -Last 1
    if ($line) { return ($line -split "=", 2)[1].Trim().Trim('"', "'") } else { return "" }
}
function Env-Set($key, $value) {
    $lines = @()
    if (Test-Path $envFile) { $lines = @(Get-Content $envFile -Encoding UTF8 | Where-Object { $_ -notmatch "^\s*$key\s*=" }) }
    $lines += "$key=$value"
    [IO.File]::WriteAllText($envFile, ($lines -join "`r`n") + "`r`n", $utf8)
}

$base = "http://localhost:8080"
$pub = Env-Get "PUBLIC_BASE_URL"
if ($pub) { try { $base = "http://localhost:$(([uri]$pub).Port)" } catch {} }
function Server-Up { try { Invoke-WebRequest "$base/health" -UseBasicParsing -TimeoutSec 3 | Out-Null; return $true } catch { return $false } }

# 1. a real admin password: the link reaches the internet
$token = Env-Get "ADMIN_TOKEN"
if (-not $token -or $token -eq "change-me") {
    $chars = "abcdefghijkmnpqrstuvwxyzABCDEFGHJKLMNPQRSTUVWXYZ23456789".ToCharArray()
    $token = -join (1..16 | ForEach-Object { $chars | Get-Random })
    Env-Set "ADMIN_TOKEN" $token
    Write-Host "New admin password (saved in .env): $token" -ForegroundColor Yellow
}

# 2. turn the link on for every start
Env-Set "SHARE_LINK" "1"
Write-Host "The partner link is now on: every start of the bot opens it." -ForegroundColor Green

# 3. open it now
if (Server-Up) {
    try {
        Invoke-RestMethod -Method Post "$base/api/v1/admin/share" -Headers @{ Authorization = "Bearer $token" } `
            -ContentType "application/json" -Body '{"enabled": true}' | Out-Null
    } catch {
        Write-Host "The running bot uses an older password: close its window and start it again (start.bat)." -ForegroundColor Yellow
        exit 0
    }
} else {
    Write-Host "Starting the bot..."
    Start-Process (Join-Path $root "start.bat") -WorkingDirectory $root
}

Write-Host "Waiting for the link..."
$url = $null
for ($i = 0; $i -lt 120 -and -not $url; $i++) {
    Start-Sleep -Seconds 1
    try {
        $s = Invoke-RestMethod "$base/api/v1/admin/share" -Headers @{ Authorization = "Bearer $token" } -TimeoutSec 3
        if ($s.url) { $url = $s.url }
        elseif ($s.state -eq "error" -and $i -gt 30) { Write-Host "Could not open the link: $($s.error)" -ForegroundColor Red; exit 1 }
    } catch {}
}
if (-not $url) { Write-Host "No link yet. It will appear in the black window and in the dashboard." -ForegroundColor Yellow; exit 0 }
try { Set-Clipboard -Value "$url/admin/" } catch {}
Write-Host ""
Write-Host "  Dashboard:  $url/admin/" -ForegroundColor Cyan
Write-Host "  Demo site:  $url/demo/"
Write-Host ""
Write-Host "The dashboard link is copied: paste it to your partner. Better: give them their own user (Users page)."
Write-Host "The link changes on every start; the current one is always in the dashboard sidebar."
