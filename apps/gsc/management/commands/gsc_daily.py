"""
The daily job: ingest, hourly ingest, classify (posting new problems), surge flags (posting new
flags), then a Telegram alert if anything failed. Run by deploy/daily.sh from the systemd timer.

Exits non-zero if any step failed, so systemd records the run as failed too. A run skipped because
another one holds the lock exits 0. The work itself is apps.gsc.services.pipeline.run_daily.
"""

from django.core.management.base import BaseCommand, CommandError

from apps.gsc.services.pipeline import run_daily


class Command(BaseCommand):
    help = "Run the daily GSC pipeline and alert on Telegram if anything failed."

    def handle(self, *args, **opts):
        report = run_daily()
        if report is None:
            self.stdout.write("Another run is active; exiting.")
            return

        for step in report.steps:
            counts = " · ".join(f"{k} {v:,}" for k, v in step.counts.items())
            status = "ok" if step.ok else f"{step.failure_count} failure(s)"
            self.stdout.write(f"{step.step}: {status}" + (f" · {counts}" if counts else ""))
        for step, failure in report.failures:
            self.stderr.write(f"{step}: {failure}")

        if not report.ok:
            alert = "alert sent to Telegram" if report.alert_sent else "alert NOT sent"
            raise CommandError(f"gsc_daily had {len(report.failures)} failure(s); {alert}.")
