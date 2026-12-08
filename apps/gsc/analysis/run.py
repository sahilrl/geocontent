"""
Classify one property: read the window's numbers from the DB, apply the rules, save Diagnosis rows.

The pure logic lives in curve.py, rules.py and cannibal.py; this module only gathers their inputs
and writes their outputs.
"""

from dataclasses import dataclass, field
from datetime import date, timedelta

from django.db import transaction
from django.db.models import F, FloatField, Min, Sum
from django.db.models.functions import Round

from apps.gsc.analysis.cannibal import QueryPageRow, find_cannibals
from apps.gsc.analysis.curve import TOP_POSITION, BucketTotals, position_bucket, site_curve
from apps.gsc.analysis.rules import PageStats, Thresholds, Verdict, classify, is_excluded_url
from apps.gsc.models import (
    PAGE_TOTALS_REPORT, Diagnosis, GscProperty, IngestionLog, Page, PageDailyRow, PageTotalRow,
    SearchAnalyticsRow, SearchType,
)

STRIKING_TARGET_POSITION = 5  # "if this page reached mid page 1" for the striking click estimate
NO_DATA_REASON = "no impressions in window; dead-page check needs Hugo mapping"


class CoverageError(Exception):
    """The window has days that weren't ingested, so the numbers would be too low."""


@dataclass(frozen=True)
class Settings:
    thresholds: Thresholds
    countries: tuple[str, ...]  # empty = all countries


@dataclass
class PageResult:
    stats: PageStats
    verdict: Verdict
    gain: float | None = None  # estimated extra clicks in the window if fixed
    diagnosis_id: int | None = None  # set once saved

    @property
    def url(self) -> str:
        return self.stats.url

    @property
    def gain_text(self) -> str | None:
        """"~26 clicks" / "~1 click", or None when the estimate rounds below one click."""
        n = round(self.gain or 0)
        return f"~{n:,} click{'s' if n != 1 else ''}" if n >= 1 else None


@dataclass
class PropertyResult:
    prop: GscProperty
    window_start: date
    window_end: date
    settings: Settings
    results: list[PageResult] = field(default_factory=list)
    capped_days: int = 0  # days where GSC's 50k row cap cut off the long tail

    def by_bucket(self, bucket: str) -> list[PageResult]:
        rows = [r for r in self.results if r.verdict.bucket == bucket]
        return sorted(rows, key=lambda r: (-(r.gain or 0), -r.stats.impressions))


def resolve_settings(prop: GscProperty) -> Settings:
    """Thresholds and target countries from the property's Site if it has exactly one, else defaults."""
    sites = list(prop.sites.all()[:2])
    if len(sites) == 1:
        s = sites[0]
        return Settings(Thresholds(s.min_impressions, s.min_page_age_days),
                        tuple(c.lower() for c in s.target_countries))
    return Settings(Thresholds(), ())


def page_source(countries) -> tuple[type, str]:
    """(model, ingestion report) holding the page numbers to classify on.

    PageTotalRow is complete but has no country. GSC hides rare page × country rows, so the
    country table is used only when the site targets specific countries, and is incomplete there.
    """
    if countries:
        return PageDailyRow, IngestionLog.Report.PAGES
    return PageTotalRow, PAGE_TOTALS_REPORT


def check_coverage(prop: GscProperty, start: date, end: date, page_report: str) -> int:
    """Raise CoverageError if any page or queries day in the window wasn't ingested.

    Returns the number of page days that hit the row cap. Days before the property's first data
    were never ingested on purpose, so they don't count as missing.
    """
    first = max(start, prop.earliest_available_date or start)
    days = (end - first).days + 1
    if days <= 0:
        return 0
    logs = IngestionLog.objects.filter(
        property=prop, search_type=SearchType.WEB, status=IngestionLog.Status.SUCCESS,
        data_date__gte=first, data_date__lte=end,
    )
    for report in (page_report, IngestionLog.Report.QUERIES):
        done = logs.filter(report=report).count()
        if done < days:
            raise CoverageError(f"{days - done} of {days} days missing for the {report} report")
    return logs.filter(report=page_report, hit_row_cap=True).count()


def _country_filter(qs, countries):
    return qs.filter(country__in=countries) if countries else qs


