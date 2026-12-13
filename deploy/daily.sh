#!/usr/bin/env bash
# Daily job: runs `manage.py gsc_daily`, which in one process does
#   1. fetch new finalized GSC days        (gsc_ingest)
#   2. fetch the last ~10 days of hours    (gsc_ingest_hourly; GSC drops older hours for good)
#   3. diagnose pages, post new problems   (gsc_classify --notify)
#   4. flag surges, post new flags         (gsc_surges --notify)
# and posts one Telegram alert if any step failed. Every step runs even if an earlier one failed.
# Exits non-zero on any failure, so systemd/cron can flag the run.
set -euo pipefail

cd "$(dirname "$0")/.."
PYTHON="${PYTHON:-.venv/bin/python}"

exec "$PYTHON" manage.py gsc_daily
