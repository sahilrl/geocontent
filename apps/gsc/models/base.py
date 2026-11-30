import hashlib

from django.db import models


def md5(*parts) -> str:
    """Stable hash for long dimension tuples. None and "" hash the same on purpose."""
    return hashlib.md5("\x1f".join("" if p is None else str(p) for p in parts).encode()).hexdigest()


# Shared choices live at module level instead of being borrowed from SearchAnalyticsRow.
class SearchType(models.TextChoices):
    WEB = "web", "Web"
    IMAGE = "image", "Image"
    VIDEO = "video", "Video"
    NEWS = "news", "News"
    GOOGLE_NEWS = "googleNews", "Google News"
    DISCOVER = "discover", "Discover"


class DataState(models.TextChoices):
    FINAL = "final", "Final"
    FRESH = "fresh", "Fresh (unfinalized)"


# ---------------------------------------------------------------------------
# Ingestion (GSC → DB)
# ---------------------------------------------------------------------------


class GscProperty(models.Model):
    """A verified GSC property the service account can read."""

    site_url = models.CharField(max_length=512, unique=True)  # "sc-domain:example.com" or "https://example.com/"
    earliest_available_date = models.DateField(null=True, blank=True)
    is_active = models.BooleanField(default=False)  # inactive until an admin verifies & activates
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "gsc_property"
        verbose_name_plural = "gsc properties"
        ordering = ["site_url"]

    def __str__(self):
        return self.site_url

    @property
    def is_domain(self) -> bool:  # replaces the property_type field
        return self.site_url.startswith("sc-domain:")


class Page(models.Model):
    """One row per URL. Rows point here instead of repeating a 2048-char string millions of times."""

    property = models.ForeignKey(GscProperty, on_delete=models.CASCADE, related_name="pages")
    site = models.ForeignKey(
        "Site", null=True, blank=True, on_delete=models.SET_NULL, related_name="pages",
        help_text="Null = URL seen in GSC but not (yet) mapped to a Hugo site.",
    )
    url = models.TextField()
    url_hash = models.CharField(max_length=32, editable=False)

    # Filled from the Hugo repo (`hugo list all`), not from GSC.
    content_path = models.CharField(
        max_length=512, null=True, blank=True,
        help_text="content/blog/x.md. Null = URL no longer exists in the repo.",
    )
    kind = models.CharField(max_length=16, blank=True)  # page / section / taxonomy / term / home
    published_at = models.DateField(null=True, blank=True)  # front matter `date`; drives the 90-day age rule
    excluded = models.BooleanField(default=False)  # home, about, contact, legal, taxonomies
    locked_until = models.DateField(null=True, blank=True)  # cooldown after a shipped change

    first_seen = models.DateField(auto_now_add=True)

    class Meta:
        db_table = "gsc_page"
        constraints = [
            models.UniqueConstraint(fields=["property", "url_hash"], name="uq_gscpage_url"),
        ]

    def save(self, *args, **kwargs):
        self.url_hash = md5(self.url)
        super().save(*args, **kwargs)

    def __str__(self):
        return self.url


class PageDailyRow(models.Model):
    """page × country × device, NO query dimension.

    Full page totals (no anonymized-query loss) and far fewer rows, so it rarely
    hits the 50k rows/day cap. Every bucket decision reads from this table.
    """

    page = models.ForeignKey(Page, on_delete=models.CASCADE, related_name="daily_rows")
    data_date = models.DateField()
    search_type = models.CharField(max_length=16, choices=SearchType.choices, default=SearchType.WEB)
    country = models.CharField(max_length=3)  # GSC alpha-3, lowercase ("usa"); "zzz" = unknown
    device = models.CharField(max_length=8)  # DESKTOP / MOBILE / TABLET

    clicks = models.IntegerField(default=0)
    impressions = models.IntegerField(default=0)
    position = models.FloatField(default=0.0)  # aggregate as Sum(position*impressions)/Sum(impressions)

    data_state = models.CharField(max_length=5, choices=DataState.choices, default=DataState.FINAL)
    fetched_at = models.DateTimeField()

    class Meta:
        db_table = "gsc_page_daily"
        constraints = [
            models.UniqueConstraint(
                fields=["page", "data_date", "search_type", "country", "device"],
                name="uq_gscpd_upsert",
            ),
        ]


