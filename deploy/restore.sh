#!/usr/bin/env bash
# Smart Website ChatBot - bring a backup back.
#
#   sudo /opt/chatbot/deploy/restore.sh /var/backups/chatbot/daily/chatbot_2026-12-07_033000.tar.gz
#   sudo /opt/chatbot/deploy/restore.sh backup.tar.gz.age --identity /root/age-key.txt   (an encrypted one)
#   sudo /opt/chatbot/deploy/restore.sh backup.tar.gz --with-env    (also the .env of the backup: a new server)
#
# Before anything is replaced, the current state is backed up (so a restore can be undone the same way).
# Then: the server stops, data/ is replaced, the server starts and must answer /health.
set -euo pipefail
umask 077

APP_DIR=${APP_DIR:-/opt/chatbot}
SERVICE=chatbot
APP_USER=${APP_USER:-chatbot}
say() { echo "[restore] $*"; }
die() { echo "[restore] ERROR: $*" >&2; exit 1; }

[ "$(id -u)" = 0 ] || die "run with sudo"
archive=${1:-}
[ -n "$archive" ] && [ -f "$archive" ] || die "usage: restore.sh <backup file> [--identity key.txt] [--with-env]"
shift
identity="" with_env=0
while [ $# -gt 0 ]; do
  case "$1" in
    --identity) identity=${2:-}; shift 2 ;;
    --with-env) with_env=1; shift ;;
    *) die "unknown option $1" ;;
  esac
done

work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
plain="$archive"
if [[ "$archive" == *.age ]]; then
  command -v age >/dev/null || die "age is not installed (apt-get install age)"
  [ -n "$identity" ] || die "an encrypted backup: add --identity <the age private key file>"
  age -d -i "$identity" -o "$work/backup.tar.gz" "$archive"
  plain="$work/backup.tar.gz"
fi
# Only what a backup holds: refuse absolute paths and ".." before extracting anything
if tar -tzf "$plain" | grep -qE '(^/|(^|/)\.\.(/|$))'; then
  die "the archive has unsafe paths"
fi
tar -C "$work" -xzf "$plain"
src="$work/chatbot"
[ -f "$src/chatbot.db" ] || die "this is not a chatbot backup (no chatbot.db inside)"
check=$(sqlite3 "$src/chatbot.db" "PRAGMA integrity_check;")
[ "$check" = "ok" ] || die "the database in the backup failed the integrity check: $check"
db_name=$(cat "$src/db-name.txt" 2>/dev/null || echo chatbot.db)
[ -f "$src/data/access.key" ] || say "WARNING: no access.key in the backup: two-step sign-in must be set up again"
[ -f "$src/code-version.txt" ] && say "the backup was made with code $(cut -c1-10 "$src/code-version.txt")"

say "backing up the current state first..."
if [ -f "$APP_DIR/data/$db_name" ]; then
  bash "$APP_DIR/deploy/backup.sh" || die "could not back up the current state; nothing was changed"
fi

say "stopping the server..."
systemctl stop "$SERVICE"
started=0
put_back_on_failure() {
  if [ "$started" = 0 ]; then
    echo "[restore] something failed: starting the server again" >&2
    systemctl start "$SERVICE" || true
  fi
}
trap 'put_back_on_failure; rm -rf "$work"' EXIT

rm -f "$APP_DIR/data/$db_name" "$APP_DIR/data/$db_name-wal" "$APP_DIR/data/$db_name-shm"
mkdir -p "$APP_DIR/data"
# replace the rest of data/ with the backup's (bots, access.key, notes)
find "$APP_DIR/data" -mindepth 1 -maxdepth 1 ! -name "$db_name" -exec rm -rf -- {} +
cp -a "$src/data/." "$APP_DIR/data/"
cp "$src/chatbot.db" "$APP_DIR/data/$db_name"
if [ "$with_env" = 1 ] && [ -f "$src/env" ]; then
  cp "$src/env" "$APP_DIR/.env"
  say ".env restored from the backup"
fi
chown -R "$APP_USER:$APP_USER" "$APP_DIR/data"
[ -f "$APP_DIR/.env" ] && chown "$APP_USER:$APP_USER" "$APP_DIR/.env" && chmod 600 "$APP_DIR/.env"

say "starting the server..."
systemctl start "$SERVICE"
started=1
for _ in $(seq 1 60); do
  if curl -fsS --max-time 3 http://127.0.0.1:8080/health >/dev/null 2>&1; then
    say "done: the server answers. Sign in to the dashboard and check the bots."
    exit 0
  fi
  sleep 2
done
die "the server did not answer /health in 2 minutes: journalctl -u $SERVICE -n 100"
