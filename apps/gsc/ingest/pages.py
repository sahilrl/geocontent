"""Pages report: page × country × device per day → Page + PageDailyRow."""

from datetime import date

from django.utils import timezone

from apps.gsc.ingest.base import Report, query_rows, upsert_pages
from apps.gsc.ingest.rows import PageCountryDeviceRow
from apps.gsc.models import DataState, GscProperty, IngestionLog, PageDailyRow, SearchType


class PagesReport(Report[PageCountryDeviceRow]):
    report = IngestionLog.Report.PAGES
    search_type = SearchType.WEB

    def fetch(self, service, site_url: str, day: date) -> list[PageCountryDeviceRow]:
        iso = day.isoformat()
        return query_rows(service, site_url, {
            "startDate": iso,
            "endDate": iso,
            "type": "web",
            "dataState": "final",
        }, PageCountryDeviceRow)

    def persist(self, prop: GscProperty, day: date, rows: list[PageCountryDeviceRow]) -> None:
        PageDailyRow.objects.filter(
            page__property=prop, data_date=day, search_type=self.search_type
        ).delete()

        page_id = upsert_pages(prop, {row.page for row in rows})

        now = timezone.now()
        PageDailyRow.objects.bulk_create([
            PageDailyRow(
                page_id=page_id[row.page],
                data_date=day,
                search_type=self.search_type,
                country=row.country,
                device=row.device,
                clicks=row.clicks,
                impressions=row.impressions,
                position=row.position,
                data_state=DataState.FINAL,
                fetched_at=now,
            )
            for row in rows
        ])
