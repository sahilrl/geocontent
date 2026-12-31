"""
Shared machinery for GSC ingestion: the Report plug point, GSC pagination, the
cross-process run lock, and earliest-date discovery.

Each report (pages, queries, totals, …) subclasses Report and is registered in
apps/gsc/ingest/__init__.py; the gsc_ingest command drives them all the same way.
"""

from abc import ABC, abstractmethod
from contextlib import contextmanager
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from django.db import connection

from apps.gsc.ingest.rows import ApiRow, DateRow, GscRow
from apps.gsc.models import GscProperty, IngestionLog, Page, SearchType, md5

PAGE_SIZE = 25_000          # GSC rowLimit ceiling per request
ROW_CAP = 50_000            # GSC exposes at most 50k rows/day/search-type; beyond this the tail is lost
FINAL_LAG_DAYS = 3          # GSC finalizes a day ~3 days later; never fetch more recent days
MAX_LOOKBACK_DAYS = 495     # cover GSC's full rolling 16-month window when probing for the first date
# Oldest day ingestion will walk. GSC's 16-month window is ~485-487 days, so the probe's 495 would
# reach days GSC no longer serves: they come back empty, and persist() would wipe their stored rows
# (on --force or a retry) or log false zero-row successes. Stay safely inside the window instead.
INGEST_WINDOW_DAYS = 480
_LOCK_KEY = 0x6773_6301     # fixed key for pg_advisory_lock ("gsc" + 1)

# GSC buckets its date dimension in Pacific Time (PST/PDT), not the server's timezone. Use the
# IANA zone, not a fixed offset, so the PST<->PDT (DST) switch is handled for us per date.
GSC_TZ = ZoneInfo("America/Los_Angeles")


def gsc_today() -> date:
    """Today in GSC's reporting timezone (Pacific), so day boundaries line up with GSC's."""
    return datetime.now(GSC_TZ).date()


def query_all_with_metadata(service, site_url: str, body: dict) -> tuple[list[ApiRow], dict]:
    """Run one Search Analytics query, paging with startRow until the rows run out.

    Also returns the first page's `metadata` (e.g. `firstIncompleteHour` for hourly_all queries
    grouped by hour), or {} when GSC sends none.
    """
    rows: list[ApiRow] = []
    metadata: dict | None = None
    start = 0
    while True:
        resp = (
            service.searchanalytics()
            .query(siteUrl=site_url, body={**body, "rowLimit": PAGE_SIZE, "startRow": start})
            .execute(num_retries=5)
        )
        if metadata is None:
            metadata = resp.get("metadata") or {}
        batch = resp.get("rows", [])
        rows.extend(batch)
        if len(batch) < PAGE_SIZE:
            return rows, metadata
        start += PAGE_SIZE


def query_all(service, site_url: str, body: dict) -> list[ApiRow]:
    """Run one Search Analytics query, paging with startRow until the rows run out."""
    return query_all_with_metadata(service, site_url, body)[0]


def query_rows_with_metadata[R: GscRow](service, site_url: str, body: dict,
                                        row_cls: type[R]) -> tuple[list[R], dict]:
    """query_all_with_metadata with `row_cls.DIMENSIONS` as the request's dimensions, parsed.

    `body` must not set "dimensions": the row class owns them, so the order the API answers in is
    always the order the parser reads.
    """
    if "dimensions" in body:
        raise ValueError("query_rows sets dimensions from the row class; don't pass them in body")
    if row_cls.DIMENSIONS:
        body = {**body, "dimensions": list(row_cls.DIMENSIONS)}
    raw, metadata = query_all_with_metadata(service, site_url, body)
    return [row_cls.from_api(r) for r in raw], metadata


def query_rows[R: GscRow](service, site_url: str, body: dict, row_cls: type[R]) -> list[R]:
    """query_all with `row_cls.DIMENSIONS` as the request's dimensions, parsed into `row_cls`."""
    return query_rows_with_metadata(service, site_url, body, row_cls)[0]


@contextmanager
def ingest_lock():
    """Hold a Postgres advisory lock so two runs never overlap. No-op off Postgres (e.g. test sqlite)."""
    if connection.vendor != "postgresql":
        yield True
        return
    with connection.cursor() as cur:
        cur.execute("SELECT pg_try_advisory_lock(%s)", [_LOCK_KEY])
        acquired = cur.fetchone()[0]
    try:
        yield acquired
    finally:
        if acquired:
            with connection.cursor() as cur:
                cur.execute("SELECT pg_advisory_unlock(%s)", [_LOCK_KEY])


def ensure_earliest_date(service, prop: GscProperty) -> date | None:
    """Return prop.earliest_available_date, discovering and storing it on first need.

    GSC has no endpoint for the first date with data, so probe the date dimension across the
    16-month window and take the minimum. Returns None if the property has no data at all.
    """
    if prop.earliest_available_date:
        return prop.earliest_available_date

    today = gsc_today()
    rows = query_rows(service, prop.site_url, {
        "startDate": (today - timedelta(days=MAX_LOOKBACK_DAYS)).isoformat(),
        "endDate": (today - timedelta(days=FINAL_LAG_DAYS)).isoformat(),
        "type": "web",
        "dataState": "final",
    }, DateRow)
    if not rows:
        return None

    earliest = min(row.day for row in rows)
    prop.earliest_available_date = earliest
    prop.save(update_fields=["earliest_available_date", "updated_at"])
    return earliest


def upsert_pages(prop: GscProperty, urls: set[str]) -> dict[str, int]:
    """Create any missing Page rows for `prop` and return {url: page_id} for all `urls`."""
    hashes = {url: md5(url) for url in urls}
    known = set(
        Page.objects.filter(property=prop, url_hash__in=hashes.values())
        .values_list("url_hash", flat=True)
    )
    # bulk_create bypasses Page.save(), so url_hash is set here by hand.
    missing = [
        Page(property=prop, url=url, url_hash=h)
        for url, h in hashes.items() if h not in known
    ]
    if missing:
        Page.objects.bulk_create(missing, ignore_conflicts=True)

    id_by_hash = dict(
        Page.objects.filter(property=prop, url_hash__in=hashes.values())
        .values_list("url_hash", "id")
    )
    lost = [url for url, h in hashes.items() if h not in id_by_hash]
    if lost:
        # ignore_conflicts can skip a row for a reason other than "already exists" (another
        # constraint, or a concurrent delete); fail with the url instead of a bare KeyError.
        raise RuntimeError(f"Page rows missing after upsert for {prop.site_url}: {lost[:5]}")
    # Key by url so callers don't hash each url a second time on the hot path.
    return {url: id_by_hash[h] for url, h in hashes.items()}


class Report[R: GscRow](ABC):
    """One GSC report. Fetch is a pure API read; persist replaces a day's rows in the DB.

    R is the row class the report's query parses into (see apps/gsc/ingest/rows.py).
    """

    report: IngestionLog.Report
    search_type: str = SearchType.WEB

    @abstractmethod
    def fetch(self, service, site_url: str, day: date) -> list[R]:
        """Parsed GSC rows for a single finalized day."""

    @abstractmethod
    def persist(self, prop: GscProperty, day: date, rows: list[R]) -> None:
        """Replace this day's rows for this property with `rows`."""
