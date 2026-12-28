from datetime import datetime, timedelta
from unittest import mock

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase
from django.utils import timezone

from apps.gsc.ingest.base import GSC_TZ, gsc_today
from apps.gsc.ingest.hourly import persist_hourly
from apps.gsc.models import GscProperty, HourlyFetch, HourlyRow, Page


def iso(day, hour):
    return datetime(day.year, day.month, day.day, hour, tzinfo=GSC_TZ).isoformat()


def total(day, hour, clicks, impressions):
    return {"keys": [iso(day, hour)], "clicks": clicks, "impressions": impressions, "position": 5.0}


def page(day, hour, url, clicks, impressions):
    return {"keys": [iso(day, hour), url], "clicks": clicks, "impressions": impressions, "position": 5.0}


class FakeGSC:
    def __init__(self, totals=(), pages=(), fail=False, incomplete=None):
        self.totals, self.pages, self.fail = list(totals), list(pages), fail
        self.incomplete = incomplete  # metadata.firstIncompleteHour, sent on hour-only queries
        self.bodies = []

    def searchanalytics(self):
        return self

    def query(self, siteUrl, body):
        self._body = body
        return self

    def execute(self, num_retries=0):
        self.bodies.append(self._body)
        if self.fail:
            raise RuntimeError("boom")
        if self._body.get("startRow", 0) > 0:
            return {"rows": []}
        if self._body["dimensions"] == ["hour"]:
            resp = {"rows": self.totals}
            if self.incomplete:
                resp["metadata"] = {"firstIncompleteHour": self.incomplete}
            return resp
        return {"rows": self.pages}


class HourlyIngestTests(TestCase):
    def setUp(self):
        self.prop = GscProperty.objects.create(site_url="sc-domain:x.com", is_active=True)
        self.today = gsc_today()

    def run_cmd(self, fake):
        with mock.patch("apps.gsc.management.commands.gsc_ingest_hourly.get_service", return_value=fake):
            call_command("gsc_ingest_hourly")

    def test_stores_property_and_page_hours(self):
        d = self.today - timedelta(days=1)
        fake = FakeGSC([total(d, 9, 3, 20)], [page(d, 9, "https://x.com/a/", 2, 15)])
        self.run_cmd(fake)

        prop_row = HourlyRow.objects.get(page__isnull=True)
        self.assertEqual((prop_row.clicks, prop_row.impressions), (3, 20))
        self.assertEqual(prop_row.hour, datetime(d.year, d.month, d.day, 9, tzinfo=GSC_TZ))
        page_row = HourlyRow.objects.get(page__isnull=False)
        self.assertEqual((page_row.page.url, page_row.clicks), ("https://x.com/a/", 2))
        self.assertEqual(fake.bodies[0]["dataState"], "hourly_all")
        self.assertEqual(fake.bodies[0]["endDate"], self.today.isoformat())

    def test_rerun_replaces_returned_days(self):
        d = self.today - timedelta(days=1)
        self.run_cmd(FakeGSC([total(d, 9, 3, 20)]))
        self.run_cmd(FakeGSC([total(d, 9, 5, 25)]))  # GSC revised the hour
        self.assertEqual(list(HourlyRow.objects.values_list("clicks", flat=True)), [5])

    def test_aged_out_days_are_kept(self):
        old = self.today - timedelta(days=20)
        HourlyRow.objects.create(property=self.prop, hour=datetime(old.year, old.month, old.day, 9, tzinfo=GSC_TZ),
                                 clicks=7, impressions=9, fetched_at=timezone.now())
        d = self.today - timedelta(days=2)
        self.run_cmd(FakeGSC([total(d, 9, 1, 2)]))
        self.assertEqual(HourlyRow.objects.count(), 2)  # old hour kept as history

    def test_empty_answer_wipes_nothing(self):
        d = self.today - timedelta(days=1)
        self.run_cmd(FakeGSC([total(d, 9, 3, 20)]))
        self.assertEqual(persist_hourly(self.prop, [], []), 0)
        self.assertEqual(HourlyRow.objects.count(), 1)

    def test_failure_counted_and_other_properties_continue(self):
        with self.assertRaisesMessage(CommandError, "1 property"):
            self.run_cmd(FakeGSC(fail=True))
        self.assertEqual(Page.objects.count(), 0)

    def test_first_incomplete_hour_is_stored(self):
        d = self.today - timedelta(days=1)
        self.run_cmd(FakeGSC([total(d, 9, 3, 20)], incomplete=iso(self.today, 5)))
        fetch = HourlyFetch.objects.get(property=self.prop)
        self.assertEqual(fetch.first_incomplete_hour,
                         datetime(self.today.year, self.today.month, self.today.day, 5, tzinfo=GSC_TZ))

        self.run_cmd(FakeGSC([total(d, 9, 3, 20)], incomplete=iso(self.today, 7)))  # later run moves it
        fetch.refresh_from_db()
        self.assertEqual(fetch.first_incomplete_hour.astimezone(GSC_TZ).hour, 7)
        self.assertEqual(HourlyFetch.objects.count(), 1)

    def test_missing_metadata_stores_none(self):
        d = self.today - timedelta(days=1)
        self.run_cmd(FakeGSC([total(d, 9, 3, 20)]))
        self.assertIsNone(HourlyFetch.objects.get(property=self.prop).first_incomplete_hour)