class SearchAnalyticsRow(models.Model):
    """page × query × country. Used only for rewrite briefs and cannibalization, never for totals."""

    page = models.ForeignKey(Page, on_delete=models.CASCADE, related_name="query_rows")
    data_date = models.DateField()
    search_type = models.CharField(max_length=16, choices=SearchType.choices, default=SearchType.WEB)
    query = models.TextField(null=True, blank=True)  # null for discover / googleNews
    country = models.CharField(max_length=3)

    clicks = models.IntegerField(default=0)
    impressions = models.IntegerField(default=0)
    position = models.FloatField(default=0.0)

    data_state = models.CharField(max_length=5, choices=DataState.choices, default=DataState.FINAL)
    dim_hash = models.CharField(max_length=32, help_text="md5(query, country)")
    fetched_at = models.DateTimeField()

    class Meta:
        db_table = "gsc_search_analytics"
        constraints = [
            models.UniqueConstraint(
                fields=["page", "data_date", "search_type", "dim_hash"],
                name="uq_gscsa_upsert",
            ),
        ]


class DailyTotal(models.Model):
    """byProperty daily totals. Sanity check: how much of the property the page table covers."""

    property = models.ForeignKey(GscProperty, on_delete=models.CASCADE, related_name="daily_totals")
    data_date = models.DateField()
    search_type = models.CharField(max_length=16, choices=SearchType.choices, default=SearchType.WEB)
    clicks = models.IntegerField(default=0)
    impressions = models.IntegerField(default=0)
    position = models.FloatField(default=0.0)
    data_state = models.CharField(max_length=5, choices=DataState.choices, default=DataState.FINAL)
    fetched_at = models.DateTimeField()

    class Meta:
        db_table = "gsc_daily_totals"
        constraints = [
            models.UniqueConstraint(fields=["property", "data_date", "search_type"], name="uq_gsct_upsert"),
        ]


class IngestionLog(models.Model):
    """Ledger that makes backfill resumable and syncs idempotent."""

    class Report(models.TextChoices):
        PAGES = "pages", "Page × country × device"
        QUERIES = "queries", "Page × query × country"
        TOTALS = "totals", "Daily totals"

    class Status(models.TextChoices):
        PENDING = "pending", "Pending"
        SUCCESS = "success", "Success"
        ERROR = "error", "Error"

    property = models.ForeignKey(GscProperty, on_delete=models.CASCADE, related_name="ingestion_logs")
    data_date = models.DateField()
    search_type = models.CharField(max_length=16, choices=SearchType.choices, default=SearchType.WEB)
    report = models.CharField(max_length=16, choices=Report.choices)
    data_state = models.CharField(max_length=5, choices=DataState.choices, default=DataState.FINAL)
    row_count = models.IntegerField(default=0)
    hit_row_cap = models.BooleanField(
        default=False, help_text="True if the day returned 50k rows, i.e. the long tail is cut off.",
    )
    status = models.CharField(max_length=8, choices=Status.choices, default=Status.PENDING)
    error_message = models.TextField(null=True, blank=True)
    started_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "gsc_ingestion_log"
        ordering = ["-data_date"]
        constraints = [
            models.UniqueConstraint(
                fields=["property", "data_date", "search_type", "report"], name="uq_gscil_task",
            ),
        ]


class UrlInspection(models.Model):
    """URL Inspection API result. Only fetched for zero-impression pages (2,000 calls/day/property)."""

    page = models.ForeignKey(Page, on_delete=models.CASCADE, related_name="inspections")
    inspected_at = models.DateTimeField()
    verdict = models.CharField(max_length=24)  # PASS / NEUTRAL / FAIL / PARTIAL
    coverage_state = models.CharField(max_length=128, blank=True)  # e.g. "Crawled - currently not indexed"
    indexing_state = models.CharField(max_length=48, blank=True)  # e.g. BLOCKED_BY_META_TAG
    google_canonical = models.TextField(blank=True)
    user_canonical = models.TextField(blank=True)
    last_crawl_time = models.DateTimeField(null=True, blank=True)
    raw = models.JSONField()  # full indexStatusResult, so you never need to re-inspect for a missing field

    class Meta:
        db_table = "gsc_url_inspection"
        get_latest_by = "inspected_at"


