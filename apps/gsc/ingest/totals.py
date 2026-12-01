"""Totals report: property-level byProperty totals per day → DailyTotal.

Site-level numbers that include anonymized queries (which the page/query tables
drop), and a sanity check against the summed PageDailyRow: if the two drift far
apart, ingestion is missing data. One row per property per finalized day.
"""

from datetime import date

from django.utils import timezone

from apps.gsc.ingest.base import Report, query_all
from apps.gsc.models import DailyTotal, DataState, GscProperty, IngestionLog, SearchType


class TotalsReport(Report):
    report = IngestionLog.Report.TOTALS
    search_type = SearchType.WEB

    def fetch(self, service, site_url: str, day: date) -> list[dict]:
        iso = day.isoformat()
        # No dimensions + byProperty → a single property-level aggregate row that
        # includes anonymized-query traffic. CTR is not stored: clicks/impressions.
        return query_all(service, site_url, {
            "startDate": iso,
            "endDate": iso,
            "type": "web",
            "dataState": "final",
            "aggregationType": "byProperty",
        })

    def persist(self, prop: GscProperty, day: date, rows: list[dict]) -> None:
        DailyTotal.objects.filter(
            property=prop, data_date=day, search_type=self.search_type
        ).delete()

        if not rows:  # finalized day with no data: a real zero, logged done, no row stored
            return

        agg = rows[0]  # byProperty yields exactly one aggregate row
        DailyTotal.objects.create(
            property=prop,
            data_date=day,
            search_type=self.search_type,
            clicks=int(agg.get("clicks", 0)),
            impressions=int(agg.get("impressions", 0)),
            position=agg.get("position", 0.0),
            data_state=DataState.FINAL,
            fetched_at=timezone.now(),
        )
