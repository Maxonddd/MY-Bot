#!/usr/bin/env bash
# Smart Website ChatBot - set up a fresh Ubuntu 24.04 server (4GB RAM) once.
#
#   sudo DOMAIN=bot.example.com EMAIL=you@example.com bash /opt/chatbot/deploy/setup_vps.sh
#
# Before it: the code is in /opt/chatbot (git clone of the product branch, deploy/README.md step 2) and the
# domain's DNS (an A record) points to this server. Running it again is safe: every step checks first.
#
# Optional: GEMINI_API_KEY (else it asks, without showing it), GEMINI_MODEL, TZ_NAME, SWAP_GB, HARDEN_SSH=0
set -euo pipefail

APP_DIR=/opt/chatbot
APP_USER=chatbot
APP_HOME=/var/lib/chatbot
PORT=8080
DOMAIN=${DOMAIN:-}
EMAIL=${EMAIL:-}
GEMINI_MODEL=${GEMINI_MODEL:-gemini-3.5-flash-lite}
TZ_NAME=${TZ_NAME:-Asia/Jerusalem}
SWAP_GB=${SWAP_GB:-2}
HARDEN_SSH=${HARDEN_SSH:-1}

step() { echo; echo "==== $* ===="; }
say() { echo "  $*"; }
die() { echo "ERROR: $*" >&2; exit 1; }

# ---------------------------------------------------------------- checks
[ "$(id -u)" = 0 ] || die "run with sudo"
. /etc/os-release
[ "${ID:-}" = ubuntu ] || die "made for Ubuntu (this is ${ID:-unknown})"
[ "${VERSION_ID:-}" = 24.04 ] || say "WARNING: made and checked for Ubuntu 24.04 (this is $VERSION_ID)"
[ -n "$DOMAIN" ] || die "DOMAIN is missing: sudo DOMAIN=bot.example.com EMAIL=you@example.com bash $0"
[[ "$DOMAIN" =~ ^[A-Za-z0-9.-]+\.[A-Za-z]{2,}$ ]] || die "DOMAIN=$DOMAIN does not look like a domain name"
[[ "$EMAIL" =~ ^[^@[:space:]]+@[^@[:space:]]+\.[^@[:space:]]+$ ]] || die "EMAIL is missing (for the HTTPS certificate notices)"
[ -f "$APP_DIR/app/__init__.py" ] && [ -d "$APP_DIR/deploy" ] || die "the code is not in $APP_DIR (deploy/README.md, step 2)"

# ---------------------------------------------------------------- system
step "1/11 system packages and security updates"
export DEBIAN_FRONTEND=noninteractive
apt-get update -q
apt-get upgrade -y -q
apt-get install -y -q git curl ca-certificates gnupg sqlite3 python3 python3-venv python3-pip \
    ufw unattended-upgrades age rclone openssl debian-keyring debian-archive-keyring apt-transport-https
dpkg-reconfigure -f noninteractive unattended-upgrades >/dev/null
timedatectl set-timezone "$TZ_NAME"
timedatectl set-ntp true   # two-step sign-in codes depend on the right time
say "time zone $TZ_NAME, automatic security updates on"

step "2/11 swap (${SWAP_GB}GB) for memory peaks during scans"
if swapon --show=NAME --noheadings | grep -q .; then
  say "a swap already exists: $(swapon --show=NAME,SIZE --noheadings | tr '\n' ' ')"
else
  fallocate -l "${SWAP_GB}G" /swapfile
  chmod 600 /swapfile
  mkswap /swapfile >/dev/null
  swapon /swapfile
  grep -q '^/swapfile ' /etc/fstab || echo '/swapfile none swap sw 0 0' >> /etc/fstab
  say "created /swapfile"
fi
cat > /etc/sysctl.d/90-chatbot.conf <<'EOF'
# swap only when memory is really short; keep file caches a bit longer
vm.swappiness=10
vm.vfs_cache_pressure=50
EOF
sysctl -q --system

step "3/11 journal size limit"
mkdir -p /etc/systemd/journald.conf.d
cat > /etc/systemd/journald.conf.d/90-chatbot.conf <<'EOF'
[Journal]
SystemMaxUse=300M
EOF
systemctl restart systemd-journald

