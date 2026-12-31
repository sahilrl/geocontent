"""Hourly rows at local hours (REPORT_TIME_ZONE), for tests of the surge pipeline."""

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from django.conf import settings
from django.utils import timezone

from apps.gsc.models import HourlyRow


def local_tz() -> ZoneInfo:
    return ZoneInfo(settings.REPORT_TIME_ZONE)


def local_today():
    return timezone.now().astimezone(local_tz()).date()


def at(day, hour) -> datetime:
    return datetime(day.year, day.month, day.day, hour, tzinfo=local_tz())


def add_hour(prop, day, hour, clicks=0, impressions=0, page=None) -> HourlyRow:
    return HourlyRow.objects.create(property=prop, page=page, hour=at(day, hour), clicks=clicks,
                                    impressions=impressions, fetched_at=timezone.now())


def add_background(prop, days_ago=range(2, 10), hours=(9, 14, 19), clicks=1, impressions=5, page=None):
    """A quiet, regular site: the same few daytime hours every day (no hour dominates a day)."""
    today = local_today()
    for i in days_ago:
        for h in hours:
            add_hour(prop, today - timedelta(days=i), h, clicks=clicks, impressions=impressions, page=page)
