"""
Flag suspicious surges in clicks or impressions, usually bots. Flag only: nothing is changed or
removed from the numbers the classifier uses.

Three rules, each run for clicks and for impressions, for the whole property and for each page:

    hour     one hour far above the scope's usual hour (a burst within a single day)
    repeat   the same hour of the day (±1) dominates the day on 2+ consecutive days
             (a scheduled bot; ±1 absorbs drift and the PST/PDT switch)
    day      one day far above normal: the higher of the 7-day and 28-day averages before it

Hourly rules read GSC's hourly data (last ~10 days, Pacific Time hours). The daily rule reads the
complete, finalized daily data, so it also covers history the hourly data no longer has.

Thresholds are deliberately absolute *and* relative: on sites with a few clicks a day, "5× the
usual" alone would fire on 1 click, and a fixed minimum alone would ignore what's normal.
"""

from dataclasses import dataclass, field
from datetime import date, timedelta

from apps.gsc.analysis.stats import binom_tail, count_tail

METRICS = ("clicks", "impressions")

# hour: one hour at least HOUR_FACTOR × the scope's average hour, and at least HOUR_MIN.
HOUR_MIN = {"clicks": 4, "impressions": 25}
HOUR_FACTOR = 5

# repeat: on each day the top hour holds REPEAT_SHARE of the day and at least REPEAT_MIN,
# at the same hour (±HOUR_TOLERANCE) on REPEAT_DAYS or more consecutive days.
REPEAT_MIN = {"clicks": 3, "impressions": 10}
REPEAT_SHARE = 0.5
REPEAT_DAYS = 2
HOUR_TOLERANCE = 1

# day: one day at least DAILY_FACTOR × normal, and at least DAILY_MIN. Normal is the higher of the
# averages over the RECENT_DAYS and BASELINE_DAYS before it: a growing site's 28-day average lags
# behind, which made ordinary days of a young, growing site look like surges on real data.
# Needs MIN_BASELINE_DAYS of history so a site's first days aren't "surges".
DAILY_MIN = {"clicks": 5, "impressions": 100}
DAILY_FACTOR = 3
RECENT_DAYS = 7
BASELINE_DAYS = 28
MIN_BASELINE_DAYS = 7

# ── Probability-based hourly rules ─────────────────────────────────────────────────────────────
# Every number the hourly rules use. Hours and days here are local hours in REPORT_TIME_ZONE.
HISTORY_DAYS = 14       # history: the previous 14 days of the same hour (or the whole day)
MIN_HISTORY_DAYS = 5    # skip a day with fewer stored history days than this
PRIOR_DAYS = 2          # imaginary days pulling λ toward the scope's (and a page toward the site's) average
# A bot is kept out of its own baseline by leaving flagged hours (spikes) and streak days out of
# the history, from this run and from earlier runs' flags, not by dropping the top days: dropping
# the top 3 of 5–14 days pushed λ far below the true rate for sparse hours (measured: 5.7–9.2
# false flags per property-run on bot-free traffic vs ≤ 0.4 nominal).
FAMILY_ALPHA = 0.05     # spike: chance of any false alarm in one day's tests (Bonferroni)
SPIKE_FACTOR = 3        # spike: value must also be at least this × λ
SITE_PAGE_SHARE = 0.5   # site flag only if no single page holds more than this share of the extra
STREAK_SHARE = 0.4      # streak: the day's top hour holds at least this share of the day
STREAK_ALPHA = 0.01     # streak: p-value (× 24, the top hour is picked after looking) below this
STREAK_DAYS = 2         # streak: this many consecutive concentrated days
TEST_DAYS = 10          # spikes are tested on the most recent 10 days (GSC serves / revises ~10)
# HOUR_TOLERANCE (±1 hour, circular) is shared with the streak rule below.

KIND_HOUR, KIND_REPEAT, KIND_DAY = "hour", "repeat", "day"


@dataclass(frozen=True)
class Surge:
    kind: str
    metric: str
    first_date: date
    last_date: date
    hour: int | None      # Pacific Time hour of day; first day's hour for "repeat"
    value: int            # the surging amount (for "repeat": summed over the streak)
    baseline: float       # what was normal: λ for an hour, the average day for "day"; 0 for "repeat"
    p_value: float | None = None  # spike: tail probability at λ; streak: the weakest day's (× 24)

    @property
    def days(self) -> int:
        return (self.last_date - self.first_date).days + 1

    def key(self, scope: str) -> str:
        """Identity across runs: a streak keeps its key as it grows, so it's posted once."""
        if self.kind == KIND_REPEAT:
            return f"repeat:{self.metric}:{scope}:{self.first_date}"
        if self.kind == KIND_HOUR:
            return f"hour:{self.metric}:{scope}:{self.first_date}:{self.hour}"
        return f"day:{self.metric}:{scope}:{self.first_date}"


