"""
Hourly GSC data: fetch the last days GSC still serves and replace what's stored for them.

GSC keeps hourly data for about 10 days and keeps revising it, so every run re-fetches the whole
window. Only the days GSC actually returned are replaced: days that have aged out of GSC stay
stored as history instead of being wiped by an empty answer.
"""

from datetime import date, datetime, timedelta

from django.db import transaction
from django.utils import timezone

from apps.gsc.ingest.base import GSC_TZ, gsc_today, query_rows, query_rows_with_metadata, upsert_pages
from apps.gsc.ingest.rows import HourPageRow, HourRow
from apps.gsc.models import GscProperty, HourlyFetch, HourlyRow, SearchType

HOURLY_DAYS = 10  # how far back GSC serves hourly data (checked against the API: 9 yes, 14 no)


def fetch_hourly(service, site_url: str, start: date, end: date
                 ) -> tuple[list[HourRow], list[HourPageRow], datetime | None]:
    """(property rows by hour, page rows by hour × page, first incomplete hour) for [start, end].

    GSC reports the first incomplete hour only on queries grouped by hour alone, so it's read from
    the totals request. None when GSC doesn't send it.
    """
    body = {"startDate": start.isoformat(), "endDate": end.isoformat(), "type": "web",
            "dataState": "hourly_all"}
    totals, metadata = query_rows_with_metadata(service, site_url, body, HourRow)
    pages = query_rows(service, site_url, body, HourPageRow)
    incomplete = metadata.get("firstIncompleteHour")
    return totals, pages, datetime.fromisoformat(incomplete) if incomplete else None


def _day_start(day: date) -> datetime:
    return datetime(day.year, day.month, day.day, tzinfo=GSC_TZ)


def persist_hourly(prop: GscProperty, totals: list[HourRow], pages: list[HourPageRow],
                   first_incomplete_hour: datetime | None = None) -> int:
    """Replace stored hours from the first day GSC returned onward. Returns rows stored.

    Also records where GSC's incomplete hours begin (HourlyFetch), so the surge rules skip them.
    """
    now = timezone.now()
    rows: list[HourRow | HourPageRow] = [*totals, *pages]
    if not rows:
        _record_fetch(prop, first_incomplete_hour, now)
        return 0  # nothing returned: keep what's stored rather than wipe it
    first_day = min(r.hour.astimezone(GSC_TZ).date() for r in rows)

    with transaction.atomic():
        _record_fetch(prop, first_incomplete_hour, now)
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


def _record_fetch(prop: GscProperty, first_incomplete_hour: datetime | None, now: datetime) -> None:
    HourlyFetch.objects.update_or_create(
        property=prop, defaults={"first_incomplete_hour": first_incomplete_hour, "fetched_at": now},
    )


def ingest_hourly(service, prop: GscProperty, days: int = HOURLY_DAYS) -> int:
    end = gsc_today()
    return persist_hourly(prop, *fetch_hourly(service, prop.site_url, end - timedelta(days=days), end))
