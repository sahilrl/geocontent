"""Queries report: page × query × country per day → SearchAnalyticsRow.

Feeds rewrite briefs and cannibalization checks. Never used for totals: GSC drops anonymized
queries from query-level rows, so PageDailyRow stays the source of truth for page numbers.
"""

from datetime import date

from django.utils import timezone

from apps.gsc.ingest.base import Report, query_rows, upsert_pages
from apps.gsc.ingest.rows import PageQueryCountryRow
from apps.gsc.models import DataState, GscProperty, IngestionLog, SearchAnalyticsRow, SearchType, md5


class QueriesReport(Report[PageQueryCountryRow]):
    report = IngestionLog.Report.QUERIES
    search_type = SearchType.WEB

    def fetch(self, service, site_url: str, day: date) -> list[PageQueryCountryRow]:
        iso = day.isoformat()
        return query_rows(service, site_url, {
            "startDate": iso,
            "endDate": iso,
            "type": "web",
            "dataState": "final",
        }, PageQueryCountryRow)

    def persist(self, prop: GscProperty, day: date, rows: list[PageQueryCountryRow]) -> None:
        SearchAnalyticsRow.objects.filter(
            page__property=prop, data_date=day, search_type=self.search_type
        ).delete()

        page_id = upsert_pages(prop, {row.page for row in rows})

        now = timezone.now()
        SearchAnalyticsRow.objects.bulk_create([
            SearchAnalyticsRow(
                page_id=page_id[row.page],
                data_date=day,
                search_type=self.search_type,
                query=row.query,
                country=row.country,
                clicks=row.clicks,
                impressions=row.impressions,
                position=row.position,
                data_state=DataState.FINAL,
                dim_hash=md5(row.query, row.country),  # bulk_create bypasses save(); set it by hand
                fetched_at=now,
            )
            for row in rows
        ])
