from django.test import SimpleTestCase

from apps.gsc.analysis.cannibal import QueryPageRow as R, find_cannibals, normalize_query


class CannibalTests(SimpleTestCase):
    def test_normalize(self):
        self.assertEqual(normalize_query("  Dallas   Plumber "), "dallas plumber")
        self.assertEqual(normalize_query("plumber dallas"), normalize_query("Dallas plumber"))

    def test_weaker_page_points_at_stronger(self):
        rows = [R("plumber dallas", 1, 30, 300, 4.0), R("plumber dallas", 2, 5, 200, 8.0)]
        self.assertEqual(find_cannibals(rows), {2: (1, "dallas plumber")})

    def test_word_order_variants_are_merged(self):
        rows = [R("plumber dallas", 1, 30, 40, 4.0), R("dallas plumber", 2, 5, 40, 8.0)]
        self.assertEqual(find_cannibals(rows), {2: (1, "dallas plumber")})  # 80 total impressions

    def test_small_share_not_flagged(self):
        rows = [R("q", 1, 30, 900, 4.0), R("q", 2, 1, 100, 8.0)]  # page 2 holds 10%
        self.assertEqual(find_cannibals(rows), {})

    def test_small_query_not_flagged(self):
        rows = [R("q", 1, 3, 25, 4.0), R("q", 2, 1, 20, 8.0)]
        self.assertEqual(find_cannibals(rows), {})

    def test_page_ranking_past_30_not_a_contender(self):
        rows = [R("q", 1, 30, 300, 4.0), R("q", 2, 0, 200, 45.0)]
        self.assertEqual(find_cannibals(rows), {})

    def test_excluded_page_skips_query(self):
        rows = [R("acme plumbing", 1, 30, 300, 1.0), R("acme plumbing", 2, 5, 200, 3.0)]
        self.assertEqual(find_cannibals(rows, excluded_page_ids={1}), {})

    def test_tie_on_clicks_broken_by_position(self):
        rows = [R("q", 1, 10, 300, 9.0), R("q", 2, 10, 300, 3.0)]
        self.assertEqual(find_cannibals(rows), {1: (2, "q")})

    def test_biggest_shared_query_wins(self):
        rows = [R("a", 1, 50, 300, 2.0), R("a", 3, 1, 100, 9.0),
                R("b", 2, 50, 3000, 2.0), R("b", 3, 1, 1000, 9.0)]
        self.assertEqual(find_cannibals(rows), {3: (2, "b")})
