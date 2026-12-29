#!/usr/bin/env bash
# Installs the bot on a fresh Linux server (Ubuntu 24.04, Debian 12 or newer) and keeps it running:
# it starts when the server starts and comes back after a crash. /update works as before.
#
#   With the line that the bot gives for /server, the old bot moves here with its users and keys:
#     curl -fsSL https://raw.githubusercontent.com/diyorbek-khisabiddinov/editorbot/main/install.sh | sudo bash -s -- CODE
#   Without a code: a new, empty bot; the bot's token is asked for.
#
# Safe to run again: it goes on where it stopped.
set -Eeuo pipefail

REPO="${EDITORBOT_REPO:-https://github.com/diyorbek-khisabiddinov/editorbot.git}"
BRANCH="${EDITORBOT_BRANCH:-main}"
DIR=/opt/editorbot
USER_NAME=editorbot
CODE="${1:-}"
SERVICE=editorbot
LOG=/var/log/editorbot-install.log

say() { printf '\n\033[1m%s\033[0m\n' "$*"; }
fail() { printf '\n❌ %s\n' "$*" >&2; exit 1; }
trap 'printf "\n❌ To'\''xtab qoldi (%s-qator). Shu buyruqni qayta yuboring; yana to'\''xtasa, %s faylidagi oxirgi qatorlarni ko'\''ring:\n" "$LINENO" "$LOG" >&2; tail -n 5 "$LOG" >&2 || true' ERR

# Everything in one function: a download that breaks off half-way then runs nothing.
main() {
  [ "$(id -u)" = 0 ] || fail "Buyruq boshida sudo bo'lsin."
  command -v apt-get >/dev/null && command -v systemctl >/dev/null || fail "Ubuntu 24.04 (yoki Debian 12) server kerak."
  : >>"$LOG"; chmod 600 "$LOG"

  say "1/5 Kerakli dasturlar o'rnatilyapti (2-3 daqiqa)..."
  export DEBIAN_FRONTEND=noninteractive NEEDRESTART_MODE=a
  # A fresh server often installs its own updates first: wait for it instead of failing.
  apt-get -o DPkg::Lock::Timeout=900 update -q >>"$LOG" 2>&1
  apt-get -o DPkg::Lock::Timeout=900 install -y -q git ffmpeg python3 python3-venv ca-certificates curl tzdata procps >>"$LOG" 2>&1
  python3 -c 'import sys; sys.exit(sys.version_info < (3, 11))' || fail "Python 3.11 yoki yangisi kerak. Serverni Ubuntu 24.04 bilan oching."

  # Speech recognition without the AI services needs memory; swap keeps the bot alive then.
  local mem_mb; mem_mb=$(awk '/MemTotal/ {print int($2/1024)}' /proc/meminfo)
  if [ "$mem_mb" -lt 12000 ] && [ -z "$(swapon --show --noheadings 2>/dev/null)" ] && [ ! -e /swapfile ] \
     && [ "$(df --output=avail -m / | tail -1)" -gt 20000 ]; then
    if fallocate -l 4G /swapfile && chmod 600 /swapfile && mkswap /swapfile >>"$LOG" 2>&1 && swapon /swapfile 2>>"$LOG"; then
      grep -q '^/swapfile ' /etc/fstab || echo '/swapfile none swap sw 0 0' >>/etc/fstab
    else
      rm -f /swapfile  # not allowed on some servers
    fi
  fi

  say "2/5 Bot yuklanyapti..."
  id "$USER_NAME" >/dev/null 2>&1 || useradd --system --create-home --home-dir "/var/lib/$USER_NAME" --shell /usr/sbin/nologin "$USER_NAME"
  if [ ! -d "$DIR/.git" ]; then
    [ ! -e "$DIR" ] || [ -z "$(ls -A "$DIR")" ] || fail "$DIR papkasi band."
    install -d -o "$USER_NAME" -g "$USER_NAME" -m 750 "$DIR"
    as_bot git clone -q --branch "$BRANCH" "$REPO" "$DIR" >>"$LOG" 2>&1
  elif ! systemctl is-active -q "$SERVICE"; then
    as_bot git -C "$DIR" pull -q --ff-only >>"$LOG" 2>&1 || true  # a running bot updates itself with /update
  fi

  say "3/5 Kutubxonalar o'rnatilyapti (2-5 daqiqa)..."
  [ -x "$DIR/.venv/bin/python" ] || as_bot python3 -m venv "$DIR/.venv" >>"$LOG" 2>&1
  as_bot "$DIR/.venv/bin/python" -m pip install -q --disable-pip-version-check -r "$DIR/requirements.txt" >>"$LOG" 2>&1

  say "4/5 Bot ma'lumotlari..."
  if [ -n "$CODE" ]; then
    systemctl stop "$SERVICE" 2>/dev/null || true
    as_bot "$DIR/.venv/bin/python" "$DIR/server_move.py" fetch "$CODE" || exit 1
  elif [ ! -f "$DIR/.env" ]; then
    new_bot
  fi

  say "5/5 Bot yoqilyapti..."
  service_file >"/etc/systemd/system/$SERVICE.service"
  systemctl daemon-reload
  systemctl enable -q "$SERVICE" 2>>"$LOG"
  local since; since=$(date '+%Y-%m-%d %H:%M:%S')
  systemctl restart "$SERVICE"
  for _ in $(seq 1 60); do
    sleep 2
    if [[ "$(journalctl -u "$SERVICE" --since "$since" -o cat 2>/dev/null)" == *"Bot polling started"* ]]; then
      say "✅ Bot shu serverda ishlayapti va server qayta yonsa, o'zi yonadi. Telegram'da botga /start yuborib ko'ring."
      echo "Mini App uchun botga bir marta /camera yuboring: server yangi manzil oladi."
      return
    fi
    systemctl is-active -q "$SERVICE" || break
  done
  journalctl -u "$SERVICE" --since "$since" -o cat 2>/dev/null | tail -n 15 >&2
  fail "Bot hali yonmadi. Yuqoridagi qatorlarni nusxalab, chatga yuboring."
}

