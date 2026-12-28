from datetime import date, timedelta
from io import StringIO

from django.core.management import call_command
from django.test import TestCase
from django.utils import timezone

from apps.gsc.analysis.surge_run import Found, _hourly, describe, save_flags
from apps.gsc.analysis.surges import KIND_HOUR, KIND_REPEAT, Surge
from apps.gsc.ingest.base import FINAL_LAG_DAYS, GSC_TZ, gsc_today
from apps.gsc.models import DailyTotal, GscProperty, HourlyFetch, HourlyRow, Page, PageTotalRow, SurgeFlag
from apps.gsc.tests.hourly_helpers import add_background, add_hour, at, local_today


class SurgeCommandTests(TestCase):
    def setUp(self):
        self.today = gsc_today()
        self.prop = GscProperty.objects.create(site_url="sc-domain:x.com", is_active=True,
                                               earliest_available_date=self.today - timedelta(days=90))
        self.page = Page.objects.create(property=self.prop, url="https://x.com/a/")

    def hour(self, day, h, clicks=0, impressions=0, page=None):
        add_hour(self.prop, day, h, clicks=clicks, impressions=impressions, page=page)

    def run_cmd(self, **opts):
        out = StringIO()
        call_command("gsc_surges", stdout=out, **opts)
        return out.getvalue()

    def background(self, page=None):
        add_background(self.prop, page=page)  # local days 2–9 ago at 09, 14, 19

    def test_hour_burst_flagged_for_site(self):
        self.background()
        burst_day = local_today() - timedelta(days=2)
        HourlyRow.objects.filter(page__isnull=True, hour=at(burst_day, 9)).update(clicks=14)
        out = self.run_cmd()

        flag = SurgeFlag.objects.get(kind="hour", metric="clicks")
        self.assertEqual((flag.page, flag.first_date, flag.hour, flag.value), (None, burst_day, 9, 14))
        self.assertIn("whole site", out)
        self.assertIn("14 clicks in the hour from 09:00 America/Guayaquil", out)

    def test_repeating_hour_on_a_page(self):
        self.background()
        self.background(page=self.page)
        for day in [local_today() - timedelta(days=3), local_today() - timedelta(days=2)]:
            self.hour(day, 4, clicks=5, impressions=6, page=self.page)
            self.hour(day, 4, clicks=5, impressions=6)  # the site total includes the page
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
        self.hour(local_today() - timedelta(days=2), 3, clicks=14)
        self.run_cmd()
        self.run_cmd()
        self.assertEqual(SurgeFlag.objects.filter(kind="hour", metric="clicks").count(), 1)

    def test_dry_run_saves_nothing(self):
        self.background()
        self.hour(local_today() - timedelta(days=2), 3, clicks=14)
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

    def test_hours_shown_in_report_time_zone(self):
        text = describe("hour", "clicks", date(2026, 12, 5), date(2026, 12, 5), 9, 14, 0.2)
        self.assertIn("09:00 America/Guayaquil", text)  # hours are already local
        self.assertIn("expected about 0.2 at that hour", text)

    def test_hours_grouped_in_report_time_zone(self):
        """A hit at 03:00 Guayaquil is hour 3, though it's 00:00 in GSC's Pacific Time."""
        self.background()
        d = local_today() - timedelta(days=2)
        pacific = at(d, 3).astimezone(GSC_TZ)  # stored as GSC sends it: Pacific Time
        self.assertEqual(pacific.hour, 0)
        HourlyRow.objects.create(property=self.prop, clicks=14, fetched_at=timezone.now(), hour=pacific)
        self.run_cmd()
        flag = SurgeFlag.objects.get(kind="hour", metric="clicks")
        self.assertEqual((flag.first_date, flag.hour), (d, 3))

    def test_incomplete_and_future_hours_are_skipped(self):
        self.background()
        today = local_today()
        self.hour(today - timedelta(days=1), 3, clicks=14)
        HourlyFetch.objects.create(property=self.prop, first_incomplete_hour=at(today - timedelta(days=1), 3),
                                   fetched_at=timezone.now())
        self.run_cmd()  # 03:00 yesterday is GSC's first incomplete hour: not judged
        self.assertFalse(SurgeFlag.objects.filter(kind="hour").exists())
        HourlyFetch.objects.update(first_incomplete_hour=at(today - timedelta(days=1), 4))
        self.run_cmd()
        self.assertTrue(SurgeFlag.objects.filter(kind="hour", hour=3).exists())

    def test_no_fetch_record_cuts_at_the_current_hour(self):
        self.background()
        today = local_today()
        self.hour(today - timedelta(days=1), 3, clicks=14)
        site, pages, first_day, cutoff, _, _ = _hourly(self.prop, at(today, 10) + timedelta(minutes=25))
        self.assertEqual(cutoff, (today, 10))


