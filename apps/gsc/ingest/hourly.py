"""
Hourly GSC data: fetch the last days GSC still serves and replace what's stored for them.

GSC keeps hourly data for about 10 days and keeps revising it, so every run re-fetches the whole
window. Only the days GSC actually returned are replaced: days that have aged out of GSC stay
stored as history instead of being wiped by an empty answer.
"""

from datetime import date, datetime, timedelta

from django.db import transaction
from django.utils import timezone

from apps.gsc.ingest.base import GSC_TZ, gsc_today, query_rows, upsert_pages
from apps.gsc.ingest.rows import HourPageRow, HourRow
from apps.gsc.models import GscProperty, HourlyRow, SearchType

HOURLY_DAYS = 10  # how far back GSC serves hourly data (checked against the API: 9 yes, 14 no)


def fetch_hourly(service, site_url: str, start: date, end: date) -> tuple[list[HourRow], list[HourPageRow]]:
    """(property rows by hour, page rows by hour × page) for [start, end]."""
    body = {"startDate": start.isoformat(), "endDate": end.isoformat(), "type": "web",
            "dataState": "hourly_all"}
    totals = query_rows(service, site_url, body, HourRow)
    pages = query_rows(service, site_url, body, HourPageRow)
    return totals, pages


def _day_start(day: date) -> datetime:
    return datetime(day.year, day.month, day.day, tzinfo=GSC_TZ)


def persist_hourly(prop: GscProperty, totals: list[HourRow], pages: list[HourPageRow]) -> int:
    """Replace stored hours from the first day GSC returned onward. Returns rows stored."""
    rows: list[HourRow | HourPageRow] = [*totals, *pages]
    if not rows:
        return 0  # nothing returned: keep what's stored rather than wipe it
    first_day = min(r.hour.astimezone(GSC_TZ).date() for r in rows)

    now = timezone.now()
    with transaction.atomic():
        HourlyRow.objects.filter(property=prop, search_type=SearchType.WEB,
                                 hour__gte=_day_start(first_day)).delete()
        page_id = upsert_pages(prop, {r.page for r in pages})

        def row(r: HourRow | HourPageRow, page: int | None = None) -> HourlyRow:
            return HourlyRow(property=prop, page_id=page, hour=r.hour, search_type=SearchType.WEB,
                             clicks=r.clicks, impressions=r.impressions, position=r.position,
                             fetched_at=now)

        created = HourlyRow.objects.bulk_create(
            [row(r) for r in totals] + [row(r, page_id[r.page]) for r in pages]
        )
    return len(created)


def ingest_hourly(service, prop: GscProperty, days: int = HOURLY_DAYS) -> int:
    end = gsc_today()
    return persist_hourly(prop, *fetch_hourly(service, prop.site_url, end - timedelta(days=days), end))
