from datetime import date, timedelta

from django.test import SimpleTestCase

from apps.gsc.analysis.rules import PageStats, Thresholds, classify, exclusion_reason, is_excluded_url
from apps.gsc.models import Diagnosis

B = Diagnosis.Bucket
TODAY = date(2026, 12, 1)
T = Thresholds()


def stats(**kw):
    base = dict(page_id=1, url="https://x.com/plumber-dallas/", impressions=1000, clicks=80,
                position=3.0, expected_clicks=80.0, expected_var=80 * 0.92)
    base.update(kw)
    return PageStats(**base)


class ExcludedUrlTests(SimpleTestCase):
    def test_excluded(self):
        for url in ["https://x.com/", "https://x.com", "https://x.com/about/", "https://x.com/Contact",
                    "https://x.com/tags/pipes/", "https://x.com/blog/page/2/", "https://x.com/privacy-policy",
                    # Spanish
                    "https://x.com/contacto/", "https://x.com/nosotros/", "https://x.com/aviso-legal/",
                    "https://x.com/categorias/x/", "https://x.com/blog/pagina/3/",
                    # language-prefixed home and pages
                    "https://x.com/en/", "https://x.com/es", "https://x.com/pt-br/", "https://x.com/en/contact/",
                    # tracking or duplicate variants
                    "https://x.com/?utm_source=google&utm_medium=organic", "https://x.com/a/?ref=1"]:
            self.assertTrue(is_excluded_url(url), url)

    def test_not_excluded(self):
        for url in ["https://x.com/plumber-dallas/", "https://x.com/blog/fix-a-leak/",
                    "https://x.com/services/about-our-pipes/", "https://x.com/en/car-locksmith-cuenca/",
                    "https://x.com/cerrajero-24-horas-cuenca/", "https://x.com/blog/normas-electricas/"]:
            self.assertFalse(is_excluded_url(url), url)

    def test_reason_names_the_kind(self):
        self.assertIn("home page", exclusion_reason("https://x.com/en/"))
        self.assertIn("query parameters", exclusion_reason("https://x.com/?utm_source=g"))


class SkipTests(SimpleTestCase):
    def test_excluded_flag_and_url(self):
        self.assertEqual(classify(stats(excluded=True), T, TODAY).bucket, B.SKIPPED)
        self.assertEqual(classify(stats(url="https://x.com/"), T, TODAY).bucket, B.SKIPPED)

    def test_locked(self):
        v = classify(stats(locked_until=TODAY), T, TODAY)
        self.assertEqual(v.bucket, B.SKIPPED)
        self.assertIn("cooling down", v.reason)
        self.assertNotEqual(classify(stats(locked_until=TODAY - timedelta(days=1)), T, TODAY).bucket, B.SKIPPED)

    def test_too_new_by_published_date(self):
        v = classify(stats(published_at=TODAY - timedelta(days=20)), T, TODAY)
        self.assertEqual(v.bucket, B.SKIPPED)
        self.assertIn("published 20 days ago", v.reason)
        self.assertNotEqual(classify(stats(published_at=TODAY - timedelta(days=30)), T, TODAY).bucket,
                            B.SKIPPED)

    def test_too_new_by_first_seen_only_after_data_start(self):
        new = stats(first_seen=TODAY - timedelta(days=20), data_start=TODAY - timedelta(days=400))
        self.assertEqual(classify(new, T, TODAY).bucket, B.SKIPPED)
        # Property data itself only began 20 days ago: page isn't known to be new.
        same = stats(first_seen=TODAY - timedelta(days=20), data_start=TODAY - timedelta(days=20))
        self.assertNotEqual(classify(same, T, TODAY).bucket, B.SKIPPED)

    def test_too_little_data(self):
        v = classify(stats(impressions=29, clicks=0), T, TODAY)
        self.assertEqual(v.bucket, B.SKIPPED)
        self.assertIn("29 impressions, minimum 30", v.reason)

    def test_site_thresholds_override_defaults(self):
        strict = Thresholds(min_impressions=100, min_page_age_days=90)
        self.assertEqual(classify(stats(impressions=99, clicks=0), strict, TODAY).bucket, B.SKIPPED)

    def test_skip_beats_cannibal(self):
        v = classify(stats(impressions=10), T, TODAY, cannibal=(2, "q"))
        self.assertEqual(v.bucket, B.SKIPPED)


class BucketTests(SimpleTestCase):
    def test_cannibal_beats_position_buckets(self):
        v = classify(stats(clicks=10), T, TODAY, cannibal=(2, "plumber dallas"))
        self.assertEqual(v.bucket, B.CANNIBAL)
        self.assertEqual(v.related_page_id, 2)
        self.assertIn("plumber dallas", v.reason)

    def test_snippet_when_shortfall_is_real(self):
        v = classify(stats(clicks=50), T, TODAY)  # 50 vs 80 expected on 1,000 impressions: z ≈ -3.5
        self.assertEqual(v.bucket, B.SNIPPET)
        self.assertAlmostEqual(v.expected_ctr, 0.08)
        self.assertIn("5.0% vs expected 8.0%", v.reason)

    def test_small_gap_is_healthy(self):
        # 72 vs 80: below expected but CTR is 90% of it and z ≈ -0.9.
        self.assertEqual(classify(stats(clicks=72), T, TODAY).bucket, B.HEALTHY)

    def test_big_page_small_gap_not_snippet(self):
        # 100k impressions, 7.5% vs 8%: statistically clear but not a practical problem.
        s = stats(impressions=100_000, clicks=7_500, expected_clicks=8_000.0, expected_var=8_000 * 0.92)
        self.assertEqual(classify(s, T, TODAY).bucket, B.HEALTHY)

    def test_low_ctr_on_little_data_is_noise(self):
        # 1 click vs 3 expected on 120 impressions: CTR is a third of expected, but that is noise.
        s = stats(impressions=120, clicks=1, expected_clicks=3.0, expected_var=3 * 0.975)
        self.assertEqual(classify(s, T, TODAY).bucket, B.HEALTHY)  # z ≈ -1.2

    def test_position_buckets(self):
        self.assertEqual(classify(stats(position=10.5), T, TODAY).bucket, B.HEALTHY)
        self.assertEqual(classify(stats(position=10.6), T, TODAY).bucket, B.STRIKING)
        self.assertEqual(classify(stats(position=30.0), T, TODAY).bucket, B.STRIKING)
        self.assertEqual(classify(stats(position=30.1), T, TODAY).bucket, B.MISMATCH)
