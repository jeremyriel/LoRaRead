#!/usr/bin/env bash
# LoRaRead 1-click launcher (Linux / macOS)
set -e
cd "$(dirname "$0")"

PY=""
for c in python3 python; do
  if command -v "$c" >/dev/null 2>&1 && "$c" -c 'import sys; sys.exit(0 if sys.version_info>=(3,11) else 1)' 2>/dev/null; then PY="$c"; break; fi
done
if [ -z "$PY" ]; then echo "[LoRaRead] Python 3.11+ not found. Install it first."; exit 1; fi

if [ ! -x .venv/bin/python ]; then
  echo "[LoRaRead] Creating virtual environment..."
  "$PY" -m venv .venv
  FIRSTRUN=1
fi
VPY=.venv/bin/python

REQHASH=$("$VPY" -c "import hashlib;print(hashlib.sha256(open('requirements.txt','rb').read()).hexdigest())")
OLDHASH=$(cat .venv/.req_hash 2>/dev/null || true)
if [ "$REQHASH" != "$OLDHASH" ]; then
  echo "[LoRaRead] Installing dependencies..."
  "$VPY" -m pip install --upgrade pip >/dev/null
  if ! "$VPY" -m pip install -r requirements.txt; then
    echo "[LoRaRead] Dependency install failed. Try Python 3.12: delete .venv and re-run."
    exit 1
  fi
  echo "$REQHASH" > .venv/.req_hash
fi

# First run: one-click launcher with the LoRaRead icon (macOS: LoRaRead.app in ~/Applications + Desktop)
if [ -n "$FIRSTRUN" ] && [ "$(uname)" = "Darwin" ]; then
  echo "[LoRaRead] Creating LoRaRead.app (Applications and Desktop)..."
  "$VPY" -m loraread --install-shortcut || true
fi

# Linux: serial access usually needs the 'dialout' (Debian/Ubuntu) or 'uucp' (Arch) group.
if [ "$(uname)" = "Linux" ] && ! id -nG | grep -qwE 'dialout|uucp'; then
  echo "[LoRaRead] Note: you may need serial permissions:  sudo usermod -aG dialout $USER  (then log out/in)"
fi

echo "[LoRaRead] Starting... (Ctrl+C to stop)"
exec "$VPY" -m loraread "$@"
