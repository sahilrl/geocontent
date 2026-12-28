"""
Run the surge rules for one property: gather hourly and daily numbers per scope (the whole
property and each page), detect, describe, and save as SurgeFlag rows.

Time zones: the hourly rules work in local hours of settings.REPORT_TIME_ZONE. Stored hours are
absolute timestamps; they, and GSC's first incomplete hour, are converted here, so the rules
never see Pacific Time. The daily rule keeps GSC's Pacific days (the finalized daily data).
"""

from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from django.conf import settings
from django.db.models import Min
from django.utils import timezone

from apps.gsc.analysis.surges import (
    HISTORY_DAYS, HOUR_TOLERANCE, KIND_DAY, KIND_HOUR, KIND_REPEAT, METRICS, TEST_DAYS, Exclusions,
    Surge, _hour_distance, daily_surges, detect_hourly,
)
from apps.gsc.ingest.base import FINAL_LAG_DAYS
from apps.gsc.models import (
    DailyTotal, GscProperty, HourlyFetch, HourlyRow, Page, PageTotalRow, SearchType, SurgeFlag,
)

DAILY_CHECK_DAYS = 14    # most recent finalized days checked by the daily rule


@dataclass(frozen=True)
class Found:
    page_id: int | None  # None = whole property
    url: str | None
    surge: Surge

    @property
    def key(self) -> str:
        return self.surge.key(str(self.page_id) if self.page_id else "all")


def report_tz() -> ZoneInfo:
    return ZoneInfo(settings.REPORT_TIME_ZONE)


def _slot(at: datetime, tz: ZoneInfo) -> tuple[date, int]:
    local = at.astimezone(tz)
    return local.date(), local.hour


def _hourly(prop: GscProperty, now: datetime):
    """Everything detect_hourly needs, in local hours; None when nothing is stored.

    Loads TEST_DAYS + HISTORY_DAYS local days up to the first incomplete hour (GSC's, or the
    current hour when GSC sent none). In a zone with daylight saving the doubled fall-back hour
    sums into one slot and the skipped spring-forward hour stays 0.
    """
    tz = report_tz()
    fetch = HourlyFetch.objects.filter(property=prop).first()
    cutoff_at = (fetch.first_incomplete_hour if fetch and fetch.first_incomplete_hour
                 else now.replace(minute=0, second=0, microsecond=0))
    cutoff = _slot(cutoff_at, tz)
    start_day = cutoff[0] - timedelta(days=TEST_DAYS + HISTORY_DAYS)
    start = datetime(start_day.year, start_day.month, start_day.day, tzinfo=tz)

    stored = HourlyRow.objects.filter(property=prop, search_type=SearchType.WEB)
    earliest = stored.aggregate(first=Min("hour"))["first"]
    if earliest is None:
        return None
    first_day = max(start_day, _slot(earliest, tz)[0])

    site = {m: {} for m in METRICS}
    pages = defaultdict(lambda: {m: {} for m in METRICS})
    for page_id, hour, clicks, impressions in stored.filter(hour__gte=start, hour__lt=cutoff_at) \
            .values_list("page_id", "hour", "clicks", "impressions"):
        series = site if page_id is None else pages[page_id]
        key = _slot(hour, tz)
        series["clicks"][key] = series["clicks"].get(key, 0) + clicks
        series["impressions"][key] = series["impressions"].get(key, 0) + impressions

    page_first_day = {pid: _slot(first, tz)[0] for pid, first in
                      stored.filter(page__isnull=False).values("page_id").annotate(first=Min("hour"))
                      .values_list("page_id", "first")}

    excl = Exclusions()
    for page_id, kind, metric, first, last, hour in SurgeFlag.objects.filter(
            property=prop, kind__in=[KIND_HOUR, KIND_REPEAT], last_date__gte=start_day,
    ).values_list("page_id", "kind", "metric", "first_date", "last_date", "hour"):
        if kind == KIND_REPEAT:
            excl.day_set(page_id, metric).update(first + timedelta(days=i) for i in range((last - first).days + 1))
        else:
            excl.cell_set(page_id, metric).add((first, hour))
    return site, dict(pages), first_day, cutoff, page_first_day, excl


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


