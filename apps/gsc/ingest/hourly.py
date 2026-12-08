"""
Hourly GSC data: fetch the last days GSC still serves and replace what's stored for them.

GSC keeps hourly data for about 10 days and keeps revising it, so every run re-fetches the whole
window. Only the days GSC actually returned are replaced: days that have aged out of GSC stay
stored as history instead of being wiped by an empty answer.
"""

from datetime import date, datetime, timedelta

from django.db import transaction
from django.utils import timezone

from apps.gsc.ingest.base import GSC_TZ, gsc_today, query_all, upsert_pages
from apps.gsc.models import GscProperty, HourlyRow, SearchType

HOURLY_DAYS = 10  # how far back GSC serves hourly data (checked against the API: 9 yes, 14 no)


def fetch_hourly(service, site_url: str, start: date, end: date) -> tuple[list[dict], list[dict]]:
    """(property rows by hour, page rows by hour × page) for [start, end]."""
    body = {"startDate": start.isoformat(), "endDate": end.isoformat(), "type": "web",
            "dataState": "hourly_all"}
    totals = query_all(service, site_url, {**body, "dimensions": ["hour"]})
    pages = query_all(service, site_url, {**body, "dimensions": ["hour", "page"]})
    return totals, pages


def _day_start(day: date) -> datetime:
    return datetime(day.year, day.month, day.day, tzinfo=GSC_TZ)


def persist_hourly(prop: GscProperty, totals: list[dict], pages: list[dict]) -> int:
    """Replace stored hours from the first day GSC returned onward. Returns rows stored."""
    hours = [datetime.fromisoformat(r["keys"][0]) for r in totals + pages]
    if not hours:
        return 0  # nothing returned: keep what's stored rather than wipe it
    first_day = min(h.astimezone(GSC_TZ).date() for h in hours)

    now = timezone.now()
    with transaction.atomic():
        HourlyRow.objects.filter(property=prop, search_type=SearchType.WEB,
                                 hour__gte=_day_start(first_day)).delete()
        page_id = upsert_pages(prop, {r["keys"][1] for r in pages})

        def row(r, page=None):
            return HourlyRow(property=prop, page_id=page, hour=datetime.fromisoformat(r["keys"][0]),
                             search_type=SearchType.WEB, clicks=int(r.get("clicks", 0)),
                             impressions=int(r.get("impressions", 0)),
                             position=r.get("position", 0.0), fetched_at=now)

        created = HourlyRow.objects.bulk_create(
            [row(r) for r in totals] + [row(r, page_id[r["keys"][1]]) for r in pages]
        )
    return len(created)


def ingest_hourly(service, prop: GscProperty, days: int = HOURLY_DAYS) -> int:
    end = gsc_today()
    return persist_hourly(prop, *fetch_hourly(service, prop.site_url, end - timedelta(days=days), end))
