from django.test import SimpleTestCase

from apps.gsc.analysis.curve import DEFAULT_CTR, BucketTotals, position_bucket, site_curve


class SiteCurveTests(SimpleTestCase):
    def test_no_data_gives_default_curve(self):
        self.assertEqual(site_curve({}), DEFAULT_CTR)

    def test_lots_of_data_follows_the_site(self):
        curve = site_curve({1: BucketTotals(clicks=10_000, impressions=100_000)})  # site CTR 10%
        self.assertAlmostEqual(curve[1], 0.10, delta=0.003)
        self.assertEqual(curve[2], DEFAULT_CTR[2])  # untouched positions keep the default

    def test_little_data_stays_near_default(self):
        curve = site_curve({1: BucketTotals(clicks=0, impressions=40)})
        self.assertAlmostEqual(curve[1], DEFAULT_CTR[1], delta=0.015)

    def test_position_bucket_rounds_and_clamps(self):
        self.assertEqual(position_bucket(0.6), 1)
        self.assertEqual(position_bucket(2.4), 2)
        self.assertEqual(position_bucket(2.6), 3)
        self.assertEqual(position_bucket(27.0), 10)
