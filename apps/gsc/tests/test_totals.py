from datetime import date, timedelta
from unittest import mock

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase
from googleapiclient.errors import HttpError

from apps.gsc.ingest.base import FINAL_LAG_DAYS as FINAL_LAG, gsc_today
from apps.gsc.models import DailyTotal, GscProperty, IngestionLog


class _FakeResp:
    def __init__(self, status):
        self.status = status
        self.reason = "Error"


def date_row(day: date):
    return {"keys": [day.isoformat()], "clicks": 1, "impressions": 1, "position": 1.0}


def total_row(clicks=120, impressions=3000, position=8.4):
    # byProperty totals carry no row dimensions; ctr == clicks/impressions (0.04 here).
    return {"keys": [], "clicks": clicks, "impressions": impressions,
            "ctr": clicks / impressions if impressions else 0.0, "position": position}


class FakeGSC:
    """Fake Search Console client. Routes the earliest-date probe (dimensions ["date"]) from
    the byProperty totals fetch (no dimensions, aggregationType "byProperty")."""

    def __init__(self, date_rows=None, total_rows=None, fail=False, http_status=None):
        self.date_rows = date_rows or []
        self.total_rows = total_rows or []
        self.fail = fail
        self.http_status = http_status
        self.total_fetches = 0

    def searchanalytics(self):
        return self

    def query(self, siteUrl, body):
        self._body = body
        return self

    def execute(self, num_retries=0):
        body = self._body
        if body.get("startRow", 0) > 0:
            return {"rows": []}
        if body.get("dimensions", []) == ["date"]:
            return {"rows": self.date_rows}
        if body.get("aggregationType") == "byProperty":
            self.total_fetches += 1
            if self.http_status:
                raise HttpError(_FakeResp(self.http_status), b"{}")
            if self.fail:
                raise RuntimeError("boom")
            return {"rows": self.total_rows}
        return {"rows": []}


def run_ingest(fake, **opts):
    opts.setdefault("report", ["totals"])
    with mock.patch("apps.gsc.management.commands.gsc_ingest.get_service", return_value=fake):
        call_command("gsc_ingest", **opts)


class IngestTotalsTests(TestCase):
    def setUp(self):
        self.day = gsc_today() - timedelta(days=FINAL_LAG)
        self.prop = GscProperty.objects.create(site_url="sc-domain:x.com", is_active=True)

    def test_ingests_daily_total(self):
        fake = FakeGSC(date_rows=[date_row(self.day)],
                       total_rows=[total_row(clicks=120, impressions=3000, position=8.4)])
        run_ingest(fake, since=self.day, until=self.day)

        row = DailyTotal.objects.get()
        self.assertEqual((row.clicks, row.impressions), (120, 3000))
        self.assertEqual(row.position, 8.4)
        self.assertEqual(row.property_id, self.prop.id)
        self.assertEqual(row.data_date, self.day)
        self.assertEqual(row.clicks / row.impressions, 0.04)  # CTR derived, agrees with GSC

        ilog = IngestionLog.objects.get()
        self.assertEqual(ilog.report, IngestionLog.Report.TOTALS)
        self.assertEqual(ilog.status, IngestionLog.Status.SUCCESS)
        self.assertEqual(ilog.row_count, 1)
        self.assertFalse(ilog.hit_row_cap)

    def test_rerun_replaces_row(self):
        fake = FakeGSC(date_rows=[date_row(self.day)], total_rows=[total_row(clicks=120)])
        run_ingest(fake, since=self.day, until=self.day)

        fake.total_rows = [total_row(clicks=500)]
        run_ingest(fake, since=self.day, until=self.day, force=True)

        self.assertEqual(DailyTotal.objects.count(), 1)  # replaced, not duplicated
        self.assertEqual(DailyTotal.objects.get().clicks, 500)

    def test_success_day_skipped_without_force(self):
        fake = FakeGSC(date_rows=[date_row(self.day)], total_rows=[total_row()])
        run_ingest(fake, since=self.day, until=self.day)
        self.assertEqual(fake.total_fetches, 1)

        run_ingest(fake, since=self.day, until=self.day)
        self.assertEqual(fake.total_fetches, 1)  # skipped

        run_ingest(fake, since=self.day, until=self.day, force=True)
        self.assertEqual(fake.total_fetches, 2)  # refetched

    def test_empty_day_logs_success_without_row(self):
        fake = FakeGSC(date_rows=[date_row(self.day)], total_rows=[])  # finalized day, real zero
        run_ingest(fake, since=self.day, until=self.day)

        self.assertEqual(DailyTotal.objects.count(), 0)  # no row stored for a zero day

        ilog = IngestionLog.objects.get()
        self.assertEqual(ilog.status, IngestionLog.Status.SUCCESS)
        self.assertEqual(ilog.row_count, 0)

    def test_access_error_stops_property(self):
        today = gsc_today()
        earliest = today - timedelta(days=5)  # several days are in range
        fake = FakeGSC(date_rows=[date_row(earliest)], total_rows=[total_row()], http_status=403)
        with self.assertRaises(CommandError):
            run_ingest(fake)

        self.assertEqual(fake.total_fetches, 1)  # stopped after the first denied day
        self.assertEqual(IngestionLog.objects.count(), 1)
        self.assertEqual(IngestionLog.objects.get().status, IngestionLog.Status.ERROR)

    def test_failure_recorded_retried_and_nonzero_exit(self):
        fake = FakeGSC(date_rows=[date_row(self.day)], total_rows=[total_row()], fail=True)
        with self.assertRaises(CommandError):
            run_ingest(fake, since=self.day, until=self.day)

        ilog = IngestionLog.objects.get()
        self.assertEqual(ilog.status, IngestionLog.Status.ERROR)
        self.assertEqual(ilog.error_message, "boom")
        self.assertEqual(DailyTotal.objects.count(), 0)

        fake.fail = False  # error day is retried on the next run (not skipped)
        run_ingest(fake, since=self.day, until=self.day)
        ilog.refresh_from_db()
        self.assertEqual(ilog.status, IngestionLog.Status.SUCCESS)
        self.assertEqual(DailyTotal.objects.count(), 1)

    def test_days_inside_finalization_lag_not_fetched(self):
        today = gsc_today()
        earliest = today - timedelta(days=5)
        fake = FakeGSC(date_rows=[date_row(earliest)], total_rows=[total_row()])
        run_ingest(fake, until=today)  # upper bound still clamped to today - FINAL_LAG

        dates = set(IngestionLog.objects.values_list("data_date", flat=True))
        self.assertEqual(max(dates), today - timedelta(days=FINAL_LAG))
        self.assertNotIn(today - timedelta(days=FINAL_LAG - 1), dates)
        self.assertEqual(len(dates), 3)  # today-5, today-4, today-3
