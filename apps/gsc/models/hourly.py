from django.db import models
from django.db.models import Q

from .base import GscProperty, Page, SearchType

__all__ = ["HourlyFetch", "HourlyRow"]


class HourlyRow(models.Model):
    """One hour of GSC data, for the whole property (page is null) or for one page.

    GSC serves hourly data only for about the last 10 days and keeps revising it (it is never
    "final"), so it's re-fetched every run and kept afterwards as history. Grouped by hour (and
    page) only: adding query or country makes GSC hide most rows on small sites.
    """

    property = models.ForeignKey(GscProperty, on_delete=models.CASCADE, related_name="hourly_rows")
    page = models.ForeignKey(Page, null=True, blank=True, on_delete=models.CASCADE, related_name="hourly_rows")
    hour = models.DateTimeField(help_text="Start of the hour. GSC buckets hours in Pacific Time.")
    search_type = models.CharField(max_length=16, choices=SearchType.choices, default=SearchType.WEB)

    clicks = models.IntegerField(default=0)
    impressions = models.IntegerField(default=0)
    position = models.FloatField(default=0.0)
    fetched_at = models.DateTimeField()

    class Meta:
        db_table = "gsc_hourly"
        constraints = [
            # Two constraints because NULL pages never collide in a plain unique constraint.
            models.UniqueConstraint(fields=["property", "hour", "search_type"],
                                    condition=Q(page__isnull=True), name="uq_gsch_property_hour"),
            models.UniqueConstraint(fields=["page", "hour", "search_type"],
                                    condition=Q(page__isnull=False), name="uq_gsch_page_hour"),
        ]
        indexes = [models.Index(fields=["property", "hour"], name="ix_gsch_property_hour")]


class HourlyFetch(models.Model):
    """The latest hourly fetch per property: where GSC's still-incomplete hours begin.

    GSC's hourly_all data includes hours it is still collecting. Those rows are stored (the next
    fetch replaces them), but the surge rules must only judge hours before `first_incomplete_hour`.
    """

    property = models.OneToOneField(GscProperty, on_delete=models.CASCADE, related_name="hourly_fetch")
    first_incomplete_hour = models.DateTimeField(
        null=True, blank=True,
        help_text="GSC's metadata.firstIncompleteHour: this hour and later ones are still partial.",
    )
    fetched_at = models.DateTimeField()

    class Meta:
        db_table = "gsc_hourly_fetch"

    def __str__(self):
        return f"{self.property} · incomplete from {self.first_incomplete_hour}"
