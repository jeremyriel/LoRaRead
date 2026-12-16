#!/usr/bin/env bash
# LoRaRead 1-click launcher for macOS (double-click in Finder).
# First time: chmod +x run_loraread.command   (or right-click > Open)
cd "$(dirname "$0")"
exec bash ./run_loraread.sh "$@"
