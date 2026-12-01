from datetime import date, timedelta
from unittest import mock

from django.core.management import call_command
from django.test import TestCase

from apps.gsc.ingest.base import gsc_today
from apps.gsc.models import GscProperty, IngestionLog, Page, SearchAnalyticsRow
from apps.gsc.models.base import md5

FINAL_LAG = 3  # keep in step with ingest.base.FINAL_LAG_DAYS


def date_row(day: date):
    return {"keys": [day.isoformat()], "clicks": 1, "impressions": 1, "position": 1.0}


def query_row(url, query, country="usa", clicks=5, impressions=100, position=3.2):
    return {"keys": [url, query, country], "clicks": clicks,
            "impressions": impressions, "ctr": 0.05, "position": position}


class FakeGSC:
    """Fake client routing by `dimensions`: ["date"] for the probe, ["page","query","country"] for fetch."""

    def __init__(self, date_rows=None, query_rows=None):
        self.date_rows = date_rows or []
        self.query_rows = query_rows or []
        self.query_fetches = 0

    def searchanalytics(self):
        return self

    def query(self, siteUrl, body):
        self._body = body
        return self

    def execute(self, num_retries=0):
        body = self._body
        if body.get("startRow", 0) > 0:
            return {"rows": []}
        dims = body.get("dimensions", [])
        if dims == ["date"]:
            return {"rows": self.date_rows}
        if dims == ["page", "query", "country"]:
            self.query_fetches += 1
            return {"rows": self.query_rows}
        return {"rows": []}


def run_ingest(fake, **opts):
    opts.setdefault("report", ["queries"])
    with mock.patch("apps.gsc.management.commands.gsc_ingest.get_service", return_value=fake):
        call_command("gsc_ingest", **opts)


class IngestQueriesTests(TestCase):
    def setUp(self):
        self.day = gsc_today() - timedelta(days=FINAL_LAG)
        self.prop = GscProperty.objects.create(site_url="sc-domain:x.com", is_active=True)

    def test_ingests_query_rows_with_dim_hash(self):
        fake = FakeGSC(date_rows=[date_row(self.day)],
                       query_rows=[query_row("https://x.com/a", "blue widgets")])
        run_ingest(fake, since=self.day, until=self.day)

        page = Page.objects.get(url="https://x.com/a")
        self.assertEqual(page.url_hash, md5("https://x.com/a"))  # missing Page created

        row = SearchAnalyticsRow.objects.get()
        self.assertEqual((row.query, row.country, row.clicks), ("blue widgets", "usa", 5))
        self.assertEqual(row.dim_hash, md5("blue widgets", "usa"))
        self.assertEqual(row.page_id, page.id)
        self.assertEqual(row.data_date, self.day)

    def test_rerun_replaces_rows(self):
        fake = FakeGSC(date_rows=[date_row(self.day)],
                       query_rows=[query_row("https://x.com/a", "q", clicks=5)])
        run_ingest(fake, since=self.day, until=self.day)

        fake.query_rows = [query_row("https://x.com/a", "q", clicks=9)]
        run_ingest(fake, since=self.day, until=self.day, force=True)

        self.assertEqual(SearchAnalyticsRow.objects.count(), 1)  # replaced, not duplicated
        self.assertEqual(SearchAnalyticsRow.objects.get().clicks, 9)

    def test_success_day_skipped_without_force(self):
        fake = FakeGSC(date_rows=[date_row(self.day)], query_rows=[query_row("https://x.com/a", "q")])
        run_ingest(fake, since=self.day, until=self.day)
        run_ingest(fake, since=self.day, until=self.day)
        self.assertEqual(fake.query_fetches, 1)

    def test_hit_row_cap_flagged(self):
        fake = FakeGSC(
            date_rows=[date_row(self.day)],
            query_rows=[query_row("https://x.com/a", "q1"), query_row("https://x.com/a", "q2")],
        )
        with mock.patch("apps.gsc.management.commands.gsc_ingest.ROW_CAP", 2):
            run_ingest(fake, since=self.day, until=self.day)
        self.assertTrue(IngestionLog.objects.get().hit_row_cap)
