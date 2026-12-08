from datetime import date

from django.test import TestCase

from apps.gsc.analysis.rules import PageStats, Thresholds, Verdict
from apps.gsc.analysis.run import PageResult, PropertyResult, Settings, save_diagnoses
from apps.gsc.models import Diagnosis, GscProperty, Page, TelegramPost
from apps.gsc.notify.ledger import mark_posted, new_issues

B = Diagnosis.Bucket


class LedgerTests(TestCase):
    def setUp(self):
        self.prop = GscProperty.objects.create(site_url="sc-domain:x.com")
        self.a = Page.objects.create(property=self.prop, url="https://x.com/a/")
        self.b = Page.objects.create(property=self.prop, url="https://x.com/b/")

    def run_once(self, buckets: dict, post=True) -> list[str]:
        """Save one classify run with {page: bucket}; post its new issues. Returns posted urls."""
        result = PropertyResult(
            self.prop, date(2026, 9, 1), date(2026, 11, 29), Settings(Thresholds(), ()),
            results=[PageResult(PageStats(p.id, p.url, impressions=500), Verdict(b, "r"))
                     for p, b in buckets.items()],
        )
        save_diagnoses(result)
        fresh = new_issues(result)
        if post:
            mark_posted(r.diagnosis_id for r in fresh)
        return [r.url for r in fresh]

    def test_first_time_problem_is_new(self):
        self.assertEqual(self.run_once({self.a: B.SNIPPET, self.b: B.HEALTHY}), ["https://x.com/a/"])

    def test_same_problem_posted_once(self):
        self.run_once({self.a: B.SNIPPET})
        self.assertEqual(self.run_once({self.a: B.SNIPPET}), [])
        self.assertEqual(self.run_once({self.a: B.SNIPPET}), [])
        self.assertEqual(TelegramPost.objects.count(), 1)

    def test_bucket_change_is_a_new_problem(self):
        self.run_once({self.a: B.STRIKING})
        self.assertEqual(self.run_once({self.a: B.SNIPPET}), ["https://x.com/a/"])

    def test_problem_returning_after_recovery_is_posted_again(self):
        self.run_once({self.a: B.SNIPPET})
        self.run_once({self.a: B.HEALTHY})
        self.assertEqual(self.run_once({self.a: B.SNIPPET}), ["https://x.com/a/"])

    def test_unposted_problem_stays_new(self):
        # Runs without posting (no --notify, or Telegram failed) don't count as posted.
        self.run_once({self.a: B.SNIPPET}, post=False)
        self.run_once({self.a: B.SNIPPET}, post=False)
        self.assertEqual(self.run_once({self.a: B.SNIPPET}), ["https://x.com/a/"])

    def test_skipped_and_healthy_never_posted(self):
        self.assertEqual(self.run_once({self.a: B.SKIPPED, self.b: B.HEALTHY}), [])
