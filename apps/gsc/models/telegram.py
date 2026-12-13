from django.db import models

from .base import Diagnosis

__all__ = ["TelegramPost"]


class TelegramPost(models.Model):
    """Marks a diagnosis as posted to Telegram, so a problem is posted once instead of every run."""

    diagnosis = models.OneToOneField(Diagnosis, on_delete=models.CASCADE, related_name="telegram_post")
    posted_at = models.DateTimeField()

    class Meta:
        db_table = "geo_telegram_post"

    def __str__(self):
        return f"{self.diagnosis_id} @ {self.posted_at:%Y-%m-%d %H:%M}"
