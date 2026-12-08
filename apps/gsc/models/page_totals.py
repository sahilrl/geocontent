from django.db import models

from .base import DataState, Page, SearchType

__all__ = ["PAGE_TOTALS_REPORT", "PageTotalRow"]

# IngestionLog.report value for this table. Kept here because base.py's Report choices are frozen;
# the column is a plain CharField, so the value needs no migration.
PAGE_TOTALS_REPORT = "page_totals"


class PageTotalRow(models.Model):
    """page × day with no other dimension: the complete numbers for each page.

    GSC hides rare page × country (× device) combinations for privacy. On small sites that hides
    most pages and clicks, so PageDailyRow can't be the source of page totals there. Grouped by
    page alone, GSC returns every page. PageDailyRow stays for country-targeted sites.
    """

    page = models.ForeignKey(Page, on_delete=models.CASCADE, related_name="total_rows")
    data_date = models.DateField()
    search_type = models.CharField(max_length=16, choices=SearchType.choices, default=SearchType.WEB)

    clicks = models.IntegerField(default=0)
    impressions = models.IntegerField(default=0)
    position = models.FloatField(default=0.0)  # aggregate as Sum(position*impressions)/Sum(impressions)

    data_state = models.CharField(max_length=5, choices=DataState.choices, default=DataState.FINAL)
    fetched_at = models.DateTimeField()

    class Meta:
        db_table = "gsc_page_total"
        constraints = [
            models.UniqueConstraint(fields=["page", "data_date", "search_type"], name="uq_gscpt_upsert"),
        ]