class StableFlagTests(TestCase):
    """A later run that differs slightly never deletes or re-posts a flag."""

    def setUp(self):
        self.prop = GscProperty.objects.create(site_url="sc-domain:x.com", is_active=True)
        self.page = Page.objects.create(property=self.prop, url="https://x.com/a/")
        self.d = date(2026, 12, 20)

    def spike(self, page_id=None, value=14, hour=3):
        return Found(page_id, None, Surge(KIND_HOUR, "clicks", self.d, self.d, hour, value, 0.1, 1e-9))

    def test_revised_value_updates_without_reposting(self):
        [flag] = save_flags(self.prop, [self.spike()])
        SurgeFlag.objects.update(notified_at=timezone.now())
        save_flags(self.prop, [self.spike(value=13)])  # GSC revised the hour
        flag.refresh_from_db()
        self.assertEqual((flag.value, SurgeFlag.objects.count()), (13, 1))
        self.assertIsNotNone(flag.notified_at)

    def test_site_flag_that_becomes_a_page_flag_is_not_posted_again(self):
        save_flags(self.prop, [self.spike()])
        SurgeFlag.objects.update(notified_at=timezone.now())
        [page_flag] = save_flags(self.prop, [self.spike(page_id=self.page.id)])
        self.assertIsNotNone(page_flag.notified_at)
        self.assertEqual(SurgeFlag.objects.count(), 2)  # kept, but only the first was posted

    def test_different_pages_are_separate_events(self):
        other = Page.objects.create(property=self.prop, url="https://x.com/b/")
        save_flags(self.prop, [self.spike(page_id=self.page.id)])
        SurgeFlag.objects.update(notified_at=timezone.now())
        [flag] = save_flags(self.prop, [self.spike(page_id=other.id)])
        self.assertIsNone(flag.notified_at)

    def test_streak_moved_to_a_page_keeps_posted_state(self):
        site = Found(None, None, Surge(KIND_REPEAT, "clicks", self.d, self.d + timedelta(days=2), 3, 30, 0.0))
        save_flags(self.prop, [site])
        SurgeFlag.objects.update(notified_at=timezone.now())
        page = Found(self.page.id, None, Surge(KIND_REPEAT, "clicks", self.d + timedelta(days=1),
                                               self.d + timedelta(days=3), 4, 30, 0.0))
        [flag] = save_flags(self.prop, [page])
        self.assertIsNotNone(flag.notified_at)

    def test_flag_not_found_again_is_kept(self):
        save_flags(self.prop, [self.spike()])
        save_flags(self.prop, [])
        self.assertEqual(SurgeFlag.objects.count(), 1)

    def test_earlier_flags_are_left_out_of_the_history(self):
        add_background(self.prop)
        today = local_today()
        streak_from = today - timedelta(days=5)
        SurgeFlag.objects.create(property=self.prop, page=self.page, key="r", kind=KIND_REPEAT,
                                 metric="impressions", first_date=streak_from,
                                 last_date=streak_from + timedelta(days=2), hour=3, value=90, baseline=0)
        SurgeFlag.objects.create(property=self.prop, key="h", kind=KIND_HOUR, metric="clicks",
                                 first_date=today - timedelta(days=3), last_date=today - timedelta(days=3),
                                 hour=9, value=14, baseline=0.1)
        *_, excl = _hourly(self.prop, timezone.now())
        self.assertEqual(excl.day_set(self.page.id, "impressions"),
                         {streak_from + timedelta(days=i) for i in range(3)})
        self.assertEqual(excl.cell_set(None, "clicks"), {(today - timedelta(days=3), 9)})
