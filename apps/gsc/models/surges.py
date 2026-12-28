from django.db import models

from .base import GscProperty, Page

__all__ = ["SurgeFlag"]


class SurgeFlag(models.Model):
    """A suspicious surge in clicks or impressions (likely bots). Flag only: changes nothing else.

    `key` identifies the surge across runs (see analysis.surges.Surge.key), so re-detecting it
    updates this row instead of adding another, and it's posted to Telegram once.
    """

    class Kind(models.TextChoices):
        HOUR = "hour", "Surge in one hour"
        REPEAT = "repeat", "Same hour on consecutive days"
        DAY = "day", "Surge over a whole day"

    property = models.ForeignKey(GscProperty, on_delete=models.CASCADE, related_name="surge_flags")
    page = models.ForeignKey(Page, null=True, blank=True, on_delete=models.CASCADE, related_name="surge_flags",
                             help_text="Null = the whole property.")
    key = models.CharField(max_length=200, unique=True)
    kind = models.CharField(max_length=8, choices=Kind.choices)
    metric = models.CharField(max_length=12)  # clicks / impressions
    first_date = models.DateField()
    last_date = models.DateField()
    hour = models.PositiveSmallIntegerField(null=True, blank=True, help_text="Hour of day in REPORT_TIME_ZONE.")
    value = models.IntegerField()
    baseline = models.FloatField()
    detected_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    notified_at = models.DateTimeField(null=True, blank=True, help_text="When posted to Telegram.")

    class Meta:
        db_table = "geo_surge_flag"
        ordering = ["-first_date"]

    def __str__(self):
        return self.key
