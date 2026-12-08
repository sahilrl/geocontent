from datetime import date, datetime, timedelta
from io import StringIO

from django.core.management import call_command
from django.test import TestCase, override_settings
from django.utils import timezone

from apps.gsc.analysis.surge_run import Found, describe, save_flags
from apps.gsc.analysis.surges import KIND_REPEAT, Surge
from apps.gsc.ingest.base import FINAL_LAG_DAYS, GSC_TZ, gsc_today
from apps.gsc.models import DailyTotal, GscProperty, HourlyRow, Page, PageTotalRow, SurgeFlag


class SurgeCommandTests(TestCase):
    def setUp(self):
        self.today = gsc_today()
        self.prop = GscProperty.objects.create(site_url="sc-domain:x.com", is_active=True,
                                               earliest_available_date=self.today - timedelta(days=90))
        self.page = Page.objects.create(property=self.prop, url="https://x.com/a/")

    def hour(self, day, h, clicks=0, impressions=0, page=None):
        HourlyRow.objects.create(property=self.prop, page=page, clicks=clicks, impressions=impressions,
                                 hour=datetime(day.year, day.month, day.day, h, tzinfo=GSC_TZ),
                                 fetched_at=timezone.now())

    def run_cmd(self, **opts):
        out = StringIO()
        call_command("gsc_surges", stdout=out, **opts)
        return out.getvalue()

    def background(self, days=8):
        for i in range(days):
            d = self.today - timedelta(days=i)
            for h in (9, 14, 19):
                self.hour(d, h, clicks=1, impressions=5)

    def test_hour_burst_flagged_for_site(self):
        self.background()
        burst_day = self.today - timedelta(days=2)
        HourlyRow.objects.filter(page__isnull=True, hour=datetime(
            burst_day.year, burst_day.month, burst_day.day, 9, tzinfo=GSC_TZ)).update(clicks=14)
        out = self.run_cmd()

        flag = SurgeFlag.objects.get(kind="hour", metric="clicks")
        self.assertEqual((flag.page, flag.first_date, flag.hour, flag.value), (None, burst_day, 9, 14))
        self.assertIn("whole site", out)
        self.assertIn("14 clicks in the hour from 09:00 Pacific time", out)

    def test_repeating_hour_on_a_page(self):
        for i, day in enumerate([self.today - timedelta(days=3), self.today - timedelta(days=2)]):
            self.hour(day, 4, clicks=5, impressions=6, page=self.page)
        self.run_cmd()
        flag = SurgeFlag.objects.get(kind="repeat", metric="clicks")
        self.assertEqual((flag.page_id, flag.hour, flag.value), (self.page.id, 4, 10))
        self.assertEqual(flag.last_date - flag.first_date, timedelta(days=1))

    def test_daily_surge_from_final_data(self):
        last_final = self.today - timedelta(days=FINAL_LAG_DAYS)
        for i in range(60):
            d = last_final - timedelta(days=i)
            DailyTotal.objects.create(property=self.prop, data_date=d, clicks=2, impressions=40,
                                      fetched_at=timezone.now())
            PageTotalRow.objects.create(page=self.page, data_date=d, clicks=1, impressions=20,
                                        fetched_at=timezone.now())
        DailyTotal.objects.filter(data_date=last_final - timedelta(days=4)).update(clicks=20)
        self.run_cmd()
        flag = SurgeFlag.objects.get(kind="day")
        self.assertEqual((flag.page, flag.metric, flag.value, flag.baseline),
                         (None, "clicks", 20, 2.0))

    def test_rerun_updates_instead_of_duplicating(self):
        self.background()
        self.hour(self.today - timedelta(days=2), 3, clicks=14)
        self.run_cmd()
        self.run_cmd()
        self.assertEqual(SurgeFlag.objects.filter(kind="hour", metric="clicks").count(), 1)

    def test_dry_run_saves_nothing(self):
        self.hour(self.today - timedelta(days=2), 3, clicks=14)
        out = self.run_cmd(dry_run=True)
        self.assertEqual(SurgeFlag.objects.count(), 0)
        self.assertIn("dry run", out)

    def test_quiet_site_has_no_flags(self):
        self.background()
        self.run_cmd()
        self.assertEqual(SurgeFlag.objects.count(), 0)

    def test_sliding_window_continues_a_repeat_streak(self):
        d = date(2026, 11, 20)
        first = Found(None, None, Surge(KIND_REPEAT, "clicks", d, d + timedelta(days=2), 4, 15, 0))
        [flag] = save_flags(self.prop, [first])
        # Next run: the streak's first day fell out of the window, but it went on another day.
        later = Found(None, None, Surge(KIND_REPEAT, "clicks", d + timedelta(days=1), d + timedelta(days=3), 4, 15, 0))
        save_flags(self.prop, [later])
        flag.refresh_from_db()
        self.assertEqual(SurgeFlag.objects.count(), 1)
        self.assertEqual((flag.first_date, flag.last_date), (d, d + timedelta(days=3)))

    @override_settings(REPORT_TIME_ZONE="America/Guayaquil")
    def test_hours_shown_in_report_time_zone(self):
        text = describe("hour", "clicks", date(2026, 12, 5), date(2026, 12, 5), 9, 14, 0.2)
        self.assertIn("12:00 America/Guayaquil", text)  # 09:00 PST is 12:00 in Ecuador
