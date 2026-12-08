#!/usr/bin/env bash
# Daily job: fetch new finalized GSC days, then diagnose pages and post new problems to Telegram.
#
# classify runs even if ingest reported failed days: its own coverage check refuses any property
# whose window is incomplete, so one bad property doesn't block the reports for the others.
# Exits non-zero if either step failed, so systemd/cron can flag the run.
set -uo pipefail

cd "$(dirname "$0")/.."
PYTHON="${PYTHON:-.venv/bin/python}"

"$PYTHON" manage.py gsc_ingest
ingest=$?

"$PYTHON" manage.py gsc_classify --notify
classify=$?

exit $(( ingest != 0 || classify != 0 ))