def detect_property(prop: GscProperty, today: date, now: datetime | None = None) -> list[Found]:
    """`today`: GSC's (Pacific) date, for the daily rule. `now`: for the hourly cutoff fallback."""
    found = []
    hourly = _hourly(prop, now or timezone.now())
    if hourly:
        site, pages, first_day, cutoff, page_first_day, excl = hourly
        found += detect_hourly(site, pages, first_day, cutoff, page_first_day=page_first_day, excluded=excl)

    last_final = today - timedelta(days=FINAL_LAG_DAYS)
    for page_id, (by_metric, start) in _daily(prop).items():
        for metric, values in by_metric.items():
            for s in daily_surges(values, start, last_final - timedelta(days=DAILY_CHECK_DAYS - 1),
                                  last_final, metric):
                found.append((page_id, s))

    urls = dict(Page.objects.filter(id__in={p for p, _ in found if p}).values_list("id", "url"))
    return [Found(p, urls.get(p), s) for p, s in found]


def save_flags(prop: GscProperty, found: list[Found]) -> list[SurgeFlag]:
    """Upsert by key; a re-detected surge updates its row and keeps its posted state.

    Flags are never deleted (one a later run doesn't find again keeps its row and posted state).
    A new flag for the same event moved between the site and one page takes the posted state of
    the flag it replaces, so a slightly different later result isn't posted twice.
    """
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
        flag, created = SurgeFlag.objects.update_or_create(key=key, defaults=dict(
            property=prop, page_id=f.page_id, kind=s.kind, metric=s.metric, first_date=first,
            last_date=s.last_date, hour=s.hour, value=s.value, baseline=s.baseline,
        ))
        if created and flag.notified_at is None and s.kind in (KIND_HOUR, KIND_REPEAT):
            posted = _posted_counterpart(prop, flag)
            if posted:
                flag.notified_at = posted.notified_at
                flag.save(update_fields=["notified_at", "updated_at"])
        flags.append(flag)
    return flags


def _posted_counterpart(prop: GscProperty, flag: SurgeFlag) -> SurgeFlag | None:
    """An already-posted flag for the same event at the other level (site vs a page).

    Spikes: same kind, metric, day and hour. Streaks: overlapping days, top hour within ±1. Two
    different pages never match: those are separate events.
    """
    other = SurgeFlag.objects.filter(property=prop, kind=flag.kind, metric=flag.metric,
                                     notified_at__isnull=False).exclude(pk=flag.pk)
    other = other.exclude(page__isnull=True) if flag.page_id is None else other.filter(page__isnull=True)
    if flag.kind == KIND_HOUR:
        return other.filter(first_date=flag.first_date, hour=flag.hour).first()
    for cand in other.filter(first_date__lte=flag.last_date, last_date__gte=flag.first_date):
        if _hour_distance(cand.hour, flag.hour) <= HOUR_TOLERANCE:
            return cand
    return None


def format_hour(day: date, hour: int) -> str:
    """A local hour of day (REPORT_TIME_ZONE), already in that zone: shown with the zone's name."""
    return f"{hour:02d}:00 {settings.REPORT_TIME_ZONE}"


def describe(kind: str, metric: str, first: date, last: date, hour: int | None, value: int,
             baseline: float) -> str:
    """One line a person can act on, for the terminal and Telegram."""
    if kind == KIND_HOUR:
        return (f"{value:,} {metric} in the hour from {format_hour(first, hour)} on {first}, "
                f"expected about {baseline:.1f} at that hour")
    if kind == KIND_DAY:
        return f"{value:,} {metric} on {first}, vs about {baseline:.1f} on a normal day before it"
    days = (last - first).days + 1
    return (f"most of the day's {metric} arrive around {format_hour(first, hour)}, "
            f"{days} days in a row ({first} to {last}), {value:,} in those hours")


def describe_flag(flag: SurgeFlag) -> str:
    return describe(flag.kind, flag.metric, flag.first_date, flag.last_date, flag.hour, flag.value, flag.baseline)
