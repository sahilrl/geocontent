"""Page totals report: page per day, no other dimension → Page + PageTotalRow.

The complete per-page numbers. See PageTotalRow for why page × country rows can't be used.
"""

from datetime import date

from django.utils import timezone

from apps.gsc.ingest.base import Report, query_all, upsert_pages
from apps.gsc.models import PAGE_TOTALS_REPORT, DataState, GscProperty, PageTotalRow, SearchType


class PageTotalsReport(Report):
    report = PAGE_TOTALS_REPORT
    search_type = SearchType.WEB

    def fetch(self, service, site_url: str, day: date) -> list[dict]:
        iso = day.isoformat()
        return query_all(service, site_url, {
            "startDate": iso,
            "endDate": iso,
            "type": "web",
            "dataState": "final",
            "dimensions": ["page"],
        })

    def persist(self, prop: GscProperty, day: date, rows: list[dict]) -> None:
        PageTotalRow.objects.filter(
            page__property=prop, data_date=day, search_type=self.search_type
        ).delete()

        page_id = upsert_pages(prop, {row["keys"][0] for row in rows})

        now = timezone.now()
        PageTotalRow.objects.bulk_create([
            PageTotalRow(
                page_id=page_id[row["keys"][0]],
                data_date=day,
                search_type=self.search_type,
                clicks=int(row.get("clicks", 0)),
                impressions=int(row.get("impressions", 0)),
                position=row.get("position", 0.0),
                data_state=DataState.FINAL,
                fetched_at=now,
            )
            for row in rows
        ])
