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

from dataclasses import dataclass
from datetime import date, timedelta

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

KIND_HOUR, KIND_REPEAT, KIND_DAY = "hour", "repeat", "day"


@dataclass(frozen=True)
class Surge:
    kind: str
    metric: str
    first_date: date
    last_date: date
    hour: int | None      # Pacific Time hour of day; first day's hour for "repeat"
    value: int            # the surging amount (for "repeat": summed over the streak)
    baseline: float       # what was normal (average hour or day); 0 for "repeat"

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