as_bot() { (cd "/var/lib/$USER_NAME" && exec runuser -u "$USER_NAME" -- env HOME="/var/lib/$USER_NAME" "$@"); }

new_bot() {
  local token=""
  echo "Kod berilmadi, shuning uchun yangi, bo'sh bot o'rnatiladi: eski foydalanuvchilar va balanslar bo'lmaydi."
  echo "Eski bot ko'chsin desangiz, Ctrl+C bosing va botga /server yuboring."
  { read -rsp "@BotFather bergan token (yozilganda ko'rinmaydi): " token </dev/tty; } 2>/dev/tty || fail "Token kerak."
  echo
  [[ "$token" =~ ^[0-9]{5,}:[A-Za-z0-9_-]{30,}$ ]] || fail "Token to'liq emas."
  (umask 077; awk -v t="$token" '/^BOT_TOKEN=/ {print "BOT_TOKEN=" t; next} {print}' "$DIR/.env.example" >"$DIR/.env")
  chown "$USER_NAME:$USER_NAME" "$DIR/.env"
  # The token was typed here on purpose: from now on this server is the bot's home (home.py).
  as_bot mkdir -p "$DIR/data"
  as_bot sh -c 'echo "{}" >"$1"' _ "$DIR/data/claim.json"
}

service_file() {
  cat <<UNIT
[Unit]
Description=Editor bot (Telegram video editing)
After=network-online.target
Wants=network-online.target
StartLimitIntervalSec=0

[Service]
User=$USER_NAME
WorkingDirectory=$DIR
ExecStart=$DIR/.venv/bin/python $DIR/run.py
# run.py starts the bot again after /update, /restart and a crash; this is for run.py itself. It ends
# without an error only when the bot must stay off here (stopped by hand, or moved elsewhere).
Restart=on-failure
RestartSec=10
# One video that needs too much memory must not take the whole service down.
OOMPolicy=continue
TimeoutStopSec=90
KillMode=mixed
Environment=PYTHONUNBUFFERED=1 TZ=Asia/Almaty PATH=$DIR/.venv/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
NoNewPrivileges=true
PrivateTmp=true
ProtectSystem=full

[Install]
WantedBy=multi-user.target
UNIT
}

main "$@"
