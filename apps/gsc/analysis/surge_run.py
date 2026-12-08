"""
Run the surge rules for one property: gather hourly and daily numbers per scope (the whole
property and each page), detect, describe, and save as SurgeFlag rows.
"""

from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from django.conf import settings
from django.db.models import Min

from apps.gsc.analysis.surges import (
    KIND_DAY, KIND_HOUR, KIND_REPEAT, METRICS, Surge, daily_surges, hour_spikes, repeating_hours,
)
from apps.gsc.ingest.base import FINAL_LAG_DAYS, GSC_TZ
from apps.gsc.models import DailyTotal, GscProperty, HourlyRow, Page, PageTotalRow, SearchType, SurgeFlag

HOURLY_WINDOW_DAYS = 14  # hourly history judged per run (GSC serves ~10; older stays stored)
DAILY_CHECK_DAYS = 14    # most recent finalized days checked by the daily rule


@dataclass(frozen=True)
class Found:
    page_id: int | None  # None = whole property
    url: str | None
    surge: Surge

    @property
    def key(self) -> str:
        return self.surge.key(str(self.page_id) if self.page_id else "all")


def _hourly(prop: GscProperty, today: date):
    """{scope page id or None: {metric: {(day, hour): amount}}} and the window's days."""
    since = today - timedelta(days=HOURLY_WINDOW_DAYS)
    rows = HourlyRow.objects.filter(
        property=prop, search_type=SearchType.WEB,
        hour__gte=datetime(since.year, since.month, since.day, tzinfo=GSC_TZ),
    ).values_list("page_id", "hour", "clicks", "impressions")
    series = defaultdict(lambda: {m: {} for m in METRICS})
    first = None
    for page_id, hour, clicks, impressions in rows:
        local = hour.astimezone(GSC_TZ)
        slot = (local.date(), local.hour)
        first = min(first or slot[0], slot[0])
        series[page_id]["clicks"][slot] = clicks
        series[page_id]["impressions"][slot] = impressions
    if first is None:
        return {}, []
    days = [first + timedelta(days=i) for i in range((today - first).days + 1)]
    return series, days


def _daily(prop: GscProperty):
    """{scope: ({metric: {day: amount}}, first day of data)} from the finalized daily tables."""
    out = {}
    if prop.earliest_available_date:
        totals = {m: {} for m in METRICS}
        for d, c, i in DailyTotal.objects.filter(property=prop, search_type=SearchType.WEB) \
                .values_list("data_date", "clicks", "impressions"):
            totals["clicks"][d], totals["impressions"][d] = c, i
        out[None] = (totals, prop.earliest_available_date)

    pages = defaultdict(lambda: {m: {} for m in METRICS})
    for page_id, d, c, i in PageTotalRow.objects.filter(page__property=prop, search_type=SearchType.WEB) \
            .values_list("page_id", "data_date", "clicks", "impressions"):
        pages[page_id]["clicks"][d], pages[page_id]["impressions"][d] = c, i
    starts = dict(PageTotalRow.objects.filter(page__property=prop).values("page_id")
                  .annotate(first=Min("data_date")).values_list("page_id", "first"))
    for page_id, series in pages.items():
        out[page_id] = (series, starts[page_id])  # a page's own first day, so its launch isn't a surge
    return out


def detect_property(prop: GscProperty, today: date) -> list[Found]:
    found = []
    series, days = _hourly(prop, today)
    for page_id, by_metric in series.items():
        for metric, values in by_metric.items():
            for s in hour_spikes(values, days, metric) + repeating_hours(values, days, metric):
                found.append((page_id, s))

    last_final = today - timedelta(days=FINAL_LAG_DAYS)
    for page_id, (by_metric, start) in _daily(prop).items():
        for metric, values in by_metric.items():
            for s in daily_surges(values, start, last_final - timedelta(days=DAILY_CHECK_DAYS - 1),
                                  last_final, metric):
                found.append((page_id, s))

    urls = dict(Page.objects.filter(id__in={p for p, _ in found if p}).values_list("id", "url"))
    return [Found(p, urls.get(p), s) for p, s in found]


def save_flags(prop: GscProperty, found: list[Found]) -> list[SurgeFlag]:
    """Upsert by key; a re-detected surge updates its row and keeps its posted state."""
    flags = []
    for f in found:
        s = f.surge
        key, first = f.key, s.first_date
        if s.kind == KIND_REPEAT:
            # The hourly window slides, so a long streak's first visible day moves; continue the
            # flag it overlaps instead of opening (and posting) a second one.
            earlier = SurgeFlag.objects.filter(
                property=prop, page_id=f.page_id, kind=KIND_REPEAT, metric=s.metric,
                first_date__lte=s.last_date, last_date__gte=s.first_date - timedelta(days=1),
            ).order_by("first_date").first()
            if earlier:
                key, first = earlier.key, min(earlier.first_date, s.first_date)
        flag, _ = SurgeFlag.objects.update_or_create(key=key, defaults=dict(
            property=prop, page_id=f.page_id, kind=s.kind, metric=s.metric, first_date=first,
            last_date=s.last_date, hour=s.hour, value=s.value, baseline=s.baseline,
        ))
        flags.append(flag)
    return flags


def format_hour(day: date, hour: int) -> str:
    """A Pacific Time hour shown in REPORT_TIME_ZONE when set."""
    pt = datetime(day.year, day.month, day.day, hour, tzinfo=GSC_TZ)
    if settings.REPORT_TIME_ZONE:
        return f"{pt.astimezone(ZoneInfo(settings.REPORT_TIME_ZONE)):%H:%M} {settings.REPORT_TIME_ZONE}"
    return f"{pt:%H:%M} Pacific time"


def describe(kind: str, metric: str, first: date, last: date, hour: int | None, value: int,
             baseline: float) -> str:
    """One line a person can act on, for the terminal and Telegram."""
    if kind == KIND_HOUR:
        return (f"{value:,} {metric} in the hour from {format_hour(first, hour)} on {first}, "
                f"vs about {baseline:.1f} in a usual hour")
    if kind == KIND_DAY:
        return f"{value:,} {metric} on {first}, vs {baseline:.1f} a day on average in the 28 days before"
    days = (last - first).days + 1
    return (f"most of the day's {metric} arrive around {format_hour(first, hour)}, "
            f"{days} days in a row ({first} to {last}), {value:,} in those hours")


def describe_flag(flag: SurgeFlag) -> str:
    return describe(flag.kind, flag.metric, flag.first_date, flag.last_date, flag.hour, flag.value, flag.baseline)