def _hour_distance(a: int, b: int) -> int:
    d = abs(a - b) % 24
    return min(d, 24 - d)  # 23:00 and 00:00 are one hour apart


def hour_spikes(values: dict[tuple[date, int], int], days: list[date], metric: str) -> list[Surge]:
    """`values`: {(day, hour): amount} for one scope; `days`: every day in the window."""
    slots = len(days) * 24
    total = sum(values.values())
    found = []
    for (day, hour), v in sorted(values.items()):
        baseline = (total - v) / (slots - 1) if slots > 1 else 0.0  # average of the other hours
        if v >= HOUR_MIN[metric] and v >= HOUR_FACTOR * baseline:
            found.append(Surge(KIND_HOUR, metric, day, day, hour, v, baseline))
    return found


def repeating_hours(values: dict[tuple[date, int], int], days: list[date], metric: str) -> list[Surge]:
    dominant = {}  # day -> (hour, amount) when one hour dominates that day
    for day in days:
        by_hour = {h: v for (d, h), v in values.items() if d == day and v}
        if not by_hour:
            continue
        hour, v = max(by_hour.items(), key=lambda hv: (hv[1], -hv[0]))
        if v >= REPEAT_MIN[metric] and v >= REPEAT_SHARE * sum(by_hour.values()):
            dominant[day] = (hour, v)

    found, streak = [], []
    for day in sorted(dominant):
        hour, _ = dominant[day]
        prev = streak[-1] if streak else None
        if prev and day - prev == timedelta(days=1) and _hour_distance(dominant[prev][0], hour) <= HOUR_TOLERANCE:
            streak.append(day)
            continue
        found += _streak_surge(streak, dominant, metric)
        streak = [day]
    found += _streak_surge(streak, dominant, metric)
    return found


def _streak_surge(streak, dominant, metric) -> list[Surge]:
    if len(streak) < REPEAT_DAYS:
        return []
    value = sum(dominant[d][1] for d in streak)
    return [Surge(KIND_REPEAT, metric, streak[0], streak[-1], dominant[streak[0]][0], value, 0.0)]


def daily_surges(daily: dict[date, int], data_start: date, check_from: date, check_to: date,
                 metric: str) -> list[Surge]:
    """`daily`: {day: amount}; days without a row count as 0 from `data_start` on."""
    found = []
    day = max(check_from, data_start)
    while day <= check_to:
        history = [day - timedelta(days=i) for i in range(1, BASELINE_DAYS + 1)]
        history = [d for d in history if d >= data_start]
        if len(history) >= MIN_BASELINE_DAYS:
            recent = history[:RECENT_DAYS]
            baseline = max(sum(daily.get(d, 0) for d in history) / len(history),
                           sum(daily.get(d, 0) for d in recent) / len(recent))
            v = daily.get(day, 0)
            if v >= DAILY_MIN[metric] and v >= DAILY_FACTOR * max(baseline, 1.0):
                found.append(Surge(KIND_DAY, metric, day, day, None, v, baseline))
        day += timedelta(days=1)
    return found


# ── Probability-based hourly detection ─────────────────────────────────────────────────────────

Series = dict[tuple[date, int], int]  # {(local day, local hour): value}; a missing hour is 0
Scope = int | None                     # a page id, or None for the whole site


@dataclass
class Exclusions:
    """History left out per (scope, metric): streak days and flagged spike hours.

    Filled with earlier runs' flags by the caller, then with this run's finds as days are judged.
    """

    days: dict[tuple[Scope, str], set[date]] = field(default_factory=dict)
    cells: dict[tuple[Scope, str], set[tuple[date, int]]] = field(default_factory=dict)

    def day_set(self, scope, metric) -> set[date]:
        return self.days.setdefault((scope, metric), set())

    def cell_set(self, scope, metric) -> set[tuple[date, int]]:
        return self.cells.setdefault((scope, metric), set())


@dataclass(frozen=True)
class Expected:
    """What's normal for one scope, metric and day: λ and the predictive dispersion per hour."""

    lam: list[float]
    dispersion: list[float]  # φ + 1/(kept days + PRIOR_DAYS): λ is an estimate, not the truth


