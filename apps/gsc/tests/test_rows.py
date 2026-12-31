from datetime import date, datetime, timedelta, timezone

from django.test import SimpleTestCase

from apps.gsc.ingest.base import query_rows, query_rows_with_metadata
from apps.gsc.ingest.rows import (
    DateRow, HourPageRow, HourRow, PageCountryDeviceRow, PageQueryCountryRow, PageRow, TotalRow,
)


class FakeGSC:
    """Returns `rows` for any query and records the request bodies."""

    def __init__(self, rows, metadata=None):
        self.rows, self.metadata, self.bodies = rows, metadata, []

    def searchanalytics(self):
        return self

    def query(self, siteUrl, body):
        self.bodies.append(body)
        return self

    def execute(self, num_retries=0):
        resp = {"rows": self.rows}
        if self.metadata:
            resp["metadata"] = self.metadata
        return resp


class FromApiTests(SimpleTestCase):
    def test_keys_map_to_named_fields_in_dimension_order(self):
        row = PageQueryCountryRow.from_api(
            {"keys": ["https://a/x", "electricista", "ecu"], "clicks": 2.0, "impressions": 30.0,
             "ctr": 0.066, "position": 4.5}
        )
        self.assertEqual((row.page, row.query, row.country), ("https://a/x", "electricista", "ecu"))
        self.assertEqual((row.clicks, row.impressions, row.position), (2, 30, 4.5))

    def test_page_country_device(self):
        row = PageCountryDeviceRow.from_api({"keys": ["https://a/", "ecu", "MOBILE"], "clicks": 1.0})
        self.assertEqual((row.page, row.country, row.device), ("https://a/", "ecu", "MOBILE"))

    def test_metrics_are_ints_and_default_to_zero(self):
        row = PageRow.from_api({"keys": ["https://a/"]})
        self.assertEqual((row.clicks, row.impressions, row.position), (0, 0, 0.0))
        self.assertIsInstance(PageRow.from_api({"keys": ["u"], "clicks": 3.0}).clicks, int)

    def test_hour_is_parsed_to_an_aware_datetime(self):
        row = HourPageRow.from_api({"keys": ["2026-12-20T05:00:00-08:00", "https://a/"]})
        self.assertEqual(row.hour, datetime(2026, 12, 20, 13, tzinfo=timezone.utc))
        self.assertEqual(row.hour.utcoffset(), timedelta(hours=-8))
        self.assertEqual(row.page, "https://a/")
        self.assertEqual(HourRow.from_api({"keys": ["2026-12-20T05:00:00-08:00"]}).hour, row.hour)

    def test_date_is_parsed_to_a_date_named_day(self):
        self.assertEqual(DateRow.from_api({"keys": ["2026-12-20"]}).day, date(2026, 12, 20))

    def test_total_row_has_no_keys(self):
        row = TotalRow.from_api({"clicks": 4.0, "impressions": 179.0, "position": 8.1})
        self.assertEqual((row.clicks, row.impressions, row.position), (4, 179, 8.1))

    def test_wrong_number_of_keys_raises(self):
        with self.assertRaisesMessage(ValueError, "HourPageRow expects 2 keys"):
            HourPageRow.from_api({"keys": ["2026-12-20T05:00:00-08:00"]})
        with self.assertRaises(ValueError):
            TotalRow.from_api({"keys": ["https://a/"]})

    def test_rows_are_immutable(self):
        row = PageRow.from_api({"keys": ["https://a/"]})
        with self.assertRaises(AttributeError):
            row.clicks = 5


class QueryRowsTests(SimpleTestCase):
    def test_sends_the_row_class_dimensions_and_parses_the_answer(self):
        fake = FakeGSC([{"keys": ["2026-12-20T05:00:00-08:00", "https://a/"], "clicks": 1.0}])
        rows = query_rows(fake, "sc-domain:a", {"type": "web"}, HourPageRow)
        self.assertEqual(fake.bodies[0]["dimensions"], ["hour", "page"])
        self.assertEqual(fake.bodies[0]["type"], "web")
        self.assertEqual([type(r) for r in rows], [HourPageRow])
        self.assertEqual(rows[0].page, "https://a/")

    def test_no_dimensions_key_for_a_total_row(self):
        fake = FakeGSC([{"clicks": 1.0, "impressions": 2.0}])
        query_rows(fake, "sc-domain:a", {"aggregationType": "byProperty"}, TotalRow)
        self.assertNotIn("dimensions", fake.bodies[0])

    def test_refuses_dimensions_in_body(self):
        with self.assertRaises(ValueError):
            query_rows(FakeGSC([]), "sc-domain:a", {"dimensions": ["page"]}, PageRow)

    def test_with_metadata_returns_gsc_metadata(self):
        meta = {"firstIncompleteHour": "2026-12-27T20:00:00-08:00"}
        rows, got = query_rows_with_metadata(FakeGSC([], meta), "sc-domain:a", {"type": "web"}, HourRow)
        self.assertEqual((rows, got), ([], meta))
        self.assertEqual(query_rows_with_metadata(FakeGSC([]), "sc-domain:a", {}, HourRow)[1], {})

