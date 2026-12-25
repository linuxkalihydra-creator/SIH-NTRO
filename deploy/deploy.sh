#!/usr/bin/env bash
# Puts the committed version of this project online as a view-only demo (Linux with systemd; asks for sudo).
#
#   bash deploy/deploy.sh            install it, or update it after a commit
#   bash deploy/deploy.sh --link     print the links again
#   bash deploy/deploy.sh --remove   take it offline and delete it, with the captures that were uploaded to it
#
# What runs, and how to get a permanent address: docs/deployment.md
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."

APP=/srv/bitcoin-platform
SETTINGS=/etc/bitcoin-platform.env
UNITS=(bitcoin-platform.service bitcoin-tunnel.service)
API=http://127.0.0.1:8088/api
CLOUDFLARED=2026.12.2
CLOUDFLARED_SHA256=758796d8fdea3c095a6899865e50a7a80b99d12d63a6e0e881ac14dcb1da51c2   # linux-amd64

say() { printf '\033[1m==>\033[0m %s\n' "$*"; }
key() { sudo sed -n 's/^ADMIN_KEY=//p' "$SETTINGS"; }
owner() { curl -fsS --cookie "admin_key=$(key)" -H 'Content-Type: application/json' "$@"; }
field() { python3 -c 'import json, sys; value = json.load(sys.stdin)
for name in sys.argv[1].split("."): value = value[name]
print(value)' "$1"; }

wait_for() {  # seconds, command: until the command succeeds
  local left=$1; shift
  until "$@" >/dev/null 2>&1; do
    [ "$((left--))" -gt 0 ] || { echo "Gave up waiting. See: journalctl -u ${UNITS[0]} -u ${UNITS[1]}" >&2; return 1; }
    sleep 1
  done
}
address() { curl -fsS http://127.0.0.1:20241/quicktunnel | field hostname | grep .; }

links() {
  wait_for 60 address
  local host; host=$(address)
  # a new name takes a minute or two until it is known everywhere; a link that does not work yet is no use
  wait_for 240 curl -fsS -m 10 "https://$host/api/health" || return
  say "For everybody (view only):  https://$host/"
  say "For you (may change things; keep it to yourself):  https://$host/unlock?key=$(key)"
}

case "${1:-}" in
  "") ;;
  --link) links; exit ;;
  --remove)
    sudo systemctl disable --now "${UNITS[@]}" || true
    sudo rm -rf "$APP" "$SETTINGS" /var/lib/bitcoin-platform /var/lib/private/bitcoin-platform "${UNITS[@]/#//etc/systemd/system/}"
    sudo systemctl daemon-reload
    say "The demo is offline and removed."; exit ;;
  *) echo "Unknown option: $1" >&2; exit 2 ;;
esac

[ -x .venv/bin/python ] || { echo "Start the platform once with 'bash run.sh', which installs what it needs." >&2; exit 1; }

if ! command -v cloudflared >/dev/null; then
  [ "$(uname -m)" = x86_64 ] || { echo "Install cloudflared for $(uname -m) first: https://github.com/cloudflare/cloudflared/releases" >&2; exit 1; }
  say "Installing cloudflared $CLOUDFLARED"
  download=$(mktemp)
  curl -fsSL -o "$download" "https://github.com/cloudflare/cloudflared/releases/download/$CLOUDFLARED/cloudflared-linux-amd64"
  echo "$CLOUDFLARED_SHA256  $download" | sha256sum --check --quiet
  sudo install -m 755 "$download" /usr/local/bin/cloudflared
  rm -f "$download"
fi

say "Copying version $(git rev-parse --short HEAD) to $APP"
sudo rm -rf "$APP"
sudo install -d -m 755 "$APP" "$APP/.venv"
git archive HEAD backend frontend/dist data/geoip data/synthetic/transactions.csv data/synthetic/seed_wallets.txt | sudo tar -x -C "$APP" --no-same-owner
sudo test -s "$SETTINGS" || echo "ADMIN_KEY=$(python3 -c 'import secrets; print(secrets.token_urlsafe(18))')" | sudo install -m 600 /dev/stdin "$SETTINGS"
python_home=$(.venv/bin/python -c 'import sys; print(sys.base_prefix)')
# A private Python (run.sh, uv) lies below /home, which the service does not see; it is reached through a link next to it.
case "$python_home" in /home/*|/root/*) python_home=$(dirname "$python_home") ;; esac
for unit in "${UNITS[@]}"; do sed "s|@VENV@|$PWD/.venv|; s|@PYTHON@|$python_home|g" "deploy/$unit" | sudo install -m 644 /dev/stdin "/etc/systemd/system/$unit"; done
sudo systemctl daemon-reload
sudo systemctl enable --quiet "${UNITS[@]}"
sudo systemctl restart "${UNITS[0]}"
sudo systemctl start "${UNITS[1]}"   # not restarted: that would change the public address
wait_for 60 curl -fsS "$API/health"

if [ "$(curl -fsS "$API/datasets")" = "[]" ]; then
  say "Preparing the example: a replay with its alerts, then the analysis visitors see first (about four minutes)"
  example=$(owner -X POST "$API/datasets/example")
  id=$(field dataset_id <<<"$example")
  seeds=$(python3 -c 'import json, sys; print(json.dumps(json.load(sys.stdin)["seed_wallets"]))' <<<"$example")
  replay=$(owner -X POST "$API/monitor" -d "{\"mode\": \"replay\", \"dataset_id\": \"$id\", \"interval_seconds\": 0, \"seed_wallets\": $seeds}" | field dataset_id)
  finished() { [ "$(curl -fsS "$API/monitor/$replay" | field state)" = finished ] && [ "$(curl -fsS "$API/datasets/$replay" | field status)" = ready ]; }
  wait_for 600 finished
  owner -X POST "$API/analyze" -d "{\"dataset_id\": \"$id\", \"seed_wallets\": $seeds}" >/dev/null
  sudo systemctl restart "${UNITS[0]}"   # gives back the memory that the analyses took
  wait_for 60 curl -fsS "$API/health"
fi
for id in $(curl -fsS "$API/datasets" | python3 -c 'import json, sys; print(*(item["dataset_id"] for item in json.load(sys.stdin)))'); do
  curl -fsS -o /dev/null "$API/overview?dataset_id=$id" || true   # read from disk now, so that the first visitor does not wait
done
links
