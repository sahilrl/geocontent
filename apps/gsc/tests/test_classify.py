from datetime import timedelta
from io import StringIO

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase
from django.utils import timezone

from apps.gsc.analysis.run import NO_DATA_REASON
from apps.gsc.ingest.base import FINAL_LAG_DAYS, gsc_today
from django.db.models import F

from apps.gsc.models import (
    Diagnosis, GscProperty, IngestionLog, Page, PageDailyRow, PageTotalRow, SearchAnalyticsRow, Site,
)
from apps.gsc.models.base import md5

B = Diagnosis.Bucket
DAYS = 7


class ClassifyCommandTests(TestCase):
    def setUp(self):
        self.end = gsc_today() - timedelta(days=FINAL_LAG_DAYS)
        self.start = self.end - timedelta(days=DAYS - 1)
        self.prop = GscProperty.objects.create(
            site_url="sc-domain:x.com", is_active=True,
            earliest_available_date=self.start - timedelta(days=300),
        )
        self.log_days(self.start, self.end)

    # --- fixtures -----------------------------------------------------------------------------

    def days(self, start=None, end=None):
        day = start or self.start
        while day <= (end or self.end):
            yield day
            day += timedelta(days=1)

    def log_days(self, start, end, reports=("page_totals", "pages", "queries")):
        for day in self.days(start, end):
            for report in reports:
                IngestionLog.objects.update_or_create(
                    property=self.prop, data_date=day, report=report,
                    defaults={"status": IngestionLog.Status.SUCCESS},
                )

    def page(self, path, established=True, **kw):
        """A page; `established` gives it a row long before the window so it isn't 'too new'."""
        page = Page.objects.create(property=self.prop, url=f"https://x.com{path}", **kw)
        if established:
            self.row(page, self.start - timedelta(days=200), clicks=0, impressions=1, position=50.0)
        return page

    def row(self, page, day, clicks, impressions, position, country="usa", in_country_table=True):
        """One day for a page: always in the complete page totals, optionally in the country table."""
        if in_country_table:
            PageDailyRow.objects.create(page=page, data_date=day, country=country, device="DESKTOP",
                                        clicks=clicks, impressions=impressions, position=position,
                                        fetched_at=timezone.now())
        total, created = PageTotalRow.objects.get_or_create(
            page=page, data_date=day,
            defaults=dict(clicks=clicks, impressions=impressions, position=position, fetched_at=timezone.now()),
        )
        if not created:
            PageTotalRow.objects.filter(pk=total.pk).update(
                clicks=F("clicks") + clicks, impressions=F("impressions") + impressions)

    def daily(self, page, clicks, impressions, position, country="usa", start=None, **kw):
        """Spread totals evenly over the window's days (one row per day)."""
        days = list(self.days(start))
        for i, day in enumerate(days):
            self.row(page, day,
                     clicks=clicks // len(days) + (1 if i < clicks % len(days) else 0),
                     impressions=impressions // len(days) + (1 if i < impressions % len(days) else 0),
                     position=position, country=country, **kw)

    def query(self, page, query, clicks, impressions, position):
        SearchAnalyticsRow.objects.create(
            page=page, data_date=self.end, query=query, country="usa", clicks=clicks,
            impressions=impressions, position=position, dim_hash=md5(query, "usa"),
            fetched_at=timezone.now(),
        )

    def classify(self, **opts):
        out, err = StringIO(), StringIO()
        call_command("gsc_classify", days=DAYS, stdout=out, stderr=err, **opts)
        return out.getvalue(), err.getvalue()

    def latest(self, page):
        return Diagnosis.objects.filter(page=page).latest("evaluated_at")

    # --- tests --------------------------------------------------------------------------------

    def test_buckets_end_to_end(self):
        # A strong page-1 page at position 2 sets the site's curve near 15%.
        good = self.page("/good/")
        self.daily(good, clicks=1500, impressions=10_000, position=2.0)
        weak = self.page("/weak-title/")
        self.daily(weak, clicks=40, impressions=2000, position=2.0)  # 2% at position 2
        striking = self.page("/striking/")
        self.daily(striking, clicks=10, impressions=1000, position=18.0)
        deep = self.page("/deep/")
        self.daily(deep, clicks=0, impressions=500, position=45.0)
        tiny = self.page("/tiny/")
        self.daily(tiny, clicks=0, impressions=20, position=5.0)
        home = self.page("/")
        self.daily(home, clicks=500, impressions=1000, position=1.0)
        gone = self.page("/no-data-in-window/")

        out, _ = self.classify()

        self.assertEqual(self.latest(good).bucket, B.HEALTHY)
        weak_d = self.latest(weak)
        self.assertEqual(weak_d.bucket, B.SNIPPET)
        self.assertGreater(weak_d.expected_ctr, 0.10)
        self.assertEqual((weak_d.clicks, weak_d.impressions), (40, 2000))
        self.assertEqual((weak_d.window_start, weak_d.window_end), (self.start, self.end))
        self.assertEqual(self.latest(striking).bucket, B.STRIKING)
        self.assertEqual(self.latest(deep).bucket, B.MISMATCH)
        self.assertEqual(self.latest(tiny).bucket, B.SKIPPED)
        self.assertEqual(self.latest(home).bucket, B.SKIPPED)
        gone_d = self.latest(gone)
        self.assertEqual((gone_d.bucket, gone_d.reason, gone_d.impressions), (B.SKIPPED, NO_DATA_REASON, 0))

        self.assertIn("https://x.com/weak-title/", out)
        self.assertIn("clicks to gain", out)

    def test_cannibal_end_to_end(self):
        a = self.page("/plumber-dallas/")
        b = self.page("/dallas-plumbing-services/")
        self.daily(a, clicks=300, impressions=2000, position=3.0)
        self.daily(b, clicks=20, impressions=1500, position=8.0)
        self.query(a, "plumber dallas", 100, 400, 3.0)
        self.query(b, "dallas plumber", 10, 300, 8.0)

        self.classify()

        d = self.latest(b)
        self.assertEqual(d.bucket, B.CANNIBAL)
        self.assertEqual(d.related_page_id, a.id)

    def test_dry_run_saves_nothing(self):
        self.daily(self.page("/a/"), clicks=10, impressions=500, position=4.0)
        out, _ = self.classify(dry_run=True)
        self.assertEqual(Diagnosis.objects.count(), 0)
        self.assertIn("dry run", out)

    def test_each_run_adds_a_diagnosis(self):
        page = self.page("/a/")
        self.daily(page, clicks=10, impressions=500, position=4.0)
        self.classify()
        self.classify()
        self.assertEqual(Diagnosis.objects.filter(page=page).count(), 2)

    def test_missing_days_refused_unless_allowed(self):
        IngestionLog.objects.filter(data_date=self.end, report="queries").delete()
        self.daily(self.page("/a/"), clicks=10, impressions=500, position=4.0)

        with self.assertRaisesMessage(CommandError, "1 failure"):
            _, err = self.classify()
        self.assertEqual(Diagnosis.objects.count(), 0)

        self.classify(allow_gaps=True)
        self.assertEqual(Diagnosis.objects.count(), 1)

    def test_days_before_property_data_are_not_missing(self):
        self.prop.earliest_available_date = self.end - timedelta(days=1)
        self.prop.save()
        IngestionLog.objects.filter(data_date__lt=self.end - timedelta(days=1)).delete()
        self.daily(self.page("/a/"), clicks=10, impressions=500, position=4.0,
                   start=self.end - timedelta(days=1))
        self.classify()
        self.assertEqual(Diagnosis.objects.count(), 1)

    def test_site_target_countries_filter_numbers(self):
        Site.objects.create(property=self.prop, base_url="https://x.com/", repo_url="git@x:x.git",
                            target_countries=["usa"], min_impressions=100)
        page = self.page("/a/")
        self.daily(page, clicks=5, impressions=70, position=4.0, country="usa")
        self.daily(page, clicks=50, impressions=5000, position=4.0, country="ind")

        self.classify()

        d = self.latest(page)
        self.assertEqual(d.impressions, 70)  # India ignored
        self.assertEqual(d.bucket, B.SKIPPED)  # so too little data

    def test_new_page_skipped_by_first_seen(self):
        page = self.page("/new/", established=False)
        self.daily(page, clicks=10, impressions=500, position=4.0)  # first row is inside the window
        self.classify()
        d = self.latest(page)
        self.assertEqual(d.bucket, B.SKIPPED)
        self.assertIn("first seen", d.reason)

    def test_uses_complete_page_totals_without_target_countries(self):
        # GSC hid this page from the page x country table; the page-only totals still have it.
        page = self.page("/hidden-by-country/")
        self.daily(page, clicks=10, impressions=600, position=18.0, in_country_table=False)
        self.classify()
        d = self.latest(page)
        self.assertEqual((d.bucket, d.impressions), (B.STRIKING, 600))

    def test_missing_page_totals_days_refused(self):
        IngestionLog.objects.filter(data_date=self.end, report="page_totals").delete()
        self.daily(self.page("/a/"), clicks=10, impressions=500, position=4.0)
        with self.assertRaisesMessage(CommandError, "1 failure"):
            self.classify()

    def test_inactive_property_ignored(self):
        self.prop.is_active = False
        self.prop.save()
        self.daily(self.page("/a/"), clicks=10, impressions=500, position=4.0)
        self.classify()
        self.assertEqual(Diagnosis.objects.count(), 0)
