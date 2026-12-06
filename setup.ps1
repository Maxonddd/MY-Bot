# Smart Website ChatBot - one-time setup for a new Windows computer.
# Installs Python and Ollama if missing, downloads the AI models, creates .env,
# installs the packages, checks the AI connection, adds a desktop shortcut and starts the bot.
#
# Run from PowerShell:
#   powershell -ExecutionPolicy Bypass -File "$HOME\smart-website-chatbot\setup.ps1"
#
# Safe to run again: existing .env, scans (data) and connected sites (config\sites) are kept.

$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $root

function Step($text) { Write-Host ""; Write-Host "==> $text" -ForegroundColor Cyan }
function Ok($text) { Write-Host "    OK: $text" -ForegroundColor Green }
function Warn($text) { Write-Host "    ! $text" -ForegroundColor Yellow }
function Fail($text) {
    Write-Host ""; Write-Host "SETUP STOPPED: $text" -ForegroundColor Red
    Write-Host "Send a screenshot of this window." -ForegroundColor Red
    Read-Host "Press Enter to close"; exit 1
}
function Refresh-Path {
    $env:Path = [Environment]::GetEnvironmentVariable("Path", "Machine") + ";" + [Environment]::GetEnvironmentVariable("Path", "User")
}

# Files extracted from a downloaded zip can be marked as "from the internet"; unblock them.
Get-ChildItem -Path $root -Recurse -File | Unblock-File -ErrorAction SilentlyContinue

# ---------------------------------------------------------------- Python
function Find-Python {
    $candidates = @()
    $cmd = Get-Command python -ErrorAction SilentlyContinue
    if ($cmd -and $cmd.Source -notmatch "WindowsApps") { $candidates += $cmd.Source }
    $candidates += Get-ChildItem "$env:LOCALAPPDATA\Programs\Python\Python3*\python.exe" -ErrorAction SilentlyContinue | Sort-Object FullName -Descending | ForEach-Object { $_.FullName }
    $candidates += Get-ChildItem "$env:ProgramFiles\Python3*\python.exe" -ErrorAction SilentlyContinue | Sort-Object FullName -Descending | ForEach-Object { $_.FullName }
    foreach ($p in $candidates) {
        try {
            $v = (& $p --version 2>&1) | Out-String
            if ($v -match "Python 3\.(\d+)" -and [int]$Matches[1] -ge 10) { return $p }
        } catch {}
    }
    return $null
}

