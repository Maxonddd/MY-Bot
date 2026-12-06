#!/usr/bin/env bash
# Smart Website ChatBot - a backup of everything the server cannot rebuild by itself.
#
#   sudo /opt/chatbot/deploy/backup.sh            (the timer runs it every night; update.sh runs it first)
#
# What is in it:
#   chatbot.db   a live copy made by SQLite itself (".backup"). Copying the file while the server writes
#                to it (WAL mode) can give a broken copy, so the file itself is never copied.
#   data/        everything else in it: access.key (WITHOUT IT the two-step secrets and the ID lists cannot be
#                read, and every admin is locked out), the bots (data/sites), the restart notes.
#   .env         the API key, the admin token and the settings.
# Settings: /etc/chatbot/backup.conf (how many to keep, encryption, a copy outside this server).
# Alerts: BACKUP_PING_URL in /opt/chatbot/.env (a healthchecks.io check): pinged when the backup starts, when it
# succeeds and when it fails. If no ping arrives on time (the server is down, the timer stopped), you get an email.
set -euo pipefail
umask 077

APP_DIR=${APP_DIR:-/opt/chatbot}
CONF=${CONF:-/etc/chatbot/backup.conf}
BACKUP_DIR=/var/backups/chatbot
KEEP_DAILY=7
KEEP_WEEKLY=4
WEEKLY_DAY=7            # 1 = Monday ... 7 = Sunday
AGE_RECIPIENT=""        # an age public key (age1...): the archive is encrypted, the private key stays elsewhere
RCLONE_REMOTE=""        # e.g. b2:my-bucket/chatbot - a copy outside this server
BACKUP_PING_URL=""      # e.g. https://hc-ping.com/<uuid>; usually set in .env (read below)
# shellcheck source=/dev/null
[ -f "$CONF" ] && . "$CONF"
if [ -z "$BACKUP_PING_URL" ] && [ -f "$APP_DIR/.env" ]; then
  BACKUP_PING_URL=$(grep -E '^BACKUP_PING_URL=' "$APP_DIR/.env" | tail -n1 | cut -d= -f2- | tr -d '"'"'"' \r' || true)
fi

say() { echo "[backup $(date '+%F %T')] $*"; }
die() { say "ERROR: $*" >&2; exit 1; }

# healthchecks.io: /start, then the plain address (success) or /fail, with the last lines as the message
LOG=$(mktemp)
exec > >(tee -a "$LOG") 2>&1
ping_hc() { # suffix ("", /start, /fail)
  [ -n "$BACKUP_PING_URL" ] || return 0
  case "$BACKUP_PING_URL" in https://*) ;; *) echo "BACKUP_PING_URL must start with https://" >&2; return 0 ;; esac
  curl -fsS -m 10 --retry 3 -o /dev/null --data-binary "$(tail -n 20 "$LOG")" "$BACKUP_PING_URL$1" || \
    echo "could not reach $BACKUP_PING_URL (the backup itself is not affected)" >&2
}
finish() {
  code=$?
  if [ "$code" = 0 ]; then ping_hc ""; else ping_hc "/fail"; fi
  rm -f "$LOG"
}
trap finish EXIT
ping_hc "/start"

command -v sqlite3 >/dev/null || die "sqlite3 is not installed (apt-get install sqlite3)"
DATA="$APP_DIR/data"
[ -d "$DATA" ] || die "$DATA does not exist"

# The database file, from DATABASE_URL in .env (sqlite:///./data/chatbot.db by default)
url=$(grep -E '^DATABASE_URL=' "$APP_DIR/.env" 2>/dev/null | tail -n1 | cut -d= -f2- || true)
db=${url#sqlite:///}
[ -n "$url" ] && [ "$db" != "$url" ] || db="./data/chatbot.db"
case "$db" in /*) ;; *) db="$APP_DIR/${db#./}" ;; esac
[ -f "$db" ] || die "the database $db does not exist"

mkdir -p "$BACKUP_DIR/daily" "$BACKUP_DIR/weekly"
work=$(mktemp -d)
trap 'rm -rf "$work"; finish' EXIT
mkdir -p "$work/chatbot/data"

say "copying the database (live)..."
sqlite3 "$db" ".timeout 30000" ".backup '$work/chatbot/chatbot.db'"
check=$(sqlite3 "$work/chatbot/chatbot.db" "PRAGMA integrity_check;")
[ "$check" = "ok" ] || die "the copy failed the integrity check: $check"

# The rest of data/, without the database files (the copy above is the database)
tar -C "$DATA" --exclude='*.db' --exclude='*.db-wal' --exclude='*.db-shm' --exclude='*.db-journal' \
    -cf - . | tar -C "$work/chatbot/data" -xf -
[ -f "$work/chatbot/data/access.key" ] || say "WARNING: data/access.key is missing (a new server makes it on first start)"
[ -f "$APP_DIR/.env" ] && cp -p "$APP_DIR/.env" "$work/chatbot/env"
git -C "$APP_DIR" rev-parse --verify -q HEAD > "$work/chatbot/code-version.txt" 2>/dev/null || true
basename "$db" > "$work/chatbot/db-name.txt"

stamp=$(date +%F_%H%M%S)
name="chatbot_$stamp.tar.gz"
tar -C "$work" -czf "$work/$name" chatbot
if [ -n "$AGE_RECIPIENT" ]; then
  command -v age >/dev/null || die "AGE_RECIPIENT is set but age is not installed (apt-get install age)"
  age -r "$AGE_RECIPIENT" -o "$work/$name.age" "$work/$name"
  rm -f "$work/$name"
  name="$name.age"
fi
mv "$work/$name" "$BACKUP_DIR/daily/$name"
say "saved $BACKUP_DIR/daily/$name ($(du -h "$BACKUP_DIR/daily/$name" | cut -f1))"

if [ "$(date +%u)" = "$WEEKLY_DAY" ]; then
  cp -p "$BACKUP_DIR/daily/$name" "$BACKUP_DIR/weekly/$name"
fi

# Keep the newest KEEP_DAILY / KEEP_WEEKLY
prune() { # folder, how many
  find "$1" -maxdepth 1 -type f -name 'chatbot_*' -printf '%T@ %p\n' | sort -rn | tail -n +"$(( $2 + 1 ))" \
    | cut -d' ' -f2- | while IFS= read -r old; do rm -f -- "$old"; done
}
prune "$BACKUP_DIR/daily" "$KEEP_DAILY"
prune "$BACKUP_DIR/weekly" "$KEEP_WEEKLY"

# A backup that lives only on this server is lost with it
if [ -n "$RCLONE_REMOTE" ]; then
  command -v rclone >/dev/null || die "RCLONE_REMOTE is set but rclone is not installed"
  # sync: the copy keeps the same daily/weekly files as here (old ones leave there too)
  rclone sync "$BACKUP_DIR" "$RCLONE_REMOTE" --include 'chatbot_*' && say "copied to $RCLONE_REMOTE"
else
  say "note: no RCLONE_REMOTE in $CONF, so this backup exists only on this server"
fi
