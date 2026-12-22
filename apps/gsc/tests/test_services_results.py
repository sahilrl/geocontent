from datetime import date

from django.test import TestCase, override_settings

from apps.gsc.models import GscProperty
from apps.gsc.services.results import (
    Failure, StepResult, active_properties, for_each_property, telegram_configured,
)


class StepResultTests(TestCase):
    def test_ok_counts_and_failures(self):
        prop = GscProperty.objects.create(site_url="sc-domain:a.com")
        r = StepResult("gsc_x")
        self.assertTrue(r.ok)
        r.add("rows", 3)
        r.add("rows")
        r.fail(prop, ValueError("boom"), report="pages", day=date(2026, 12, 1))
        self.assertEqual(r.counts, {"rows": 4})
        self.assertFalse(r.ok)
        self.assertEqual(r.failure_count, 1)
        self.assertEqual(str(r.failures[0]), "sc-domain:a.com · pages 2026-12-01: boom")

    def test_failure_without_report(self):
        self.assertEqual(str(Failure("sc-domain:a.com", "down")), "sc-domain:a.com: down")


class ForEachPropertyTests(TestCase):
    def setUp(self):
        self.a = GscProperty.objects.create(site_url="sc-domain:a.com", is_active=True)
        self.b = GscProperty.objects.create(site_url="sc-domain:b.com", is_active=True)
        GscProperty.objects.create(site_url="sc-domain:off.com", is_active=False)

    def test_active_properties(self):
        self.assertEqual({p.site_url for p in active_properties()}, {"sc-domain:a.com", "sc-domain:b.com"})
        self.assertEqual([p.site_url for p in active_properties("sc-domain:b.com")], ["sc-domain:b.com"])
        self.assertEqual(list(active_properties("sc-domain:off.com")), [])

    def test_error_recorded_and_next_property_runs(self):
        seen = []

        def fn(prop, result):
            seen.append(prop.site_url)
            if prop == self.a:
                raise RuntimeError("token expired")
            result.add("done")

        r = for_each_property("gsc_x", [self.a, self.b], fn)
        self.assertEqual(seen, ["sc-domain:a.com", "sc-domain:b.com"])
        self.assertEqual(r.counts, {"done": 1})
        self.assertEqual([(f.site_url, f.error) for f in r.failures], [("sc-domain:a.com", "token expired")])
        self.assertEqual(r.step, "gsc_x")

    @override_settings(TELEGRAM_BOT_TOKEN="t", TELEGRAM_CHAT_ID="")
    def test_telegram_needs_both_settings(self):
        self.assertFalse(telegram_configured())
        with self.settings(TELEGRAM_CHAT_ID="42"):
            self.assertTrue(telegram_configured())