class _Model:
    """Expected rates per (scope, metric, day), cached. scope None = the whole site."""

    def __init__(self, site: dict[str, Series], pages: dict[int, dict[str, Series]], first_day: date,
                 page_first_day: dict[int, date], excl: Exclusions):
        self.site, self.pages, self.first_day = site, pages, first_day
        self.page_first_day, self.excl = page_first_day, excl
        self._cache = {}

    def series(self, scope, metric) -> Series:
        return self.site[metric] if scope is None else self.pages[scope][metric]

    def history(self, d: date) -> list[date]:
        """Stored days among the HISTORY_DAYS before d."""
        return [d - timedelta(days=i) for i in range(HISTORY_DAYS, 0, -1)
                if d - timedelta(days=i) >= self.first_day]

    def is_new(self, page_id, d: date) -> bool:
        """No stored row for the page before d: no history of its own to judge it by."""
        return self.page_first_day.get(page_id, d) >= d

    def _kept(self, scope, metric, hist, h):
        """History values at hour h, leaving out streak days and flagged hours."""
        days, cells, series = self.excl.day_set(scope, metric), self.excl.cell_set(scope, metric), \
            self.series(scope, metric)
        return [series.get((x, h), 0) for x in hist if x not in days and (x, h) not in cells]

    def expect(self, scope, metric, d: date) -> Expected | None:
        """None if the day can't be tested: under MIN_HISTORY_DAYS stored days, or no site history."""
        key = (scope, metric, d)
        if key not in self._cache:
            self._cache[key] = self._expect(scope, metric, d)
        return self._cache[key]

    def _expect(self, scope, metric, d):
        hist = self.history(d)
        if len(hist) < MIN_HISTORY_DAYS:
            return None
        kept = {h: self._kept(None, metric, hist, h) for h in range(24)}
        site_total, site_hours = sum(map(sum, kept.values())), sum(map(len, kept.values()))
        if site_total == 0 or site_hours == 0:
            return None  # a site with no history for the metric: skip it, site and pages
        site_rate = site_total / site_hours
        if scope is None:
            return _expected(kept, site_rate)

        active = sum(1 for pid in self.pages if any(self.pages[pid][metric].get((x, h), 0)
                                                     for x in hist for h in range(24)))
        page_rate = site_rate / max(active, 1)
        if self.is_new(scope, d):  # judged like a typical page: the site's per-page λ and φ
            site = self.expect(None, metric, d)
            return Expected([lam / max(active, 1) for lam in site.lam], site.dispersion)
        kept = {h: self._kept(scope, metric, hist, h) for h in range(24)}
        weight = PRIOR_DAYS * 24
        prior = (sum(map(sum, kept.values())) + weight * page_rate) / (sum(map(len, kept.values())) + weight)
        return _expected(kept, prior)

    def forget(self, d: date) -> None:
        """Drop cached expectations for days after d (new exclusions change their history)."""
        self._cache = {k: v for k, v in self._cache.items() if k[2] <= d}

    def page_dominates(self, metric, d: date, h: int) -> bool:
        """True if one page holds more than SITE_PAGE_SHARE of the site's extra traffic at (d, h)."""
        site = self.expect(None, metric, d)
        if site is None:
            return False
        extra = self.site[metric].get((d, h), 0) - site.lam[h]
        if extra <= 0:
            return False
        for page_id in self.pages:
            page = self.expect(page_id, metric, d)
            if page and self.pages[page_id][metric].get((d, h), 0) - page.lam[h] > SITE_PAGE_SHARE * extra:
                return True
        return False


def _expected(kept: dict[int, list[int]], prior: float) -> Expected:
    """λ per hour pulled toward `prior`; φ = Σ(x − λ)² / Σλ over kept cells (min 1), plus each
    hour's estimation spread 1/(kept days + PRIOR_DAYS) (the Poisson–Gamma predictive)."""
    lams, num, den = [], 0.0, 0.0
    for h in range(24):
        values = kept[h]
        lam = (sum(values) + PRIOR_DAYS * prior) / (len(values) + PRIOR_DAYS)
        lams.append(lam)
        num += sum((x - lam) ** 2 for x in values)
        den += lam * len(values)
    phi = max(1.0, num / den) if den > 0 else 1.0
    return Expected(lams, [phi + 1 / (len(kept[h]) + PRIOR_DAYS) for h in range(24)])


@dataclass
class _Streak:
    surge: Surge
    cells: list[tuple[date, int]] = field(default_factory=list)  # each day's top hour


