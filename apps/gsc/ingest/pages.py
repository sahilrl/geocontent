"""Pages report: page × country × device per day → Page + PageDailyRow."""

from datetime import date

from django.utils import timezone

from apps.gsc.ingest.base import Report, query_all
from apps.gsc.models import DataState, GscProperty, IngestionLog, Page, PageDailyRow, SearchType, md5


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

        page_id = self._upsert_pages(prop, {row["keys"][0] for row in rows})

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

    def _upsert_pages(self, prop: GscProperty, urls: set[str]) -> dict[str, int]:
        """Create any missing Page rows and return {url_hash: page_id} for all `urls`."""
        hashes = {url: md5(url) for url in urls}
        known = set(
            Page.objects.filter(property=prop, url_hash__in=hashes.values())
            .values_list("url_hash", flat=True)
        )
        # bulk_create bypasses Page.save(), so url_hash is set here by hand.
        missing = [
            Page(property=prop, url=url, url_hash=h)
            for url, h in hashes.items() if h not in known
        ]
        if missing:
            Page.objects.bulk_create(missing, ignore_conflicts=True)

        return dict(
            Page.objects.filter(property=prop, url_hash__in=hashes.values())
            .values_list("url_hash", "id")
        )
