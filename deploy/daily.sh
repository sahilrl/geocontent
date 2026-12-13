#!/usr/bin/env bash
# Daily job:
#   1. fetch new finalized GSC days        (gsc_ingest)
#   2. fetch the last ~10 days of hours    (gsc_ingest_hourly; GSC drops older hours for good)
#   3. diagnose pages, post new problems   (gsc_classify --notify)
#   4. flag surges, post new flags         (gsc_surges --notify)
#
# Every step runs even if an earlier one failed: classify refuses properties with incomplete data
# on its own, and one bad property shouldn't block the others' reports. Exits non-zero if any
# step failed, so systemd/cron can flag the run.
set -uo pipefail

cd "$(dirname "$0")/.."
PYTHON="${PYTHON:-.venv/bin/python}"

status=0
for step in "gsc_ingest" "gsc_ingest_hourly" "gsc_classify --notify" "gsc_surges --notify"; do
    # shellcheck disable=SC2086  # step holds a command and its flags
    "$PYTHON" manage.py $step || status=1
done
exit $status
