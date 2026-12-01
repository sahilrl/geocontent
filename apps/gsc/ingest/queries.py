"""Queries report: page × query × country per day → SearchAnalyticsRow.

Feeds rewrite briefs and cannibalization checks. Never used for totals: GSC drops anonymized
queries from query-level rows, so PageDailyRow stays the source of truth for page numbers.
"""

from datetime import date

from django.utils import timezone

from apps.gsc.ingest.base import Report, query_all, upsert_pages
from apps.gsc.models import DataState, GscProperty, IngestionLog, SearchAnalyticsRow, SearchType, md5


class QueriesReport(Report):
    report = IngestionLog.Report.QUERIES
    search_type = SearchType.WEB

    def fetch(self, service, site_url: str, day: date) -> list[dict]:
        iso = day.isoformat()
        return query_all(service, site_url, {
            "startDate": iso,
            "endDate": iso,
            "type": "web",
            "dataState": "final",
            "dimensions": ["page", "query", "country"],
        })

    def persist(self, prop: GscProperty, day: date, rows: list[dict]) -> None:
        SearchAnalyticsRow.objects.filter(
            page__property=prop, data_date=day, search_type=self.search_type
        ).delete()

        page_id = upsert_pages(prop, {row["keys"][0] for row in rows})

        now = timezone.now()
        SearchAnalyticsRow.objects.bulk_create([
            SearchAnalyticsRow(
                page_id=page_id[md5(url)],
                data_date=day,
                search_type=self.search_type,
                query=query,
                country=country,
                clicks=int(row.get("clicks", 0)),
                impressions=int(row.get("impressions", 0)),
                position=row.get("position", 0.0),
                data_state=DataState.FINAL,
                dim_hash=md5(query, country),  # bulk_create bypasses save(); set it by hand
                fetched_at=now,
            )
            for row in rows
            for url, query, country in [row["keys"]]
        ])
