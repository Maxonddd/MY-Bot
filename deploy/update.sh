#!/usr/bin/env bash
# Smart Website ChatBot - update the server to the newest code of the product branch.
#
#   sudo /opt/chatbot/deploy/update.sh            update, restart, check
#   sudo /opt/chatbot/deploy/update.sh --check    only show whether there is something new
#
# 1. a backup  2. git pull  3. packages, only when the requirements changed  4. restart
# 5. /health must answer with the new version within 2 minutes; if not, the previous code comes back by itself.
# Scans that were running continue after the restart. New database columns are added on start and are
# harmless to the previous code, so going back never needs a database restore.
set -euo pipefail

APP_DIR=${APP_DIR:-/opt/chatbot}
BRANCH=${BRANCH:-product}
SERVICE=chatbot
HEALTH=http://127.0.0.1:8080/health
HEALTH_TRIES=${HEALTH_TRIES:-60}   # every 2 seconds
say() { echo "[update $(date '+%T')] $*"; }
die() { echo "[update] ERROR: $*" >&2; exit 1; }

[ "$(id -u)" = 0 ] || die "run with sudo"
cd "$APP_DIR"
[ -z "$(git status --porcelain --untracked-files=no)" ] || die "files of the code were changed on the server (git status): put them in git, not here"

git fetch -q origin "$BRANCH"
old=$(git rev-parse HEAD)
new=$(git rev-parse "origin/$BRANCH")
if [ "$old" = "$new" ]; then
  say "already up to date ($(git log -1 --format='%h %s'))"
  exit 0
fi
say "new on $BRANCH:"
git log --oneline "$old..$new" | head -n 20
[ "${1:-}" = "--check" ] && exit 0

version_of() { grep -oE '__version__ = "[^"]+"' app/__init__.py | cut -d'"' -f2; }
install_packages() {
  .venv/bin/pip install -q --disable-pip-version-check -r requirements.txt -r requirements-browser.txt
  # a new Playwright may need its own Chromium build (nothing is downloaded when it is already there)
  PLAYWRIGHT_BROWSERS_PATH=/var/lib/chatbot/ms-playwright .venv/bin/python -m playwright install chromium
  chmod -R a+rX /var/lib/chatbot/ms-playwright
}
healthy() { # expected version
  for _ in $(seq 1 "$HEALTH_TRIES"); do
    got=$(curl -fsS --max-time 3 "$HEALTH" 2>/dev/null \
          | python3 -c 'import json,sys; print(json.load(sys.stdin).get("version",""))' 2>/dev/null || true)
    [ "$got" = "$1" ] && return 0
    sleep 2
  done
  return 1
}

say "backup first..."
bash "$APP_DIR/deploy/backup.sh"

git merge -q --ff-only "origin/$BRANCH" || die "cannot move forward to origin/$BRANCH (git log); nothing was changed"
want=$(version_of)
.venv/bin/python -m compileall -q app >/dev/null || true
if ! git diff --quiet "$old" "$new" -- requirements.txt requirements-browser.txt; then
  say "the requirements changed: installing packages..."
  install_packages
fi

say "restarting (version $want)..."
systemctl restart "$SERVICE"
if healthy "$want"; then
  say "done: version $want is running."
  exit 0
fi

say "the new version did not answer /health: going back to ${old:0:10}"
journalctl -u "$SERVICE" -n 40 --no-pager || true
git reset -q --hard "$old"
if ! git diff --quiet "$old" "$new" -- requirements.txt requirements-browser.txt; then
  install_packages
fi
systemctl restart "$SERVICE"
if healthy "$(version_of)"; then
  die "the update failed and was undone; the previous version runs again. Details: journalctl -u $SERVICE"
fi
die "the update failed and the previous version does not answer either: journalctl -u $SERVICE -n 200, and restore.sh"
