"""Pages report: page × country × device per day → Page + PageDailyRow."""

from datetime import date

from django.utils import timezone

from apps.gsc.ingest.base import Report, query_all, upsert_pages
from apps.gsc.models import DataState, GscProperty, IngestionLog, PageDailyRow, SearchType, md5


class PagesReport(Report):
    report = IngestionLog.Report.PAGES
    search_type = SearchType.WEB

    def fetch(self, service, site_url: str, day: date) -> list[dict]:
        iso = day.isoformat()
        return query_all(service, site_url, {
            "startDate": iso,
            "endDate": iso,
            "type": "web",
            "dataState": "final",
            "dimensions": ["page", "country", "device"],
        })

    def persist(self, prop: GscProperty, day: date, rows: list[dict]) -> None:
        PageDailyRow.objects.filter(
            page__property=prop, data_date=day, search_type=self.search_type
        ).delete()

        page_id = upsert_pages(prop, {row["keys"][0] for row in rows})

        now = timezone.now()
        PageDailyRow.objects.bulk_create([
            PageDailyRow(
                page_id=page_id[md5(url)],
                data_date=day,
                search_type=self.search_type,
                country=country,
                device=device,
                clicks=int(row.get("clicks", 0)),
                impressions=int(row.get("impressions", 0)),
                position=row.get("position", 0.0),
                data_state=DataState.FINAL,
                fetched_at=now,
            )
            for row in rows
            for url, country, device in [row["keys"]]
        ])
