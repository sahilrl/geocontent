from math import comb, exp, factorial

from django.test import SimpleTestCase

from apps.gsc.analysis.stats import binom_tail, count_tail


def poisson_tail_exact(x, mean):
    return 1 - sum(exp(-mean) * mean ** k / factorial(k) for k in range(x))


class CountTailTests(SimpleTestCase):
    def test_poisson_matches_closed_form(self):
        for x, mean in [(1, 0.5), (4, 0.15), (3, 2.0), (10, 4.0), (0, 3.0)]:
            self.assertAlmostEqual(count_tail(x, mean), poisson_tail_exact(x, mean), places=12)

    def test_tiny_tail_stays_accurate(self):
        # 1 − CDF would round to 0 here; summing the tail keeps it. P(X ≥ 30 | 0.15) ≈ e^-0.15·0.15^30/30!
        expected = exp(-0.15) * 0.15 ** 30 / factorial(30) * (1 + 0.15 / 31)
        self.assertAlmostEqual(count_tail(30, 0.15) / expected, 1.0, places=3)
        self.assertGreater(count_tail(30, 0.15), 0)

    def test_dispersion_widens_the_tail(self):
        self.assertGreater(count_tail(8, 2.0, dispersion=3.0), count_tail(8, 2.0))

    def test_negative_binomial_known_value(self):
        # mean 2, dispersion 2 → r = 2, p = 1/2: P(X=k) = (k+1) / 2^(k+3); P(X ≥ 3) = 1 − (1/4 + 2/8 + 3/16)
        self.assertAlmostEqual(count_tail(3, 2.0, dispersion=2.0), 1 - (1 / 4 + 2 / 8 + 3 / 16), places=12)

    def test_edges(self):
        self.assertEqual(count_tail(0, 0.0), 1.0)
        self.assertEqual(count_tail(1, 0.0), 0.0)
        with self.assertRaises(ValueError):
            count_tail(2, 1.0, dispersion=0.5)


class BinomTailTests(SimpleTestCase):
    def test_matches_closed_form(self):
        for k, n, p in [(3, 10, 0.2), (2, 2, 1 / 24), (30, 50, 0.04), (1, 5, 0.5)]:
            exact = sum(comb(n, j) * p ** j * (1 - p) ** (n - j) for j in range(k, n + 1))
            self.assertAlmostEqual(binom_tail(k, n, p) / exact, 1.0, places=9)

    def test_edges(self):
        self.assertEqual(binom_tail(0, 5, 0.1), 1.0)
        self.assertEqual(binom_tail(6, 5, 0.1), 0.0)
        self.assertEqual(binom_tail(1, 5, 0.0), 0.0)
        self.assertEqual(binom_tail(3, 5, 1.0), 1.0)
