#!/usr/bin/env bash
# Smart Website ChatBot - install (first time) and start the server on macOS / Linux.
set -e
cd "$(dirname "$0")"
if [ ! -x .venv/bin/python ]; then
  echo "[1/3] Creating a virtual environment..."
  python3 -m venv .venv
fi
if ! cmp -s requirements.txt .venv/requirements.installed; then
  echo "[2/3] Installing packages (first time only)..."
  .venv/bin/python -m pip install --disable-pip-version-check -q -r requirements.txt
  cp requirements.txt .venv/requirements.installed
fi
# Optional page reader (Crawl4AI + Chromium): without it scans use plain downloads.
if ! cmp -s requirements-browser.txt .venv/requirements-browser.installed; then
  echo "Installing the page reader (Crawl4AI + Chromium, once)..."
  if .venv/bin/python -m pip install --disable-pip-version-check -q -r requirements-browser.txt && \
     .venv/bin/python -m playwright install chromium; then
    cp requirements-browser.txt .venv/requirements-browser.installed
  else
    echo "  Could not install the page reader: scans use plain downloads."
  fi
fi
[ -f .env ] || { cp .env.example .env; echo "Created .env with default settings."; }
PORT=$(.venv/bin/python -c "from app.config import get_settings; from urllib.parse import urlparse; print(urlparse(get_settings().public_base_url).port or 8080)")
echo "[3/3] Starting the server on http://localhost:$PORT (Ctrl+C to stop)"

OPEN=--open
while true; do
  set +e
  .venv/bin/python -m app.cli serve --port "$PORT" $OPEN
  code=$?
  set -e
  [ "$code" = "3" ] || exit "$code"
  echo "===== Restarting with the new version. Scans and AI learning continue from where they stopped. ====="
  OPEN=--no-open
  if ! cmp -s requirements.txt .venv/requirements.installed; then
    .venv/bin/python -m pip install --disable-pip-version-check -q -r requirements.txt && cp requirements.txt .venv/requirements.installed
  fi
done
