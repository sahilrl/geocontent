import io
from datetime import date, timedelta
from unittest import mock

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase
from django.utils import timezone
from googleapiclient.errors import HttpError

from apps.gsc.ingest.base import (
    FINAL_LAG_DAYS as FINAL_LAG, INGEST_WINDOW_DAYS, ensure_earliest_date, gsc_today,
)
from apps.gsc.models import GscProperty, IngestionLog, Page, PageDailyRow
from apps.gsc.models.base import md5


class _FakeResp:
    def __init__(self, status):
        self.status = status
        self.reason = "Error"


def date_row(day: date):
    return {"keys": [day.isoformat()], "clicks": 1, "impressions": 1, "position": 1.0}


def page_row(url, country="usa", device="DESKTOP", clicks=5, impressions=100, position=3.2):
    return {"keys": [url, country, device], "clicks": clicks,
            "impressions": impressions, "ctr": 0.05, "position": position}


class FakeGSC:
    """Fake Search Console client. Routes queries by `dimensions`; a second page (startRow>0) is empty."""

    def __init__(self, date_rows=None, page_rows=None, fail=False, http_status=None,
                 probe_status=None, status_by_day=None):
        self.date_rows = date_rows or []
        self.page_rows = page_rows or []
        self.fail = fail
        self.http_status = http_status
        self.probe_status = probe_status        # HttpError status raised by the earliest-date probe
        self.status_by_day = status_by_day or {}  # {iso day: HttpError status} for page fetches
        self.page_fetches = 0

    def searchanalytics(self):
        return self

    def query(self, siteUrl, body):
        self._body = body
        return self

    def execute(self, num_retries=0):
        body = self._body
        if body.get("startRow", 0) > 0:
            return {"rows": []}
        dims = body.get("dimensions", [])
        if dims == ["date"]:
            if self.probe_status:
                raise HttpError(_FakeResp(self.probe_status), b"{}")
            return {"rows": self.date_rows}
        if dims == ["page", "country", "device"]:
            self.page_fetches += 1
            day_status = self.status_by_day.get(body.get("startDate"))
            if day_status:
                raise HttpError(_FakeResp(day_status), b"{}")
            if self.http_status:
                raise HttpError(_FakeResp(self.http_status), b"{}")
            if self.fail:
                raise RuntimeError("boom")
            return {"rows": self.page_rows}
        return {"rows": []}


def run_ingest(fake, **opts):
    opts.setdefault("report", ["pages"])
    with mock.patch("apps.gsc.management.commands.gsc_ingest.get_service", return_value=fake):
        call_command("gsc_ingest", **opts)


