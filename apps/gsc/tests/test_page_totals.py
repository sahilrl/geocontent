from datetime import timedelta
from unittest import mock

from django.core.management import call_command
from django.test import TestCase

from apps.gsc.ingest.base import FINAL_LAG_DAYS, gsc_today
from apps.gsc.models import PAGE_TOTALS_REPORT, GscProperty, IngestionLog, Page, PageTotalRow


class FakeGSC:
    """Routes the earliest-date probe (["date"]) and the page-only fetch (["page"])."""

    def __init__(self, day, page_rows):
        self.day, self.page_rows = day, page_rows

    def searchanalytics(self):
        return self

    def query(self, siteUrl, body):
        self._body = body
        return self

    def execute(self, num_retries=0):
        body = self._body
        if body.get("startRow", 0) > 0:
            return {"rows": []}
        if body.get("dimensions") == ["date"]:
            return {"rows": [{"keys": [self.day.isoformat()], "clicks": 1, "impressions": 1}]}
        if body.get("dimensions") == ["page"]:
            return {"rows": self.page_rows}
        return {"rows": []}


def page_row(url, clicks, impressions, position):
    return {"keys": [url], "clicks": clicks, "impressions": impressions, "position": position}


class PageTotalsIngestTests(TestCase):
    def setUp(self):
        self.day = gsc_today() - timedelta(days=FINAL_LAG_DAYS)
        self.prop = GscProperty.objects.create(site_url="sc-domain:x.com", is_active=True)

    def ingest(self, fake, **opts):
        with mock.patch("apps.gsc.management.commands.gsc_ingest.get_service", return_value=fake):
            call_command("gsc_ingest", report=["page_totals"], since=self.day, until=self.day, **opts)

    def test_stores_one_row_per_page(self):
        fake = FakeGSC(self.day, [page_row("https://x.com/a/", 2, 40, 6.5),
                                  page_row("https://x.com/b/", 0, 3, 11.0)])
        self.ingest(fake)

        rows = {r.page.url: r for r in PageTotalRow.objects.select_related("page")}
        self.assertEqual(set(rows), {"https://x.com/a/", "https://x.com/b/"})
        a = rows["https://x.com/a/"]
        self.assertEqual((a.clicks, a.impressions, a.position, a.data_date), (2, 40, 6.5, self.day))
        self.assertEqual(Page.objects.count(), 2)

        ilog = IngestionLog.objects.get()
        self.assertEqual((ilog.report, ilog.status, ilog.row_count), (PAGE_TOTALS_REPORT, "success", 2))

    def test_rerun_replaces_rows(self):
        fake = FakeGSC(self.day, [page_row("https://x.com/a/", 2, 40, 6.5)])
        self.ingest(fake)
        fake.page_rows = [page_row("https://x.com/a/", 5, 50, 4.0)]
        self.ingest(fake, force=True)
        self.assertEqual(list(PageTotalRow.objects.values_list("clicks", flat=True)), [5])