# ---------------------------------------------------------------- user and code
step "4/11 the service user ($APP_USER, no login)"
if ! id "$APP_USER" >/dev/null 2>&1; then
  useradd --system --home-dir "$APP_HOME" --create-home --shell /usr/sbin/nologin "$APP_USER"
fi
install -d -m 750 -o "$APP_USER" -g "$APP_USER" "$APP_HOME"
# The code belongs to root, so the service cannot change it; only data/ and logs/ (and .env) are the service's.
chown root:root "$APP_DIR"
find "$APP_DIR" -mindepth 1 -maxdepth 1 ! -name data ! -name logs ! -name .env -exec chown -R root:root {} +
find "$APP_DIR" -mindepth 1 -maxdepth 1 ! -name data ! -name logs ! -name .env -exec chmod -R go-w {} +
install -d -m 750 -o "$APP_USER" -g "$APP_USER" "$APP_DIR/data" "$APP_DIR/logs"
chown -R "$APP_USER:$APP_USER" "$APP_DIR/data" "$APP_DIR/logs"
git config --global --add safe.directory "$APP_DIR" 2>/dev/null || true
say "code: $APP_DIR (root), data: $APP_DIR/data ($APP_USER)"

step "5/11 Python packages"
[ -x "$APP_DIR/.venv/bin/python" ] || python3 -m venv "$APP_DIR/.venv"
"$APP_DIR/.venv/bin/pip" install -q --disable-pip-version-check --upgrade pip
"$APP_DIR/.venv/bin/pip" install -q --disable-pip-version-check -r "$APP_DIR/requirements.txt" \
    -r "$APP_DIR/requirements-browser.txt"
# compiled once here: the service may not write into the code
"$APP_DIR/.venv/bin/python" -m compileall -q "$APP_DIR/app" >/dev/null || true
chmod -R a+rX "$APP_DIR/.venv" "$APP_DIR/app"

step "6/11 Chromium for reading pages like a visitor (Playwright)"
export PLAYWRIGHT_BROWSERS_PATH="$APP_HOME/ms-playwright"
"$APP_DIR/.venv/bin/python" -m playwright install-deps chromium >/dev/null
"$APP_DIR/.venv/bin/python" -m playwright install chromium
chmod -R a+rX "$PLAYWRIGHT_BROWSERS_PATH"

# ---------------------------------------------------------------- settings
step "7/11 settings ($APP_DIR/.env)"
ENV="$APP_DIR/.env"
if [ -f "$ENV" ]; then
  say ".env already exists: left as it is (compare with deploy/env.production by hand)"
else
  key=${GEMINI_API_KEY:-}
  if [ -z "$key" ]; then
    read -r -s -p "  Gemini API key (from a Google Cloud project with billing; not shown): " key; echo
  fi
  [ -n "$key" ] || die "a Gemini API key is needed"
  [[ "$key" =~ ^[A-Za-z0-9_.-]+$ ]] || die "that does not look like an API key (letters, digits, - and _ only)"
  token=$(openssl rand -hex 32)
  sed -e "s|__DOMAIN__|$DOMAIN|g" -e "s|__ADMIN_TOKEN__|$token|" -e "s|__GEMINI_API_KEY__|$key|" \
      -e "s|__GEMINI_MODEL__|$GEMINI_MODEL|" "$APP_DIR/deploy/env.production" > "$ENV"
  unset key token
  say "written (model $GEMINI_MODEL; ADMIN_TOKEN is random)"
fi
chown "$APP_USER:$APP_USER" "$ENV"
chmod 600 "$ENV"
grep -q '__[A-Z_]*__' "$ENV" && die "$ENV still has a __PLACEHOLDER__: fix it and run again"

