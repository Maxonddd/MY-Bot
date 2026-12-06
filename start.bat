@echo off
REM Smart Website ChatBot - double-click to install (first time) and start the server on Windows.
chcp 65001 >nul
cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
  echo [1/3] Creating a virtual environment...
  python -m venv .venv
  if errorlevel 1 (
    echo Python was not found. Install Python 3.10+ from https://www.python.org and tick "Add python.exe to PATH".
    pause
    exit /b 1
  )
)

:deps
fc /b requirements.txt .venv\requirements.installed >nul 2>&1
if errorlevel 1 (
  echo [2/3] Installing packages - first time only, takes a minute or two...
  .venv\Scripts\python.exe -m pip install --disable-pip-version-check -q -r requirements.txt
  if errorlevel 1 (
    echo Package installation failed. Check the internet connection and try again.
    pause
    exit /b 1
  )
  copy /y requirements.txt .venv\requirements.installed >nul
)

REM Reading pages in a hidden browser (Crawl4AI + Chromium). Optional: if it fails, scans use plain downloads.
fc /b requirements-browser.txt .venv\requirements-browser.installed >nul 2>&1
if errorlevel 1 (
  echo [2/3] Installing the page reader ^(Crawl4AI + Chromium, about 200 MB, once^)...
  .venv\Scripts\python.exe -m pip install --disable-pip-version-check -q -r requirements-browser.txt
  if errorlevel 1 (
    echo   Could not install the page reader. Scans will use plain downloads. Run start.bat again later to retry.
  ) else (
    .venv\Scripts\python.exe -m playwright install chromium
    if errorlevel 1 (
      echo   Could not download Chromium. Scans will use plain downloads. Run start.bat again later to retry.
    ) else (
      copy /y requirements-browser.txt .venv\requirements-browser.installed >nul
    )
  )
)

if not exist ".env" (
  copy .env.example .env >nul
  echo Created .env with default settings. Edit it to add API keys or change the port.
)

if not defined OPENFLAG set "OPENFLAG=--open"
echo [3/3] Starting the server. The browser opens by itself when it is ready.
echo Keep this window open while you use the bot. Close it to stop the server.
echo To install a new version without closing this window, run update.bat.
echo.
.venv\Scripts\python.exe -m app.cli serve %OPENFLAG%
if %errorlevel%==3 (
  echo.
  echo ===== Restarting with the new version. Scans and AI learning continue from where they stopped. =====
  echo.
  set "OPENFLAG=--no-open"
  goto deps
)
echo.
echo The server stopped. If you see an error above, send a screenshot.
pause
