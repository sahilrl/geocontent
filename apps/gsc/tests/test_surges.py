"""Daily surge rule and flag keys. The hourly rules are tested in test_hourly_stats."""

from datetime import date, timedelta

from django.test import SimpleTestCase

from apps.gsc.analysis.surges import KIND_DAY, KIND_REPEAT, Surge, daily_surges

D0 = date(2026, 11, 20)
DAYS = [D0 + timedelta(days=i) for i in range(10)]


class DailySurgeTests(SimpleTestCase):
    def setUp(self):
        self.start = date(2026, 10, 1)
        self.daily = {self.start + timedelta(days=i): 2 for i in range(60)}  # 2 clicks a day

    def test_day_far_above_its_history(self):
        spike = self.start + timedelta(days=50)
        self.daily[spike] = 15
        [s] = daily_surges(self.daily, self.start, spike - timedelta(days=5), spike + timedelta(days=5), "clicks")
        self.assertEqual((s.kind, s.first_date, s.value, s.baseline), (KIND_DAY, spike, 15, 2.0))

    def test_steady_days_not_flagged(self):
        self.assertEqual(daily_surges(self.daily, self.start, self.start, self.start + timedelta(days=59), "clicks"), [])

    def test_steady_growth_is_not_a_surge(self):
        # Real shape from electricistaguayaquil24h.com: impressions 30/day rising to 150/day in a month.
        growing = {self.start + timedelta(days=i): 30 + 4 * i for i in range(35)}
        last = self.start + timedelta(days=34)
        self.assertEqual(daily_surges(growing, self.start, last - timedelta(days=13), last, "impressions"), [])

    def test_spike_on_a_growing_site_still_flagged(self):
        growing = {self.start + timedelta(days=i): 30 + 4 * i for i in range(35)}
        last = self.start + timedelta(days=34)
        growing[last] = 600  # ~4x the recent level
        [s] = daily_surges(growing, self.start, last, last, "impressions")
        self.assertEqual(s.value, 600)

    def test_first_days_of_a_site_need_history(self):
        self.daily[self.start + timedelta(days=3)] = 30
        self.assertEqual(daily_surges(self.daily, self.start, self.start, self.start + timedelta(days=5), "clicks"), [])

    def test_missing_days_count_as_zero(self):
        sparse = {self.start + timedelta(days=40): 6}  # nothing else in 28 days: baseline 0, floor 1
        [s] = daily_surges(sparse, self.start, self.start + timedelta(days=40), self.start + timedelta(days=40), "clicks")
        self.assertEqual(s.value, 6)


class KeyTests(SimpleTestCase):
    def test_repeat_key_stable_as_streak_grows(self):
        a = Surge(KIND_REPEAT, "clicks", D0, D0 + timedelta(days=1), 6, 9, 0)
        b = Surge(KIND_REPEAT, "clicks", D0, D0 + timedelta(days=2), 6, 14, 0)
        self.assertEqual(a.key("p1"), b.key("p1"))
        self.assertNotEqual(a.key("p1"), a.key("all"))
