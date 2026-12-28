"""Page totals report: page per day, no other dimension → Page + PageTotalRow.

The complete per-page numbers. See PageTotalRow for why page × country rows can't be used.
"""

from datetime import date

from django.utils import timezone

from apps.gsc.ingest.base import Report, query_rows, upsert_pages
from apps.gsc.ingest.rows import PageRow
from apps.gsc.models import PAGE_TOTALS_REPORT, DataState, GscProperty, PageTotalRow, SearchType


class PageTotalsReport(Report[PageRow]):
    report = PAGE_TOTALS_REPORT
    search_type = SearchType.WEB

    def fetch(self, service, site_url: str, day: date) -> list[PageRow]:
        iso = day.isoformat()
        return query_rows(service, site_url, {
            "startDate": iso,
            "endDate": iso,
            "type": "web",
            "dataState": "final",
        }, PageRow)

    def persist(self, prop: GscProperty, day: date, rows: list[PageRow]) -> None:
        PageTotalRow.objects.filter(
            page__property=prop, data_date=day, search_type=self.search_type
        ).delete()

        page_id = upsert_pages(prop, {row.page for row in rows})

        now = timezone.now()
        PageTotalRow.objects.bulk_create([
            PageTotalRow(
                page_id=page_id[row.page],
                data_date=day,
                search_type=self.search_type,
                clicks=row.clicks,
                impressions=row.impressions,
                position=row.position,
                data_state=DataState.FINAL,
                fetched_at=now,
            )
            for row in rows
        ])