Step "Python"
$py = Find-Python
if (-not $py) {
    Warn "Python not found, installing Python 3.13 (a few minutes)..."
    $winget = Get-Command winget -ErrorAction SilentlyContinue
    if ($winget) {
        & winget install -e --id Python.Python.3.13 --scope user --silent --accept-package-agreements --accept-source-agreements `
            --override "/quiet InstallAllUsers=0 PrependPath=1 Include_launcher=1"
    } else {
        $installer = Join-Path $env:TEMP "python-3.13.1-amd64.exe"
        Invoke-WebRequest "https://www.python.org/ftp/python/3.13.1/python-3.13.1-amd64.exe" -OutFile $installer -UseBasicParsing
        Start-Process $installer -ArgumentList "/quiet InstallAllUsers=0 PrependPath=1 Include_launcher=1" -Wait
    }
    Refresh-Path
    $py = Find-Python
    if (-not $py) { Fail "Python installation did not finish. Install it from https://www.python.org (tick 'Add python.exe to PATH') and run this setup again." }
}
Ok ((& $py --version 2>&1) | Out-String).Trim()

# ---------------------------------------------------------------- Ollama
function Find-Ollama {
    $cmd = Get-Command ollama -ErrorAction SilentlyContinue
    if ($cmd) { return $cmd.Source }
    $p = "$env:LOCALAPPDATA\Programs\Ollama\ollama.exe"
    if (Test-Path $p) { return $p }
    return $null
}
function Ollama-Up {
    try { Invoke-WebRequest "http://localhost:11434/api/version" -UseBasicParsing -TimeoutSec 3 | Out-Null; return $true } catch { return $false }
}

Step "Ollama (runs the AI models on this computer)"
$ollama = Find-Ollama
if (-not $ollama) {
    Warn "Ollama not found, installing..."
    Invoke-RestMethod https://ollama.com/install.ps1 | Invoke-Expression
    Refresh-Path
    $ollama = Find-Ollama
    if (-not $ollama) { Fail "Ollama installation did not finish. Install it from https://ollama.com and run this setup again." }
}
if (-not (Ollama-Up)) {
    Start-Process $ollama -ArgumentList "serve" -WindowStyle Hidden
    for ($i = 0; $i -lt 30 -and -not (Ollama-Up); $i++) { Start-Sleep -Seconds 1 }
    if (-not (Ollama-Up)) { Fail "Ollama is installed but not running. Open the Ollama app from the Start menu and run this setup again." }
}
Ok "Ollama is running"

# ---------------------------------------------------------------- answers: local GPU or Gemini
$hasNvidia = $false
try { $hasNvidia = [bool](Get-CimInstance Win32_VideoController | Where-Object { $_.Name -match "NVIDIA" }) } catch {}
$geminiKey = ""
$envExists = Test-Path (Join-Path $root ".env")
if (-not $envExists -and -not $hasNvidia) {
    Write-Host ""
    Warn "No NVIDIA graphics card found: a local answering model would be very slow here."
    Write-Host "    Paste a Google Gemini API key to answer with Gemini (free key: https://aistudio.google.com),"
    $geminiKey = (Read-Host "    or just press Enter to use the local model anyway").Trim()
}

Step "Downloading AI models (first time only, several GB)"
& $ollama pull bge-m3
if ($LASTEXITCODE -ne 0) { Fail "Could not download the bge-m3 model. Check the internet connection and run this setup again." }
Ok "bge-m3 (understanding the site text)"
if (-not $geminiKey) {
    & $ollama pull aya-expanse:8b
    if ($LASTEXITCODE -ne 0) { Fail "Could not download the aya-expanse:8b model. Check the internet connection and run this setup again." }
    Ok "aya-expanse:8b (writing the answers)"
    # The bot's own copy with a larger context window (Hebrew needs it; see tools\ollama-hebrew.ps1)
    $mf = Join-Path $env:TEMP "chatbot-he.Modelfile"
    "FROM aya-expanse:8b`nPARAMETER num_ctx 8192`nPARAMETER temperature 0.2`nPARAMETER top_p 0.9`nPARAMETER repeat_penalty 1.1" | Set-Content -Path $mf -Encoding ascii
    & $ollama create chatbot-he -f $mf
    if ($LASTEXITCODE -ne 0) { Fail "Could not create the chatbot-he model." }
    Ok "chatbot-he (aya-expanse with room for Hebrew passages)"
}

# ---------------------------------------------------------------- .env
Step "Settings file (.env)"
if ($envExists) {
    Ok ".env already exists, kept as is"
} else {
    if ($geminiKey) {
        $answers = @(
            "LLM_PROVIDER=openai",
            "OPENAI_API_KEY=$geminiKey",
            "OPENAI_BASE_URL=https://generativelanguage.googleapis.com/v1beta/openai",
            "OPENAI_MODEL=gemini-3.5-flash-lite",
            "LLM_REASONING_EFFORT=low"
        )
    } else {
        $answers = @(
            "LLM_PROVIDER=openai",
            "OPENAI_API_KEY=ollama",
            "OPENAI_BASE_URL=http://localhost:11434/v1",
            "OPENAI_MODEL=chatbot-he",
            "LLM_REASONING_EFFORT="
        )
    }
    # a long random master password for this computer (it signs in only on the server's own computer)
    $adminToken = -join ((48..57) + (65..90) + (97..122) | Get-Random -Count 32 | ForEach-Object { [char]$_ })
    $lines = @("PUBLIC_BASE_URL=http://localhost:8080", "ADMIN_TOKEN=$adminToken", "") + $answers + @(
        "",
        "EMBEDDING_PROVIDER=openai",
        "OPENAI_EMBEDDING_MODEL=bge-m3",
        "EMBEDDING_BASE_URL=http://localhost:11434/v1",
        "EMBEDDING_API_KEY=ollama"
    )
    # UTF-8 without BOM, so the first line is read correctly
    [IO.File]::WriteAllText((Join-Path $root ".env"), ($lines -join "`r`n") + "`r`n", (New-Object Text.UTF8Encoding($false)))
    Ok ".env created"
}

# ---------------------------------------------------------------- packages
Step "Python packages (first time takes a few minutes)"
$venvPy = Join-Path $root ".venv\Scripts\python.exe"
if (-not (Test-Path $venvPy)) {
    & $py -m venv .venv
    if ($LASTEXITCODE -ne 0) { Fail "Could not create the virtual environment." }
}
& $venvPy -m pip install --disable-pip-version-check -q -r requirements.txt
if ($LASTEXITCODE -ne 0) { Fail "Package installation failed. Check the internet connection and run this setup again." }
Copy-Item requirements.txt .venv\requirements.installed -Force   # start.bat will not reinstall

Step "Page reader: Crawl4AI + Chromium (reads pages like a visitor sees them, about 200 MB)"
& $venvPy -m pip install --disable-pip-version-check -q -r requirements-browser.txt
if ($LASTEXITCODE -eq 0) {
    & $venvPy -m playwright install chromium
    if ($LASTEXITCODE -eq 0) {
        Copy-Item requirements-browser.txt .venv\requirements-browser.installed -Force
        Ok "Crawl4AI and Chromium installed"
    } else { Write-Host "  Chromium could not be downloaded: scans use plain downloads. start.bat retries." -ForegroundColor Yellow }
} else { Write-Host "  Crawl4AI could not be installed: scans use plain downloads. start.bat retries." -ForegroundColor Yellow }
Ok "packages installed"

# Windows Smart App Control / application control can block compiled package files (.pyd).
Step "Checking that Windows allows the packages to run"
# Windows PowerShell 5.1 turns anything a program writes to stderr (even a harmless warning)
# into an error when it is captured, so capture with errors not stopping the script.
$prevPref = $ErrorActionPreference; $ErrorActionPreference = "Continue"
$probeText = (& $venvPy -W ignore -c "import app, numpy, lxml.etree, pydantic_core, yaml, sqlalchemy.orm, httpx, trafilatura, pypdf, uvicorn, fastapi; print('ok')" 2>&1 | Out-String)
$probeCode = $LASTEXITCODE
$ErrorActionPreference = $prevPref
if ($probeCode -ne 0) {
    Write-Host $probeText
    if ($probeText -match "DLL load failed|blocked|0x800711C7|4551") {
        Write-Host ""
        Write-Host "Windows blocked one of the package files above (Smart App Control or an application control policy)." -ForegroundColor Red
        Write-Host "Fix: Start > 'Windows Security' > 'App & browser control' > 'Smart App Control settings' > Off," -ForegroundColor Yellow
        Write-Host "then run this setup again. (On a work/school computer, ask the IT department instead.)" -ForegroundColor Yellow
        Read-Host "Press Enter to close"; exit 1
    }
    Fail "Some packages could not be loaded (details above)."
}
Ok "all packages load"

# ---------------------------------------------------------------- check
Step "Checking the AI connection"
$prevPref = $ErrorActionPreference; $ErrorActionPreference = "Continue"
& $venvPy -m app.cli check-ai
$checkCode = $LASTEXITCODE
$ErrorActionPreference = $prevPref
if ($checkCode -ne 0) { Warn "The check above failed. The bot will still start; send a screenshot of the check." }

# ---------------------------------------------------------------- shortcut + start
Step "Desktop shortcut"
try {
    $desktop = [Environment]::GetFolderPath("Desktop")
    $lnk = (New-Object -ComObject WScript.Shell).CreateShortcut((Join-Path $desktop "ChatBot.lnk"))
    $lnk.TargetPath = Join-Path $root "start.bat"
    $lnk.WorkingDirectory = $root
    $lnk.Description = "Start Smart Website ChatBot"
    $lnk.Save()
    Ok "ChatBot shortcut added to the desktop"
} catch { Warn "Could not create the shortcut. Start the bot with start.bat in $root" }

Write-Host ""
Write-Host "Setup finished. Starting the bot: the browser opens by itself." -ForegroundColor Green
Write-Host "Admin panel: http://localhost:8080/admin/  (password: change-me)"
Write-Host "Next time just double-click the ChatBot shortcut on the desktop."
Start-Process (Join-Path $root "start.bat") -WorkingDirectory $root
