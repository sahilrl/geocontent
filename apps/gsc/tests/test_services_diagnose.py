"""The analysis services called directly, without a management command."""

from datetime import datetime, timedelta
from unittest import mock

from django.test import TestCase, override_settings
from django.utils import timezone

from apps.gsc.ingest.base import FINAL_LAG_DAYS, GSC_TZ, gsc_today
from apps.gsc.models import Diagnosis, GscProperty, HourlyRow, IngestionLog, Page, PageTotalRow, SurgeFlag
from apps.gsc.notify.telegram import TelegramError
from apps.gsc.services.diagnose import run_classify, run_surges
from apps.gsc.services.results import active_properties


@override_settings(TELEGRAM_BOT_TOKEN="123:SECRET", TELEGRAM_CHAT_ID="42")
class RunClassifyTests(TestCase):
    def setUp(self):
        self.end = gsc_today() - timedelta(days=FINAL_LAG_DAYS)
        self.prop = GscProperty.objects.create(site_url="sc-domain:x.com", is_active=True,
                                               earliest_available_date=self.end)
        for report in ("page_totals", "queries"):
            IngestionLog.objects.create(property=self.prop, data_date=self.end, report=report, status="success")
        page = Page.objects.create(property=self.prop, url="https://x.com/a/")
        PageTotalRow.objects.create(page=page, data_date=self.end, clicks=1, impressions=500, position=20.0,
                                    fetched_at=timezone.now())

    def test_returns_results_and_counts(self):
        r = run_classify(active_properties(), days=1)
        self.assertTrue(r.ok)
        self.assertEqual(r.counts, {"diagnoses": 1})
        self.assertEqual([c.prop for c in r.details], [self.prop])
        self.assertEqual(Diagnosis.objects.get().bucket, Diagnosis.Bucket.STRIKING)

    def test_dry_run_saves_nothing(self):
        r = run_classify(active_properties(), days=1, dry_run=True)
        self.assertEqual((r.counts, len(r.details), Diagnosis.objects.count()), ({}, 1, 0))

    def test_missing_days_is_a_failure_with_the_fix(self):
        IngestionLog.objects.filter(report="queries").delete()
        r = run_classify(active_properties(), days=1)
        self.assertEqual(r.failure_count, 1)
        self.assertIn("--allow-gaps", r.failures[0].error)
        self.assertEqual(r.details, [])

    def test_notify_counts_posts_and_telegram_errors_fail(self):
        with mock.patch("apps.gsc.notify.telegram.send_message"):
            r = run_classify(active_properties(), days=1, notify=True)
        self.assertEqual((r.counts["issues_posted"], r.counts["messages"]), (1, 1))

        Diagnosis.objects.all().delete()  # make the issue new again
        with mock.patch("apps.gsc.notify.telegram.send_message", side_effect=TelegramError("down")):
            r = run_classify(active_properties(), days=1, notify=True)
        self.assertEqual([f.error for f in r.failures], ["down"])
        self.assertEqual(Diagnosis.objects.count(), 1)  # still saved


class RunSurgesTests(TestCase):
    def setUp(self):
        self.prop = GscProperty.objects.create(site_url="sc-domain:x.com", is_active=True)
        d = gsc_today() - timedelta(days=2)
        HourlyRow.objects.create(property=self.prop, clicks=14, impressions=15, fetched_at=timezone.now(),
                                 hour=datetime(d.year, d.month, d.day, 3, tzinfo=GSC_TZ))

    def test_flags_saved_and_returned(self):
        r = run_surges(active_properties())
        self.assertTrue(r.ok)
        self.assertEqual(r.counts, {"flags": 1})
        (prop, found), = r.details
        self.assertEqual((prop, found[0].surge.kind), (self.prop, "hour"))
        self.assertEqual(SurgeFlag.objects.count(), 1)

    def test_dry_run_saves_nothing(self):
        run_surges(active_properties(), dry_run=True)
        self.assertEqual(SurgeFlag.objects.count(), 0)
