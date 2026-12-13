"""The ingestion services called directly, without a management command."""

from datetime import timedelta

from django.test import TestCase

from apps.gsc.ingest.base import FINAL_LAG_DAYS, gsc_today
from apps.gsc.ingest.pages import PagesReport
from apps.gsc.models import GscProperty, HourlyRow
from apps.gsc.services.ingest import run_hourly, run_ingest
from apps.gsc.services.results import active_properties
from apps.gsc.tests.test_hourly_ingest import FakeGSC as FakeHourly, total
from apps.gsc.tests.test_ingest import FakeGSC, date_row, page_row


class RunIngestTests(TestCase):
    def setUp(self):
        self.last = gsc_today() - timedelta(days=FINAL_LAG_DAYS)
        self.prop = GscProperty.objects.create(site_url="sc-domain:x.com", is_active=True,
                                               earliest_available_date=self.last - timedelta(days=1))

    def test_counts_days_and_rows(self):
        fake = FakeGSC(page_rows=[page_row("https://x.com/a/"), page_row("https://x.com/b/")])
        r = run_ingest(fake, active_properties(), [PagesReport()])
        self.assertTrue(r.ok)
        self.assertEqual((r.step, r.counts), ("gsc_ingest", {"days": 2, "rows": 4}))

    def test_each_failed_day_is_a_failure_with_its_day(self):
        r = run_ingest(FakeGSC(fail=True), active_properties(), [PagesReport()])
        self.assertEqual(r.failure_count, 2)
        f = r.failures[-1]
        self.assertEqual((f.site_url, f.report, f.day, f.error), ("sc-domain:x.com", "pages", self.last, "boom"))

    def test_range_before_window_is_a_warning(self):
        old = gsc_today() - timedelta(days=900)
        r = run_ingest(FakeGSC(date_rows=[date_row(old)]), active_properties(), [PagesReport()],
                       since=old, until=old)
        self.assertIn("skipped", r.warnings[0])


class RunHourlyTests(TestCase):
    def setUp(self):
        self.prop = GscProperty.objects.create(site_url="sc-domain:x.com", is_active=True)

    def test_counts_rows(self):
        d = gsc_today() - timedelta(days=1)
        r = run_hourly(FakeHourly([total(d, 9, 3, 20), total(d, 10, 1, 4)]), active_properties())
        self.assertEqual((r.ok, r.counts), (True, {"rows": 2}))
        self.assertEqual(HourlyRow.objects.count(), 2)

    def test_failure_names_the_property(self):
        r = run_hourly(FakeHourly(fail=True), active_properties())
        self.assertEqual([(f.site_url, f.error) for f in r.failures], [("sc-domain:x.com", "boom")])