def _concentrated_days(model: _Model, scope, metric: str, days: list[date], cutoff: tuple[date, int]
                       ) -> dict[date, tuple[int, int, float]]:
    """{day: (top hour, top value, p × 24)} for complete days whose top hour is unusually full.

    Days are judged in date order; each concentrated day joins the scope's excluded days (which
    already hold earlier runs' streak days), so a long-running bot never becomes its own normal.
    """
    series = model.series(scope, metric)
    excluded = model.excl.day_set(scope, metric)
    found = {}
    for d in days:
        if d >= cutoff[0]:  # only complete days
            break
        hist = model.history(d)
        if len(hist) < MIN_HISTORY_DAYS:  # stored days, counted before the exclusion
            continue
        by_hour = [series.get((d, h), 0) for h in range(24)]
        n = sum(by_hour)
        top = max(by_hour)
        if n == 0 or top < STREAK_SHARE * n:
            continue
        h = by_hour.index(top)  # the earlier hour on a tie
        kept = [x for x in hist if x not in excluded]
        p0 = (sum(series.get((x, h), 0) for x in kept) + 1) / (_total(series, kept) + 24)
        p = 24 * binom_tail(top, n, p0)
        if p >= STREAK_ALPHA:
            continue
        if scope is None and model.page_dominates(metric, d, h):
            continue  # one page's streak covers it
        found[d] = (h, top, p)
        excluded.add(d)
    return found


def _total(series: Series, days) -> int:
    return sum(series.get((d, h), 0) for d in days for h in range(24))


def _streaks(model: _Model, scope, metric: str, days, cutoff) -> list[_Streak]:
    conc = _concentrated_days(model, scope, metric, days, cutoff)
    out, run = [], []

    def close():
        if len(run) >= STREAK_DAYS:
            out.append(_Streak(
                Surge(KIND_REPEAT, metric, run[0], run[-1], conc[run[0]][0],
                      sum(conc[d][1] for d in run), 0.0, max(conc[d][2] for d in run)),
                [(d, conc[d][0]) for d in run],
            ))

    for d in sorted(conc):
        prev = run[-1] if run else None
        if prev and d - prev == timedelta(days=1) and \
                _hour_distance(conc[prev][0], conc[d][0]) <= HOUR_TOLERANCE:
            run.append(d)
            continue
        close()
        run = [d]
    close()
    return out


def detect_hourly(site: dict[str, Series], pages: dict[int, dict[str, Series]], first_day: date,
                  cutoff: tuple[date, int], *, page_first_day: dict[int, date] | None = None,
                  excluded: Exclusions | None = None) -> list[tuple[Scope, Surge]]:
    """Spikes and streaks for one property. Returns (scope, surge); scope None = the whole site.

    site / pages[id]: {metric: Series} in local hours. first_day: the first stored local day.
    cutoff: the first incomplete (local day, hour); it and everything after are ignored.
    page_first_day: each page's first stored local day (default: its first day in `pages`).
    excluded: earlier runs' streak days and spike hours, left out of the history.
    """
    excl = excluded or Exclusions()
    if page_first_day is None:
        page_first_day = {pid: min((slot[0] for m in METRICS for slot, v in series[m].items() if v),
                                   default=cutoff[0]) for pid, series in pages.items()}
    last_day = cutoff[0] if cutoff[1] > 0 else cutoff[0] - timedelta(days=1)
    if last_day < first_day:
        return []
    days = [first_day + timedelta(days=i) for i in range((last_day - first_day).days + 1)]
    test_from = last_day - timedelta(days=TEST_DAYS - 1)
    model = _Model(site, pages, first_day, page_first_day, excl)
    scopes = [None, *pages]
    found, covered = [], set()

    for metric in METRICS:
        for scope in scopes:
            for streak in _streaks(model, scope, metric, days, cutoff):
                covered.update((scope, metric, d, h) for d, h in streak.cells)
                if streak.surge.last_date >= test_from:
                    found.append((scope, streak.surge))
    model.forget(first_day - timedelta(days=1))  # streak days now excluded: recompute λ

    # Spikes, day by day from the first judgeable day, so each day's flags leave later days'
    # history; only the last TEST_DAYS are reported (earlier ones were reported by earlier runs).
    for d in days:
        metrics = [m for m in METRICS if model.expect(None, m, d) is not None]
        if not metrics:
            continue
        alpha = FAMILY_ALPHA / (len(scopes) * len(metrics) * 24)  # one day's tests
        for metric in metrics:
            for h in range(24):
                if (d, h) >= cutoff:
                    break
                for scope in scopes:
                    if (scope, metric, d, h) in covered:
                        continue
                    exp_ = model.expect(scope, metric, d)
                    lam, v = exp_.lam[h], model.series(scope, metric).get((d, h), 0)
                    if v < SPIKE_FACTOR * lam:
                        continue
                    p = count_tail(v, lam, exp_.dispersion[h])
                    if p >= alpha:
                        continue
                    if scope is None and model.page_dominates(metric, d, h):
                        continue
                    excl.cell_set(scope, metric).add((d, h))
                    if d >= test_from:
                        found.append((scope, Surge(KIND_HOUR, metric, d, d, h, v, lam, p)))
        model.forget(d)
    return found
