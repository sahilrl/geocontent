"""
Run GSC ingestion across properties: the daily reports (with the per-day IngestionLog ledger) and
the hourly data. Moved out of the gsc_ingest / gsc_ingest_hourly commands unchanged.

The caller holds ingest_lock() and passes the GSC service in, so the daily pipeline can take the
lock once and build the client once for all of its steps.
"""

from datetime import date, timedelta

import structlog
from django.db import transaction
from django.utils import timezone
from googleapiclient.errors import HttpError

from apps.gsc.ingest.base import (
    FINAL_LAG_DAYS, INGEST_WINDOW_DAYS, ROW_CAP, Report, ensure_earliest_date, gsc_today,
)
from apps.gsc.ingest.hourly import HOURLY_DAYS, ingest_hourly
from apps.gsc.models import GscProperty, IngestionLog
from apps.gsc.services.results import StepResult, for_each_property

log = structlog.get_logger(__name__)

_ACCESS_DENIED = frozenset({401, 403})  # auth / permission: the SA can't read this property


class StopProperty(Exception):
    """Raised to abandon the rest of a property's days after an access error."""


def run_ingest(service, props, reports: list[Report], *, force: bool = False,
               since: date | None = None, until: date | None = None) -> StepResult:
    """Ingest every report day not yet done for each property. Each failed day is one Failure.

    Days already logged as SUCCESS are skipped unless force. Failed days stay in the ledger and
    are retried on the next run.
    """
    hard_end = gsc_today() - timedelta(days=FINAL_LAG_DAYS)
    end = min(hard_end, until) if until else hard_end

    window_start = gsc_today() - timedelta(days=INGEST_WINDOW_DAYS)
    warnings = []
    if (since and since < window_start) or (until and until < window_start):
        log.warning("gsc_ingest_range_clamped", window_start=window_start.isoformat())
        warnings.append(f"--since/--until reach before GSC's ingest window; days before "
                        f"{window_start.isoformat()} are skipped.")

    def one(prop, result):
        _ingest_property(service, reports, prop, window_start, end, since, force, result)

    result = for_each_property("gsc_ingest", props, one, event="gsc_ingest_property_failed")
    result.warnings = warnings
    return result


def run_hourly(service, props, days: int = HOURLY_DAYS) -> StepResult:
    """Fetch the last `days` of hourly data per property. counts["rows"] = rows stored."""

    def one(prop, result):
        stored = ingest_hourly(service, prop, days)
        log.info("gsc_ingest_hourly", property=prop.site_url, rows=stored)
        result.add("rows", stored)

    return for_each_property("gsc_ingest_hourly", props, one)


def _ingest_property(service, reports: list[Report], prop: GscProperty, window_start: date, end: date,
                     since: date | None, force: bool, result: StepResult) -> None:
    try:
        earliest = ensure_earliest_date(service, prop)
    except HttpError as exc:
        # No day/report context yet, so property-level events stay in structlog (like no-data
        # and stopped below), not the per-task IngestionLog ledger.
        if exc.resp.status in _ACCESS_DENIED:
            log.warning("gsc_ingest_property_stopped", property=prop.site_url)
        else:
            log.error("gsc_ingest_property_failed", property=prop.site_url, error=str(exc))
        result.fail(prop, exc)
        return
    if earliest is None:
        log.info("gsc_ingest_no_data", property=prop.site_url)
        return

    # GSC serves only a rolling ~16-month window. Never walk days older than it, even when a
    # once-discovered earliest_available_date has since aged out: those days come back empty,
    # and persisting that would wipe stored history or log false zero-row successes.
    start = max(earliest, window_start)
    if since:
        start = max(start, since)
    try:
        for report in reports:
            # Load the already-ingested days in one query and skip them in memory, instead of a
            # get_or_create per day: a run then only touches new (or previously failed) days
            # rather than re-walking the property's whole history every time. force ignores it.
            done = set() if force else _done_days(prop, report, start, end)
            for day in _daterange(start, end):
                if day in done:
                    continue
                _ingest_day(service, report, prop, day, force, result)
    except StopProperty:
        # Access error mid-run: the failures already recorded stay (this day's included); stop here.
        log.warning("gsc_ingest_property_stopped", property=prop.site_url)


def _done_days(prop: GscProperty, report: Report, start: date, end: date) -> set[date]:
    """Days in [start, end] already ingested successfully for this property/report/search type."""
    return set(
        IngestionLog.objects.filter(
            property=prop, report=report.report, search_type=report.search_type,
            status=IngestionLog.Status.SUCCESS,
            data_date__gte=start, data_date__lte=end,
        ).values_list("data_date", flat=True)
    )


def _ingest_day(service, report: Report, prop: GscProperty, day: date, force: bool,
                result: StepResult) -> None:
    ilog, _ = IngestionLog.objects.get_or_create(
        property=prop, data_date=day, search_type=report.search_type, report=report.report,
    )
    if ilog.status == IngestionLog.Status.SUCCESS and not force:
        return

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
        _record_error(ilog, prop, report, day, exc, result)
        if exc.resp.status in _ACCESS_DENIED:  # stop hammering a property we can't read
            raise StopProperty from exc
        return
    except Exception as exc:  # record and keep going; the run reports failure at the end
        _record_error(ilog, prop, report, day, exc, result)
        return

    log.info("gsc_ingest_day", property=prop.site_url, report=str(report.report),
             date=day.isoformat(), rows=ilog.row_count, hit_row_cap=hit_cap)
    result.add("days")
    result.add("rows", ilog.row_count)


def _record_error(ilog: IngestionLog, prop, report, day, exc, result: StepResult) -> None:
    ilog.status = IngestionLog.Status.ERROR
    ilog.error_message = str(exc)
    ilog.finished_at = timezone.now()
    ilog.save(update_fields=["status", "error_message", "finished_at", "updated_at"])
    log.error("gsc_ingest_failed", property=prop.site_url, report=str(report.report),
              date=day.isoformat(), error=str(exc))
    result.fail(prop, exc, report=str(report.report), day=day)


def _daterange(start: date, end: date):
    day = start
    while day <= end:
        yield day
        day += timedelta(days=1)
