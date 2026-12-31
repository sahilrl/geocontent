"""The probability-based hourly rules (surges.detect_hourly) on constructed data.

Background: a small site whose pages get a few impressions per daytime hour (08–22) and the odd
click, drawn from a seeded Poisson, so every run sees the same numbers. The site series is the sum
of its pages, as in GSC.
"""

import random
from datetime import date, timedelta
from math import exp

from django.test import SimpleTestCase

from apps.gsc.analysis.surges import KIND_HOUR, KIND_REPEAT, METRICS, Exclusions, detect_hourly

D0 = date(2026, 11, 20)
N_DAYS = 16
DAYS = [D0 + timedelta(days=i) for i in range(N_DAYS)]
END = (D0 + timedelta(days=N_DAYS), 0)  # first incomplete hour: midnight after the last day


def poisson(rng, mean):
    limit, k, p = exp(-mean), 0, 1.0
    while True:
        p *= rng.random()
        if p <= limit:
            return k
        k += 1


def background(n_pages=8, impressions=1.2, clicks=0.06, night=0.15, days=DAYS, seed=1):
    """{page id: {metric: series}}: daytime hours (08–22) at the given rates, nights at `night` of
    them, impressions a little bursty (now and then one searcher brings a few). That matches the
    real pages: impressions' variance/mean ≈ 1.2, clicks' 1.0, and nights are quiet, not empty."""
    rng = random.Random(seed)
    pages = {}
    for pid in range(1, n_pages + 1):
        pages[pid] = {"impressions": {}, "clicks": {}}
        for d in days:
            for h in range(24):
                scale = 1.0 if 8 <= h <= 22 else night
                imp = poisson(rng, impressions * scale * 0.85)
                if imp and rng.random() < 0.15:
                    imp += poisson(rng, 2)
                c = poisson(rng, clicks * scale)
                if imp:
                    pages[pid]["impressions"][(d, h)] = imp
                if c:
                    pages[pid]["clicks"][(d, h)] = c
    return pages


def site_of(pages):
    site = {m: {} for m in METRICS}
    for series in pages.values():
        for m in METRICS:
            for slot, v in series[m].items():
                site[m][slot] = site[m].get(slot, 0) + v
    return site


def add(pages, pid, metric, d, h, v):
    pages.setdefault(pid, {m: {} for m in METRICS})
    pages[pid][metric][(d, h)] = pages[pid][metric].get((d, h), 0) + v


def detect(pages, cutoff=END, first_day=D0, excluded=None, page_first_day=None):
    return detect_hourly(site_of(pages), pages, first_day, cutoff, excluded=excluded,
                         page_first_day=page_first_day)


def flagged_cells(found, metric):
    """(scope, day, hour) covered by any flag: a spike, or a streak's top hours (first day's ±1)."""
    cells = set()
    for scope, s in found:
        if s.metric != metric:
            continue
        for i in range(s.days):
            cells.add((scope, s.first_date + timedelta(days=i), s.hour))
    return cells


def spikes(found, metric=None):
    return {(scope, s.metric, s.first_date, s.hour) for scope, s in found
            if s.kind == KIND_HOUR and (metric is None or s.metric == metric)}


class QuietBackgroundTests(SimpleTestCase):
    def test_background_alone_raises_nothing(self):
        self.assertEqual(detect(background()), [])