# ---------------------------------------------------------------------------
# Geocontent (decisions → git)
# ---------------------------------------------------------------------------


class Site(models.Model):
    """One Hugo repo. A domain property can hold several sites (blog., docs.), hence FK not 1:1."""

    property = models.ForeignKey(GscProperty, on_delete=models.PROTECT, related_name="sites")
    base_url = models.URLField(unique=True)  # https://blog.example.com/
    repo_url = models.CharField(max_length=512)
    base_branch = models.CharField(max_length=64, default="main")
    content_dir = models.CharField(max_length=128, default="content")
    target_countries = models.JSONField(default=list)  # same format as GSC: ["usa", "gbr"]

    # Thresholds from the plan, per site so small sites can use lower numbers.
    min_impressions = models.IntegerField(default=100)
    min_page_age_days = models.IntegerField(default=90)
    cooldown_days = models.IntegerField(default=56)

    class Meta:
        db_table = "geo_site"

    def __str__(self):
        return self.base_url


class Diagnosis(models.Model):
    """What the classifier decided for a page in one run. Written every run, for every page."""

    class Bucket(models.TextChoices):
        NOT_INDEXED = "not_indexed", "Not indexed"
        DEAD = "dead", "Dead page"
        SNIPPET = "snippet", "Snippet (title/description)"
        STRIKING = "striking", "Striking distance (11–30)"
        MISMATCH = "mismatch", "Intent mismatch (>30)"
        CANNIBAL = "cannibal", "Cannibalization"
        HEALTHY = "healthy", "Healthy"
        SKIPPED = "skipped", "Skipped (too new / excluded / locked / too little data)"

    page = models.ForeignKey(Page, on_delete=models.CASCADE, related_name="diagnoses")
    evaluated_at = models.DateTimeField(auto_now_add=True)
    window_start = models.DateField()
    window_end = models.DateField()
    bucket = models.CharField(max_length=16, choices=Bucket.choices)

    # Snapshot of the numbers the decision was based on (target countries only).
    impressions = models.IntegerField()
    clicks = models.IntegerField()
    position = models.FloatField(null=True)
    expected_ctr = models.FloatField(null=True)

    related_page = models.ForeignKey(
        Page, null=True, blank=True, on_delete=models.SET_NULL, related_name="+",
        help_text="Redirect/merge target for dead or cannibalized pages.",
    )
    reason = models.TextField(blank=True)

    class Meta:
        db_table = "geo_diagnosis"
        indexes = [models.Index(fields=["page", "-evaluated_at"], name="ix_geodiag_latest")]


class Change(models.Model):
    """A fix that went to git. Holds the before/after numbers that tell you if it worked."""

    class Status(models.TextChoices):
        PROPOSED = "proposed", "PR open"
        MERGED = "merged", "Merged / live"
        REJECTED = "rejected", "Rejected in review"
        REVERTED = "reverted", "Reverted"

    diagnosis = models.OneToOneField(Diagnosis, on_delete=models.PROTECT, related_name="change")
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.PROPOSED)

    branch = models.CharField(max_length=128)
    commit_sha = models.CharField(max_length=40)
    pr_url = models.URLField(blank=True)

    before = models.JSONField()  # {"title": ..., "description": ..., "body_sha": ...}
    after = models.JSONField()

    merged_at = models.DateTimeField(null=True, blank=True)  # measure from here, not from commit time
    baseline = models.JSONField(null=True, blank=True)  # 28 days before merged_at
    result = models.JSONField(null=True, blank=True)  # 28 days after merged_at (+3 days GSC lag)
    measured_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "geo_change"
