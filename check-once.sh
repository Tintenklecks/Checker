#!/usr/bin/env bash
# Checks every endpoint of a config file once and exits — for cron, no Docker needed.
#
# Usage:   ./check-once.sh [config.json]      (default: urls.json next to this script)
# Cron:    */5 * * * * /path/to/Checker/check-once.sh urls.watchdog.json >> /path/to/Checker/check-once.log 2>&1
#
# On the first run it creates a local .venv and installs requirements.txt.
# Set PYTHON=/path/to/python3 if cron's python3 is not the one you want (needs 3.9+).
set -euo pipefail

DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$DIR"

PYTHON="${PYTHON:-python3}"
if [ ! -f .venv/.installed ]; then
  "$PYTHON" -m venv .venv
  .venv/bin/pip install --quiet --disable-pip-version-check -r requirements.txt
  touch .venv/.installed
fi

exec .venv/bin/python checker.py --once --config "${1:-urls.json}"
