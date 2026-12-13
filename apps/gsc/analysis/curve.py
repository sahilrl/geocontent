"""
Expected CTR by position, blended from the site's own data and a default curve.

Small sites have too few impressions per position to trust their own CTR, so each position starts
with PRIOR_WEIGHT "virtual" impressions at the default CTR. Little data reads as the default curve;
lots of data reads as the site's real curve (which already reflects map packs and other SERP
features that steal clicks on local searches).
"""

from dataclasses import dataclass

# Rough organic CTR by position for page 1. A starting point, tuned once real output is seen.
DEFAULT_CTR: dict[int, float] = {
    1: 0.28, 2: 0.15, 3: 0.10, 4: 0.07, 5: 0.05,
    6: 0.04, 7: 0.03, 8: 0.025, 9: 0.022, 10: 0.02,
}
PRIOR_WEIGHT = 1000  # virtual impressions per position at the default CTR
TOP_POSITION = 10    # positions past page 1 share the position-10 value


@dataclass
class BucketTotals:
    clicks: int = 0
    impressions: int = 0


def position_bucket(position: float) -> int:
    """Rounded position, clamped to 1..TOP_POSITION."""
    return min(max(round(position), 1), TOP_POSITION)


def site_curve(totals: dict[int, BucketTotals], prior_weight: int = PRIOR_WEIGHT) -> dict[int, float]:
    """Expected CTR for positions 1..10 from the site's clicks/impressions per position bucket."""
    curve = {}
    for pos, default in DEFAULT_CTR.items():
        t = totals.get(pos, BucketTotals())
        curve[pos] = (t.clicks + prior_weight * default) / (t.impressions + prior_weight)
    return curve
