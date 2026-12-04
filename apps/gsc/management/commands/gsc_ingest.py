"""
Ingest Google Search Console data for active properties.

Built for cron/systemd: no prompts, a single advisory lock so runs never overlap, and a
non-zero exit if any day fails (the rest still get ingested and recorded). Every report runs
through one loop; --report narrows it to one.
"""

from datetime import date, timedelta

import structlog
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone
from googleapiclient.errors import HttpError

from apps.gsc.ingest import REPORTS
from apps.gsc.ingest.base import (
    FINAL_LAG_DAYS, INGEST_WINDOW_DAYS, ROW_CAP, Report, ensure_earliest_date, gsc_today, ingest_lock,
)
from apps.gsc.models import GscProperty, IngestionLog
from apps.gsc.services.cred import get_service

log = structlog.get_logger(__name__)

_ACCESS_DENIED = frozenset({401, 403})  # auth / permission: the SA can't read this property


class StopProperty(Exception):
    """Raised to abandon the rest of a property's days after an access error."""


class Command(BaseCommand):
    help = "Ingest Google Search Console data for active properties."

    def add_arguments(self, parser):
        parser.add_argument("--report", choices=sorted(REPORTS), action="append",
                            help="Report to run (repeatable); default runs all implemented.")
        parser.add_argument("--property", dest="site_url", help="Limit to one property's site_url.")
        parser.add_argument("--force", action="store_true", help="Refetch days already marked success.")
        parser.add_argument("--since", type=date.fromisoformat, help="Lower bound date (ISO).")
        parser.add_argument("--until", type=date.fromisoformat, help="Upper bound date (ISO).")

    def handle(self, *args, **opts):
        reports = [REPORTS[name]() for name in (opts["report"] or sorted(REPORTS))]
        with ingest_lock() as acquired:
            if not acquired:
                self.stdout.write("Another gsc_ingest run is active; exiting.")
                return
            failures = self._run(reports, opts)
        if failures:
            raise CommandError(f"gsc_ingest finished with {failures} failed day(s).")

    def _run(self, reports: list[Report], opts) -> int:
        service = get_service()
        properties = GscProperty.objects.filter(is_active=True)
        if opts["site_url"]:
            properties = properties.filter(site_url=opts["site_url"])

        hard_end = gsc_today() - timedelta(days=FINAL_LAG_DAYS)
        end = min(hard_end, opts["until"]) if opts["until"] else hard_end

        window_start = gsc_today() - timedelta(days=INGEST_WINDOW_DAYS)
        if (opts["since"] and opts["since"] < window_start) or (opts["until"] and opts["until"] < window_start):
            msg = (f"--since/--until reach before GSC's ingest window; days before "
                   f"{window_start.isoformat()} are skipped.")
            log.warning("gsc_ingest_range_clamped", window_start=window_start.isoformat())
            self.stderr.write(msg)

        failures = 0
        for prop in properties:
            try:
                failures += self._ingest_property(service, reports, prop, window_start, end, opts)
            except Exception as exc:  # one property's surprise error must not sink the others
                log.error("gsc_ingest_property_failed", property=prop.site_url, error=str(exc))
                failures += 1
        return failures

    def _ingest_property(
        self, service, reports: list[Report], prop: GscProperty, window_start: date, end: date, opts,
    ) -> int:
        try:
            earliest = ensure_earliest_date(service, prop)
        except HttpError as exc:
            # No day/report context yet, so property-level events stay in structlog (like no-data
            # and stopped below), not the per-task IngestionLog ledger.
            if exc.resp.status in _ACCESS_DENIED:
                log.warning("gsc_ingest_property_stopped", property=prop.site_url)
            else:
                log.error("gsc_ingest_property_failed", property=prop.site_url, error=str(exc))
            return 1
        if earliest is None:
            log.info("gsc_ingest_no_data", property=prop.site_url)
            return 0

        # GSC serves only a rolling ~16-month window. Never walk days older than it, even when a
        # once-discovered earliest_available_date has since aged out: those days come back empty,
        # and persisting that would wipe stored history or log false zero-row successes.
        start = max(earliest, window_start)
        if opts["since"]:
            start = max(start, opts["since"])
        failures = 0
        try:
            for report in reports:
                # Load the already-ingested days in one query and skip them in memory, instead of a
                # get_or_create per day: a run then only touches new (or previously failed) days
                # rather than re-walking the property's whole history every time. --force ignores it.
                done = set() if opts["force"] else self._done_days(prop, report, start, end)
                for day in _daterange(start, end):
                    if day in done:
                        continue
                    failures += self._ingest_day(service, report, prop, day, opts["force"])
        except StopProperty:
            # Access error mid-run: keep the failures already counted, add this day, stop here.
            failures += 1
            log.warning("gsc_ingest_property_stopped", property=prop.site_url)
        return failures

    def _done_days(self, prop: GscProperty, report: Report, start: date, end: date) -> set[date]:
        """Days in [start, end] already ingested successfully for this property/report/search type."""
        return set(
            IngestionLog.objects.filter(
                property=prop, report=report.report, search_type=report.search_type,
                status=IngestionLog.Status.SUCCESS,
                data_date__gte=start, data_date__lte=end,
            ).values_list("data_date", flat=True)
        )

    def _ingest_day(self, service, report: Report, prop: GscProperty, day: date, force: bool) -> int:
        ilog, _ = IngestionLog.objects.get_or_create(
            property=prop, data_date=day, search_type=report.search_type, report=report.report,
        )
        if ilog.status == IngestionLog.Status.SUCCESS and not force:
            return 0

        ilog.status = IngestionLog.Status.PENDING
        ilog.started_at = timezone.now()
        ilog.error_message = None
        ilog.save(update_fields=["status", "started_at", "error_message", "updated_at"])

        try:
            rows = report.fetch(service, prop.site_url, day)  # network call: no transaction held
            hit_cap = len(rows) >= ROW_CAP
            with transaction.atomic():
                report.persist(prop, day, rows)
                ilog.status = IngestionLog.Status.SUCCESS
                ilog.row_count = len(rows)
                ilog.hit_row_cap = hit_cap
                ilog.finished_at = timezone.now()
                ilog.save(update_fields=[
                    "status", "row_count", "hit_row_cap", "finished_at", "updated_at",
                ])
        except HttpError as exc:
            self._record_error(ilog, prop, report, day, exc)
            if exc.resp.status in _ACCESS_DENIED:  # stop hammering a property we can't read
                raise StopProperty from exc
            return 1
        except Exception as exc:  # record and keep going; the run exits non-zero at the end
            self._record_error(ilog, prop, report, day, exc)
            return 1

        log.info("gsc_ingest_day", property=prop.site_url, report=str(report.report),
                 date=day.isoformat(), rows=ilog.row_count, hit_row_cap=hit_cap)
        return 0

    def _record_error(self, ilog: IngestionLog, prop, report, day, exc) -> None:
        ilog.status = IngestionLog.Status.ERROR
        ilog.error_message = str(exc)
        ilog.finished_at = timezone.now()
        ilog.save(update_fields=["status", "error_message", "finished_at", "updated_at"])
        log.error("gsc_ingest_failed", property=prop.site_url, report=str(report.report),
                  date=day.isoformat(), error=str(exc))


def _daterange(start: date, end: date):
    day = start
    while day <= end:
        yield day
        day += timedelta(days=1)
