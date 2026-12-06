# Installs the result re-ranker (BAAI/bge-reranker-v2-m3, open source, runs locally) and turns it on.
# It reads the question together with each passage the search found and orders them again, so the right
# page reaches the top more often. Made to pair with bge-m3, the search model the bot already uses.
#
#   powershell -ExecutionPolicy Bypass -File C:\chatbot\smart-website-chatbot\tools\reranker.ps1
#   ...\tools\reranker.ps1 -Off      (turn it off again)
param([switch]$Off)
$ErrorActionPreference = "Stop"
$root = Split-Path $PSScriptRoot -Parent
Set-Location $root
$py = Join-Path $root ".venv\Scripts\python.exe"
$envFile = Join-Path $root ".env"
$model = "BAAI/bge-reranker-v2-m3"

function Env-Set($key, $value) {
    $lines = @()
    if (Test-Path $envFile) { $lines = @(Get-Content $envFile -Encoding UTF8 | Where-Object { $_ -notmatch "^\s*$key\s*=" }) }
    $lines += "$key=$value"
    [IO.File]::WriteAllText($envFile, ($lines -join "`r`n") + "`r`n", (New-Object Text.UTF8Encoding($false)))
}

if ($Off) {
    Env-Set "RERANKER_MODEL" ""
    Write-Host "Re-ranker turned off. Restart the bot (or run update.bat) to apply." -ForegroundColor Yellow
    exit 0
}
if (-not (Test-Path $py)) { Write-Host "Run setup.ps1 first." -ForegroundColor Red; exit 1 }

Write-Host "==> Installing PyTorch (CPU build, about 200 MB) and sentence-transformers..." -ForegroundColor Cyan
& $py -m pip install --disable-pip-version-check -q torch --index-url https://download.pytorch.org/whl/cpu
if ($LASTEXITCODE -ne 0) { Write-Host "PyTorch could not be installed." -ForegroundColor Red; exit 1 }
& $py -m pip install --disable-pip-version-check -q "sentence-transformers>=3.0"
if ($LASTEXITCODE -ne 0) { Write-Host "sentence-transformers could not be installed." -ForegroundColor Red; exit 1 }

Write-Host "==> Downloading the model $model (about 2.2 GB, once) and checking it..." -ForegroundColor Cyan
& $py -c "from sentence_transformers import CrossEncoder; m=CrossEncoder('$model', max_length=512); s=m.predict([('When is the library open?','The library is open Sunday to Thursday from 8:00 to 20:00.'),('When is the library open?','The yearly tuition fee is 12,000 shekels.')]); print('related:', round(float(s[0]),2), ' unrelated:', round(float(s[1]),2)); assert s[0] > s[1]"
if ($LASTEXITCODE -ne 0) { Write-Host "The model did not load. Check the internet connection and try again." -ForegroundColor Red; exit 1 }

Env-Set "RERANKER_MODEL" $model
Write-Host ""
Write-Host "Re-ranker installed and turned on (RERANKER_MODEL=$model in .env)." -ForegroundColor Green
Write-Host "Next: restart the bot (close its window and run start.bat), then in the dashboard:"
Write-Host "  Learning and testing -> 'Report only' : the report gets a column 'with re-ranker' next to before/after."
