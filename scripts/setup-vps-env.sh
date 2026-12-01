#!/usr/bin/env bash
set -euo pipefail

APP_DIR="$HOME/Holm"
mkdir -p "$APP_DIR"
ENV_FILE="$APP_DIR/.env"

if [[ -e "$ENV_FILE" ]]; then
  read -r -p "Holm .env already exists. Replace it? [y/N] " answer
  [[ "$answer" == "y" || "$answer" == "Y" ]] || {
    echo "Kept existing configuration."
    exit 0
  }
fi

read -r -s -p "Telegram bot token: " TELEGRAM_TOKEN
printf '\n'
[[ -n "$TELEGRAM_TOKEN" ]] || { echo "Telegram token is required."; exit 1; }

read -r -p "Allowed Telegram chat IDs (comma-separated): " CHAT_IDS
[[ "$CHAT_IDS" =~ ^-?[0-9]+(,-?[0-9]+)*$ ]] || {
  echo "Chat IDs must be numeric and comma-separated."
  exit 1
}

read -r -s -p "Twelve Data read-only API key (optional, Enter to skip): " FX_KEY
printf '\n'
read -r -s -p "Finnhub read-only news API key (optional, Enter to skip): " NEWS_KEY
printf '\n'

umask 077
TEMP_FILE="$ENV_FILE.tmp"
{
  printf 'HOLM_TELEGRAM_TOKEN=%s\n' "$TELEGRAM_TOKEN"
  printf 'HOLM_TELEGRAM_CHAT_IDS=%s\n' "$CHAT_IDS"
  printf 'HOLM_SCAN_INTERVAL_SECONDS=60\n'
  printf 'HOLM_FX_SCAN_INTERVAL_SECONDS=3600\n'
  printf 'HOLM_NEWS_SCAN_INTERVAL_SECONDS=900\n'
  printf 'HOLM_STATE_DB_PATH=/data/holm-state.sqlite3\n'
  printf 'HOLM_MIN_SIGNAL_SCORE=75\n'
  printf 'HOLM_FX_API_KEY=%s\n' "$FX_KEY"
  printf 'HOLM_NEWS_API_KEY=%s\n' "$NEWS_KEY"
} > "$TEMP_FILE"
chmod 600 "$TEMP_FILE"
mv -f "$TEMP_FILE" "$ENV_FILE"
unset TELEGRAM_TOKEN CHAT_IDS FX_KEY NEWS_KEY
echo "Holm environment saved securely at $ENV_FILE."
echo "No Binance trading keys are required or accepted."