class SameHourSpikeTests(SimpleTestCase):
    def test_bot_at_a_quiet_3am_is_flagged_on_nights_1_to_4(self):
        pages = background()
        nights = DAYS[-4:]
        for d in nights:
            add(pages, 3, "impressions", d, 3, 30)
        found = detect(pages)
        # Each night is flagged: as a streak here, since 30 is most of the page's day; spikes
        # inside a streak aren't flagged twice. Nothing is flagged for the site (page 3 carries it).
        self.assertEqual(flagged_cells(found, "impressions"), {(3, d, 3) for d in nights})

    def test_bot_at_a_quiet_3am_as_spikes_on_a_busy_page(self):
        pages = background()
        for d in DAYS:  # page 3 busy all day, so 30 at 03:00 is a spike but not most of the day
            for h in range(8, 23):
                add(pages, 3, "impressions", d, h, 8)
        nights = DAYS[-4:]
        for d in nights:
            add(pages, 3, "impressions", d, 3, 30)
        found = detect(pages)
        self.assertEqual(spikes(found, "impressions"), {(3, "impressions", d, 3) for d in nights})
        # night 4's history holds nights 1–3, but they were flagged and are left out: λ doesn't rise
        first, last = (next(s for p, s in found if s.first_date == d) for d in (nights[0], nights[-1]))
        self.assertLess(last.baseline, first.baseline * 1.2)

    def test_four_random_impressions_at_a_quiet_hour_are_not_flagged(self):
        pages = background()
        add(pages, 3, "impressions", DAYS[-1], 3, 4)
        self.assertEqual(detect(pages), [])

    def test_a_normal_busy_hour_is_not_flagged(self):
        pages = background()
        add(pages, 3, "impressions", DAYS[-1], 14, 3)  # a little above its usual ~1.2
        self.assertEqual(detect(pages), [])

    def test_bot_spread_thinly_across_pages_flags_the_site_only(self):
        pages = background(n_pages=20)
        for pid in pages:
            add(pages, pid, "impressions", DAYS[-1], 3, 2)  # 40 in all, 2 per page
        self.assertEqual(spikes(detect(pages)), {(None, "impressions", DAYS[-1], 3)})

    def test_one_page_carrying_the_extra_flags_the_page_not_the_site(self):
        pages = background()
        add(pages, 2, "impressions", DAYS[-1], 3, 30)
        self.assertEqual(spikes(detect(pages)), {(2, "impressions", DAYS[-1], 3)})

    def test_page_with_no_click_history_gets_ten_clicks(self):
        pages = background()
        for d in DAYS:  # page 9: impressions every day, never a click
            add(pages, 9, "impressions", d, 11, 2)
        add(pages, 9, "clicks", DAYS[-1], 11, 10)
        self.assertEqual(spikes(detect(pages), "clicks"), {(9, "clicks", DAYS[-1], 11)})

    def test_new_pages_first_impressions_are_not_flagged(self):
        for n in (2, 3):
            pages = background()
            add(pages, 99, "impressions", DAYS[-1], 14, n)  # page 99 didn't exist before
            with self.subTest(impressions=n):
                self.assertEqual(spikes(detect(pages)), set())

    def test_missing_hours_count_as_zero(self):
        # Page 3 has no row at 03:00 on any day (GSC sends none); the hour is still judged, at λ ≈ 0.
        pages = background(night=0)
        self.assertFalse(any(slot[1] == 3 for slot in pages[3]["impressions"]))
        add(pages, 3, "impressions", DAYS[-1], 3, 30)
        self.assertIn((3, "impressions", DAYS[-1], 3), spikes(detect(pages)))

    def test_future_and_incomplete_hours_are_skipped(self):
        pages = background()
        add(pages, 3, "impressions", DAYS[-1], 3, 30)
        add(pages, 3, "impressions", DAYS[-1], 5, 30)
        found = detect(pages, cutoff=(DAYS[-1], 5))  # 05:00 is GSC's first incomplete hour
        self.assertEqual(spikes(found), {(3, "impressions", DAYS[-1], 3)})
        self.assertEqual(detect(pages, cutoff=(DAYS[-1], 3)), [])

    def test_needs_five_days_of_history(self):
        pages = background(days=DAYS[-5:])
        add(pages, 3, "impressions", DAYS[-1], 3, 30)  # 4 history days only
        self.assertEqual(detect(pages, first_day=DAYS[-5]), [])

    def test_impressions_overdispersion_widens_the_test(self):
        """The same 7 impressions at noon: flagged on a calm page, not on one whose impressions
        come in bursts (its φ is well above 1)."""
        calm = background(impressions=0.3)
        add(calm, 4, "impressions", DAYS[-1], 12, 7)
        self.assertIn((4, "impressions", DAYS[-1], 12), spikes(detect(calm)))

        bursty = background(impressions=0.3)
        rng = random.Random(7)
        for d in DAYS[:-1]:  # page 4 gets bursts of 6 on about a third of its days
            if rng.random() < 0.3:
                add(bursty, 4, "impressions", d, rng.randrange(8, 23), 6)
        add(bursty, 4, "impressions", DAYS[-1], 12, 7)
        self.assertNotIn((4, "impressions", DAYS[-1], 12), spikes(detect(bursty)))


