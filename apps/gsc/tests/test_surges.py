from datetime import date, timedelta

from django.test import SimpleTestCase

from apps.gsc.analysis.surges import (
    KIND_DAY, KIND_HOUR, KIND_REPEAT, Surge, daily_surges, hour_spikes, repeating_hours,
)

D0 = date(2026, 11, 20)
DAYS = [D0 + timedelta(days=i) for i in range(10)]


def background(per_day=((9, 1), (14, 1), (19, 1))):
    """Normal traffic: a few clicks spread over the day, every day."""
    return {(d, h): v for d in DAYS for h, v in per_day}


class HourSpikeTests(SimpleTestCase):
    def test_burst_in_one_hour_flagged(self):
        values = background()
        values[(DAYS[5], 3)] = 12  # 12 clicks at 03:00 on a site doing 3 a day
        [s] = hour_spikes(values, DAYS, "clicks")
        self.assertEqual((s.kind, s.first_date, s.hour, s.value), (KIND_HOUR, DAYS[5], 3, 12))
        self.assertLess(s.baseline, 0.2)

    def test_normal_traffic_not_flagged(self):
        self.assertEqual(hour_spikes(background(), DAYS, "clicks"), [])

    def test_small_absolute_bump_not_flagged(self):
        values = {(DAYS[5], 3): 3}  # 3 clicks: far above an empty site's average, but under 4
        self.assertEqual(hour_spikes(values, DAYS, "clicks"), [])

    def test_busy_site_needs_a_relative_jump(self):
        busy = background(per_day=[(h, 6) for h in range(24)])  # 6 clicks every hour
        busy[(DAYS[5], 3)] = 20  # above the minimum but only ~3x normal
        self.assertEqual(hour_spikes(busy, DAYS, "clicks"), [])
        busy[(DAYS[5], 3)] = 40
        self.assertEqual(len(hour_spikes(busy, DAYS, "clicks")), 1)

    def test_impressions_use_their_own_minimum(self):
        values = background()
        values[(DAYS[5], 3)] = 20
        self.assertEqual(hour_spikes(values, DAYS, "impressions"), [])
        values[(DAYS[5], 3)] = 30
        self.assertEqual(len(hour_spikes(values, DAYS, "impressions")), 1)


class RepeatingHourTests(SimpleTestCase):
    def test_same_hour_two_days_running(self):
        values = background()
        values[(DAYS[3], 6)] = 5
        values[(DAYS[4], 6)] = 4
        [s] = repeating_hours(values, DAYS, "clicks")
        self.assertEqual((s.kind, s.first_date, s.last_date, s.hour, s.value, s.days),
                         (KIND_REPEAT, DAYS[3], DAYS[4], 6, 9, 2))

    def test_one_hour_drift_and_midnight_wrap(self):
        values = {(DAYS[1], 23): 5, (DAYS[2], 0): 5, (DAYS[3], 1): 5}
        [s] = repeating_hours(values, DAYS, "clicks")
        self.assertEqual((s.first_date, s.last_date, s.hour), (DAYS[1], DAYS[3], 23))

    def test_single_day_or_gap_is_not_a_repeat(self):
        values = background()
        values[(DAYS[3], 6)] = 5
        values[(DAYS[5], 6)] = 5  # a day in between without it
        self.assertEqual(repeating_hours(values, DAYS, "clicks"), [])

    def test_different_hours_are_not_a_repeat(self):
        values = {(DAYS[3], 6): 5, (DAYS[4], 15): 5}
        self.assertEqual(repeating_hours(values, DAYS, "clicks"), [])

    def test_hour_must_dominate_the_day(self):
        values = background(per_day=[(h, 1) for h in range(8, 20)])  # 12 clicks spread out
        values[(DAYS[3], 6)] = 3
        values[(DAYS[4], 6)] = 3  # 3 of 15 isn't half the day
        self.assertEqual(repeating_hours(values, DAYS, "clicks"), [])

    def test_two_separate_streaks(self):
        values = {(DAYS[0], 6): 5, (DAYS[1], 6): 5, (DAYS[5], 20): 5, (DAYS[6], 20): 5, (DAYS[7], 20): 5}
        streaks = repeating_hours(values, DAYS, "clicks")
        self.assertEqual([(s.first_date, s.days) for s in streaks], [(DAYS[0], 2), (DAYS[5], 3)])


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