class IngestPagesTests(TestCase):
    def setUp(self):
        self.day = gsc_today() - timedelta(days=FINAL_LAG)
        self.prop = GscProperty.objects.create(site_url="sc-domain:x.com", is_active=True)

    def test_ingests_pages_and_fills_earliest_date(self):
        fake = FakeGSC(date_rows=[date_row(self.day)], page_rows=[page_row("https://x.com/a")])
        run_ingest(fake, since=self.day, until=self.day)

        page = Page.objects.get(url="https://x.com/a")
        self.assertEqual(page.url_hash, md5("https://x.com/a"))  # bulk_create set it by hand
        self.assertEqual(page.property_id, self.prop.id)

        row = PageDailyRow.objects.get()
        self.assertEqual((row.country, row.device, row.clicks, row.impressions), ("usa", "DESKTOP", 5, 100))
        self.assertEqual(row.data_date, self.day)

        ilog = IngestionLog.objects.get()
        self.assertEqual(ilog.status, IngestionLog.Status.SUCCESS)
        self.assertEqual(ilog.row_count, 1)
        self.assertFalse(ilog.hit_row_cap)

        self.prop.refresh_from_db()
        self.assertEqual(self.prop.earliest_available_date, self.day)

    def test_rerun_replaces_rows(self):
        fake = FakeGSC(date_rows=[date_row(self.day)], page_rows=[page_row("https://x.com/a", clicks=5)])
        run_ingest(fake, since=self.day, until=self.day)

        fake.page_rows = [page_row("https://x.com/a", clicks=9)]
        run_ingest(fake, since=self.day, until=self.day, force=True)

        self.assertEqual(PageDailyRow.objects.count(), 1)  # replaced, not duplicated
        self.assertEqual(PageDailyRow.objects.get().clicks, 9)

    def test_success_day_skipped_without_force(self):
        fake = FakeGSC(date_rows=[date_row(self.day)], page_rows=[page_row("https://x.com/a")])
        run_ingest(fake, since=self.day, until=self.day)
        self.assertEqual(fake.page_fetches, 1)

        run_ingest(fake, since=self.day, until=self.day)
        self.assertEqual(fake.page_fetches, 1)  # skipped

        run_ingest(fake, since=self.day, until=self.day, force=True)
        self.assertEqual(fake.page_fetches, 2)  # refetched

    def test_failure_recorded_retried_and_nonzero_exit(self):
        fake = FakeGSC(date_rows=[date_row(self.day)], page_rows=[page_row("https://x.com/a")], fail=True)
        with self.assertRaises(CommandError):
            run_ingest(fake, since=self.day, until=self.day)

        ilog = IngestionLog.objects.get()
        self.assertEqual(ilog.status, IngestionLog.Status.ERROR)
        self.assertEqual(ilog.error_message, "boom")

        fake.fail = False  # error day is retried on the next run (not skipped)
        run_ingest(fake, since=self.day, until=self.day)
        ilog.refresh_from_db()
        self.assertEqual(ilog.status, IngestionLog.Status.SUCCESS)

    def test_hit_row_cap_flagged(self):
        fake = FakeGSC(
            date_rows=[date_row(self.day)],
            page_rows=[page_row("https://x.com/a"), page_row("https://x.com/b")],
        )
        with mock.patch("apps.gsc.management.commands.gsc_ingest.ROW_CAP", 2):
            run_ingest(fake, since=self.day, until=self.day)
        self.assertTrue(IngestionLog.objects.get().hit_row_cap)

    def test_inactive_property_skipped(self):
        self.prop.is_active = False
        self.prop.save()
        fake = FakeGSC(date_rows=[date_row(self.day)], page_rows=[page_row("https://x.com/a")])
        run_ingest(fake)

        self.assertEqual(fake.page_fetches, 0)
        self.assertEqual(IngestionLog.objects.count(), 0)

    def test_access_error_stops_property(self):
        today = gsc_today()
        earliest = today - timedelta(days=5)  # several days are in range
        fake = FakeGSC(date_rows=[date_row(earliest)], page_rows=[page_row("https://x.com/a")],
                       http_status=403)
        with self.assertRaises(CommandError):
            run_ingest(fake)

        self.assertEqual(fake.page_fetches, 1)  # stopped after the first denied day
        self.assertEqual(IngestionLog.objects.count(), 1)
        self.assertEqual(IngestionLog.objects.get().status, IngestionLog.Status.ERROR)

    def test_days_inside_finalization_lag_not_fetched(self):
        today = gsc_today()
        earliest = today - timedelta(days=5)
        fake = FakeGSC(date_rows=[date_row(earliest)], page_rows=[page_row("https://x.com/a")])
        run_ingest(fake, until=today)  # upper bound still clamped to today - FINAL_LAG

        dates = set(IngestionLog.objects.values_list("data_date", flat=True))
        self.assertEqual(max(dates), today - timedelta(days=FINAL_LAG))
        self.assertNotIn(today - timedelta(days=FINAL_LAG - 1), dates)
        self.assertEqual(len(dates), 3)  # today-5, today-4, today-3

    def test_walk_clamped_to_ingest_window(self):
        today = gsc_today()
        window_start = today - timedelta(days=INGEST_WINDOW_DAYS)
        # earliest_available_date discovered long ago, now outside GSC's window
        self.prop.earliest_available_date = today - timedelta(days=600)
        self.prop.save()
        fake = FakeGSC(page_rows=[page_row("https://x.com/a")])
        run_ingest(fake, until=window_start + timedelta(days=1))

        dates = set(IngestionLog.objects.values_list("data_date", flat=True))
        self.assertEqual(dates, {window_start, window_start + timedelta(days=1)})

    def test_force_does_not_touch_rows_older_than_window(self):
        today = gsc_today()
        old_day = today - timedelta(days=INGEST_WINDOW_DAYS + 5)  # aged out of GSC's window
        self.prop.earliest_available_date = old_day
        self.prop.save()
        page = Page.objects.create(property=self.prop, url="https://x.com/a")
        PageDailyRow.objects.create(page=page, data_date=old_day, country="usa", device="DESKTOP",
                                    clicks=5, impressions=100, position=3.2,
                                    fetched_at=timezone.now())
        fake = FakeGSC()  # GSC returns nothing for the aged-out day
        run_ingest(fake, since=old_day, until=old_day, force=True)

        self.assertEqual(fake.page_fetches, 0)
        self.assertEqual(PageDailyRow.objects.filter(data_date=old_day).count(), 1)
        self.assertEqual(IngestionLog.objects.count(), 0)

    def test_range_before_window_warns(self):
        old = gsc_today() - timedelta(days=INGEST_WINDOW_DAYS + 30)
        self.prop.earliest_available_date = old
        self.prop.save()
        err = io.StringIO()
        with mock.patch("apps.gsc.management.commands.gsc_ingest.get_service", return_value=FakeGSC()):
            call_command("gsc_ingest", report=["pages"], since=old, until=old, stderr=err)
        self.assertIn("skipped", err.getvalue())
        self.assertEqual(IngestionLog.objects.count(), 0)

    def test_access_error_mid_run_keeps_earlier_failures(self):
        today = gsc_today()
        d1, d2 = today - timedelta(days=5), today - timedelta(days=4)
        fake = FakeGSC(date_rows=[date_row(d1)], page_rows=[page_row("https://x.com/a")],
                       status_by_day={d1.isoformat(): 500, d2.isoformat(): 403})
        with self.assertRaisesMessage(CommandError, "2 failed day(s)"):
            run_ingest(fake)
        self.assertEqual(fake.page_fetches, 2)  # stopped at the 403, today-3 never fetched

    def test_probe_access_error_counts_one_failure(self):
        other = GscProperty.objects.create(site_url="sc-domain:y.com", is_active=True)
        other.earliest_available_date = self.day
        other.save()
        self.prop.earliest_available_date = None
        self.prop.save()
        fake = FakeGSC(page_rows=[page_row("https://x.com/a")], probe_status=403)
        with self.assertRaisesMessage(CommandError, "1 failed day(s)"):
            run_ingest(fake, since=self.day, until=self.day)
        # the other property was still ingested
        self.assertEqual(IngestionLog.objects.get().property_id, other.id)

    def test_unexpected_property_error_does_not_stop_run(self):
        other = GscProperty.objects.create(site_url="sc-domain:y.com", is_active=True,
                                           earliest_available_date=self.day)
        fake = FakeGSC(page_rows=[page_row("https://x.com/a")])
        real = ensure_earliest_date

        def flaky(service, prop):
            if prop.pk == self.prop.pk:
                raise RuntimeError("token refresh failed")
            return real(service, prop)

        with mock.patch("apps.gsc.management.commands.gsc_ingest.ensure_earliest_date", side_effect=flaky):
            with self.assertRaisesMessage(CommandError, "1 failed day(s)"):
                run_ingest(fake, since=self.day, until=self.day)
        self.assertEqual(IngestionLog.objects.get().property_id, other.id)
