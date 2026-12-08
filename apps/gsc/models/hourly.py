from django.db import models
from django.db.models import Q

from .base import GscProperty, Page, SearchType

__all__ = ["HourlyRow"]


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