def gather_page_stats(prop: GscProperty, start: date, end: date, countries) -> tuple[dict, dict]:
    """One grouped query on the page numbers → (stats by page id, expected CTR curve)."""
    model, _ = page_source(countries)
    rows = list(
        _country_filter(model.objects.filter(
            page__property=prop, search_type=SearchType.WEB, data_date__gte=start, data_date__lte=end,
        ), countries)
        .annotate(bucket=Round("position"))
        .values("page_id", "bucket")
        .annotate(n_clicks=Sum("clicks"), n_impr=Sum("impressions"),
                  pos_x_impr=Sum(F("position") * F("impressions"), output_field=FloatField()))
    )

    totals: dict[int, BucketTotals] = {}
    for r in rows:
        if r["bucket"] <= TOP_POSITION:
            t = totals.setdefault(position_bucket(r["bucket"]), BucketTotals())
            t.clicks += r["n_clicks"]
            t.impressions += r["n_impr"]
    curve = site_curve(totals)

    agg: dict[int, dict] = {}
    for r in rows:
        a = agg.setdefault(r["page_id"], dict(clicks=0, impressions=0, pos_x_impr=0.0, exp=0.0, var=0.0))
        a["clicks"] += r["n_clicks"]
        a["impressions"] += r["n_impr"]
        a["pos_x_impr"] += r["pos_x_impr"] or 0.0
        if r["bucket"] <= TOP_POSITION:
            exp = curve[position_bucket(r["bucket"])]
            a["exp"] += r["n_impr"] * exp
            a["var"] += r["n_impr"] * exp * (1 - exp)
        else:
            # Impressions off page 1 count as neutral (expected = actual), so the snippet test
            # judges a page only on how it does when it's actually on page 1.
            a["exp"] += r["n_clicks"]
    return agg, curve


def gather_query_rows(prop: GscProperty, start: date, end: date, countries) -> list[QueryPageRow]:
    rows = (
        _country_filter(SearchAnalyticsRow.objects.filter(
            page__property=prop, search_type=SearchType.WEB, data_date__gte=start,
            data_date__lte=end, query__isnull=False,
        ), countries)
        .values("query", "page_id")
        .annotate(n_clicks=Sum("clicks"), n_impr=Sum("impressions"),
                  pos_x_impr=Sum(F("position") * F("impressions"), output_field=FloatField()))
    )
    return [
        QueryPageRow(r["query"], r["page_id"], r["n_clicks"], r["n_impr"],
                     (r["pos_x_impr"] or 0.0) / r["n_impr"] if r["n_impr"] else 0.0)
        for r in rows
    ]


def estimated_gain(s: PageStats, v: Verdict, curve: dict[int, float]) -> float | None:
    """Extra clicks in the window if the fix works; used to rank pages, not as a promise."""
    if v.bucket == Diagnosis.Bucket.SNIPPET:
        return max(s.expected_clicks - s.clicks, 0.0)
    if v.bucket == Diagnosis.Bucket.STRIKING:
        return max(s.impressions * (curve[STRIKING_TARGET_POSITION] - s.ctr), 0.0)
    return None


def classify_property(prop: GscProperty, start: date, end: date, today: date,
                      allow_gaps: bool = False) -> PropertyResult:
    settings = resolve_settings(prop)
    model, page_report = page_source(settings.countries)
    try:
        capped = check_coverage(prop, start, end, page_report)
    except CoverageError:
        if not allow_gaps:
            raise
        capped = 0
    result = PropertyResult(prop, start, end, settings, capped_days=capped)

    agg, curve = gather_page_stats(prop, start, end, settings.countries)
    first_seen = dict(
        model.objects.filter(page__property=prop, search_type=SearchType.WEB)
        .values("page_id").annotate(first=Min("data_date")).values_list("page_id", "first")
    )
    pages = list(Page.objects.filter(property=prop))
    excluded_ids = frozenset(p.id for p in pages if p.excluded or is_excluded_url(p.url))
    cannibals = find_cannibals(gather_query_rows(prop, start, end, settings.countries), excluded_ids)

    for page in pages:
        a = agg.get(page.id)
        if not a or not a["impressions"]:
            stats = PageStats(page.id, page.url)
            verdict = Verdict(Diagnosis.Bucket.SKIPPED, NO_DATA_REASON)
        else:
            stats = PageStats(
                page_id=page.id, url=page.url,
                impressions=a["impressions"], clicks=a["clicks"],
                position=a["pos_x_impr"] / a["impressions"],
                expected_clicks=a["exp"], expected_var=a["var"],
                excluded=page.excluded, locked_until=page.locked_until,
                published_at=page.published_at, first_seen=first_seen.get(page.id),
                data_start=prop.earliest_available_date,
            )
            verdict = classify(stats, settings.thresholds, today, cannibals.get(page.id))
        result.results.append(PageResult(stats, verdict, estimated_gain(stats, verdict, curve)))
    return result


def save_diagnoses(result: PropertyResult) -> int:
    with transaction.atomic():
        saved = Diagnosis.objects.bulk_create([
            Diagnosis(
                page_id=r.stats.page_id, window_start=result.window_start, window_end=result.window_end,
                bucket=r.verdict.bucket, impressions=r.stats.impressions, clicks=r.stats.clicks,
                position=r.stats.position, expected_ctr=r.verdict.expected_ctr,
                related_page_id=r.verdict.related_page_id, reason=r.verdict.reason,
            )
            for r in result.results
        ])
    for r, d in zip(result.results, saved):
        r.diagnosis_id = d.id  # Postgres and SQLite both return ids from bulk_create
    return len(saved)


def default_window(days: int, today: date, lag_days: int) -> tuple[date, date]:
    end = today - timedelta(days=lag_days)
    return end - timedelta(days=days - 1), end