class StreakTests(SimpleTestCase):
    def test_same_hour_every_day_is_one_streak_and_not_also_spikes(self):
        pages = background()
        bot_days = DAYS[-3:]
        for d in bot_days:
            add(pages, 5, "impressions", d, 3, 40)  # 40 of the page's ~58 impressions that day
        found = detect(pages)
        [(scope, s)] = [(p, s) for p, s in found if s.kind == KIND_REPEAT]
        self.assertEqual((scope, s.metric, s.first_date, s.last_date, s.hour), (5, "impressions",
                                                                                 bot_days[0], bot_days[-1], 3))
        self.assertNotIn((5, "impressions", bot_days[1], 3), spikes(found))

    def test_hour_drift_and_midnight_wrap(self):
        pages = background()
        for d, h in zip(DAYS[-3:], (23, 0, 1)):
            add(pages, 5, "impressions", d, h, 40)
        [s] = [s for _, s in detect(pages) if s.kind == KIND_REPEAT]
        self.assertEqual((s.first_date, s.last_date, s.hour), (DAYS[-3], DAYS[-1], 23))

    def test_spread_out_day_is_not_concentrated(self):
        pages = background()
        for d in DAYS[-3:]:
            add(pages, 5, "impressions", d, 3, 5)  # 5 of ~23: under 40%
        self.assertEqual([s for _, s in detect(pages) if s.kind == KIND_REPEAT], [])

    def test_site_streak_suppressed_when_one_page_carries_it(self):
        pages = background()
        for d in DAYS[-3:]:
            add(pages, 5, "impressions", d, 3, 300)  # so big the site's day is concentrated too
        streaks = [(p, s) for p, s in detect(pages) if s.kind == KIND_REPEAT]
        self.assertEqual([p for p, _ in streaks], [5])

    def test_twenty_two_day_bot_stays_one_streak(self):
        """A bot at 03:00 for 22 days: judged day by day as earlier runs would have, it never
        becomes its own normal (its days are left out of p0's history), even once every history
        day is excluded and p0 falls back to 1/24."""
        days = [D0 + timedelta(days=i) for i in range(36)]
        pages = background(days=days)
        bot = days[8:30]  # 22 days, starting once there's history
        for d in bot:
            add(pages, 5, "impressions", d, 3, 40)
        flagged = set()  # what earlier runs flagged, passed back in as `excluded`
        streak = None
        for today in bot[1:]:
            cutoff = (today + timedelta(days=1), 0)
            first = max(D0, today - timedelta(days=23))  # each run loads TEST_DAYS + HISTORY_DAYS
            excl = Exclusions(days={(5, "impressions"): set(flagged)})
            found = detect_hourly(site_of(pages), pages, first, cutoff, excluded=excl,
                                  page_first_day={pid: D0 for pid in pages})
            [s] = [s for p, s in found if p == 5 and s.kind == KIND_REPEAT and s.metric == "impressions"]
            self.assertEqual(s.last_date, today)
            if streak:  # continues: starts no later than the previous run's last day + 1
                self.assertLessEqual(s.first_date, streak.last_date + timedelta(days=1))
            streak = s
            flagged |= {s.first_date + timedelta(days=i) for i in range(s.days)}
        self.assertEqual(streak.last_date, bot[-1])