# ---------------------------------------------------------------- the service
step "8/11 the chatbot service"
install -m 644 "$APP_DIR/deploy/chatbot.service" /etc/systemd/system/chatbot.service
install -m 644 "$APP_DIR/deploy/chatbot-backup.service" /etc/systemd/system/chatbot-backup.service
install -m 644 "$APP_DIR/deploy/chatbot-backup.timer" /etc/systemd/system/chatbot-backup.timer
install -d -m 750 /etc/chatbot
[ -f /etc/chatbot/backup.conf ] || install -m 640 "$APP_DIR/deploy/backup.conf" /etc/chatbot/backup.conf
install -d -m 700 /var/backups/chatbot
chmod 755 "$APP_DIR"/deploy/*.sh
systemctl daemon-reload
systemctl enable --now chatbot.service chatbot-backup.timer
ok=0
for _ in $(seq 1 60); do
  if curl -fsS --max-time 3 "http://127.0.0.1:$PORT/health" >/dev/null 2>&1; then ok=1; break; fi
  sleep 2
done
[ "$ok" = 1 ] || die "the server did not start: journalctl -u chatbot -n 100"
say "running: $(curl -fsS "http://127.0.0.1:$PORT/health")"

# ---------------------------------------------------------------- Caddy (HTTPS)
step "9/11 Caddy (HTTPS for $DOMAIN)"
if ! command -v caddy >/dev/null; then
  curl -1sLf https://dl.cloudsmith.io/public/caddy/stable/gpg.key \
    | gpg --dearmor --yes -o /usr/share/keyrings/caddy-stable-archive-keyring.gpg
  curl -1sLf https://dl.cloudsmith.io/public/caddy/stable/debian.deb.txt > /etc/apt/sources.list.d/caddy-stable.list
  chmod o+r /usr/share/keyrings/caddy-stable-archive-keyring.gpg /etc/apt/sources.list.d/caddy-stable.list
  apt-get update -q
  apt-get install -y -q caddy
fi
sed -e "s|__DOMAIN__|$DOMAIN|g" -e "s|__EMAIL__|$EMAIL|g" -e "s|__PORT__|$PORT|g" \
    "$APP_DIR/deploy/Caddyfile" > /etc/caddy/Caddyfile
install -d -o caddy -g caddy /var/log/caddy
caddy validate --config /etc/caddy/Caddyfile --adapter caddyfile >/dev/null
systemctl enable caddy >/dev/null
systemctl reload-or-restart caddy

# ---------------------------------------------------------------- firewall and ssh
step "10/11 firewall: only ssh, 80 and 443"
ufw default deny incoming >/dev/null
ufw default allow outgoing >/dev/null
ufw allow OpenSSH >/dev/null
ufw allow 80/tcp >/dev/null
ufw allow 443/tcp >/dev/null
ufw allow 443/udp >/dev/null   # HTTP/3
ufw --force enable >/dev/null
ufw status | sed 's/^/  /'

step "11/11 ssh: keys only"
if [ "$HARDEN_SSH" != 1 ]; then
  say "skipped (HARDEN_SSH=0)"
elif ! find /root/.ssh /home/*/.ssh -maxdepth 1 -name authorized_keys -size +0 2>/dev/null | grep -q .; then
  say "SKIPPED: no ssh key is set up on this server, and turning passwords off now would lock you out."
  say "Add your key (ssh-copy-id), then run this script again."
else
  # 01-: sshd keeps the FIRST value it reads, and cloud images ship 50-cloud-init.conf with passwords on
  cat > /etc/ssh/sshd_config.d/01-chatbot.conf <<'EOF'
# Smart Website ChatBot: sign in with an ssh key only
PasswordAuthentication no
KbdInteractiveAuthentication no
PermitRootLogin prohibit-password
EOF
  /usr/sbin/sshd -t || { rm -f /etc/ssh/sshd_config.d/01-chatbot.conf; die "the ssh settings were refused; removed"; }
  systemctl reload ssh 2>/dev/null || systemctl restart ssh
  say "passwords are off; keep this session open and check a new ssh connection in another window"
fi

echo
echo "================================================================"
echo " Done. https://$DOMAIN"
echo
echo " The first admin (asks for a password; two-step sign-in is set up at the first sign-in):"
echo "   cd $APP_DIR && sudo -u $APP_USER .venv/bin/python -m app.cli create-user <name> --role admin"
echo
echo " Then: the dashboard https://$DOMAIN/admin/ , create the bots and scan them again"
echo " (the Gemini embeddings are new, the vectors of the local computer do not move over)."
echo " Backups: every night to /var/backups/chatbot. Set a copy outside this server in /etc/chatbot/backup.conf"
echo " Updates: sudo $APP_DIR/deploy/update.sh"
echo "================================================================"
