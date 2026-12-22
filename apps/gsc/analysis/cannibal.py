"""
Cannibalization: two of the site's pages competing for the same search.

Works on query rows already summed per (query, page) over the window. A query counts when it has
enough impressions and at least two pages each take a real share of them while ranking within
the top 30. The weaker page (fewer clicks, then worse position) is flagged, pointing at the
stronger one as the merge target.

Rules find the overlap; whether the two pages really serve the same intent is a human call, so
the verdict is a "check this", not an automatic merge.
"""

from collections import defaultdict
from dataclasses import dataclass

MIN_QUERY_IMPRESSIONS = 50   # ignore queries too small to matter
MIN_SHARE = 0.20             # each competing page holds at least this share of the query's impressions
MAX_POSITION = 30.0          # both pages must actually rank


@dataclass(frozen=True)
class QueryPageRow:
    query: str
    page_id: int
    clicks: int
    impressions: int
    position: float  # impression-weighted over the window


def normalize_query(query: str) -> str:
    """Lowercase, collapse spaces and sort words, so "Dallas  plumber" == "plumber dallas"."""
    return " ".join(sorted(query.lower().split()))


def find_cannibals(rows, excluded_page_ids=frozenset()) -> dict[int, tuple[int, str]]:
    """Return {weaker page id: (stronger page id, query)}.

    Queries touching an excluded page (home, about, ...) are skipped: brand searches show those
    alongside service pages and that isn't cannibalization. When a page loses several queries,
    the one with the most shared impressions wins.
    """
    # Merge rows whose queries normalize the same.
    merged: dict[str, dict[int, list[float]]] = defaultdict(dict)
    for r in rows:
        if not r.query:
            continue
        agg = merged[normalize_query(r.query)].setdefault(r.page_id, [0, 0, 0.0])
        agg[0] += r.clicks
        agg[1] += r.impressions
        agg[2] += r.position * r.impressions

    best: dict[int, tuple[int, str, int]] = {}  # weak -> (strong, query, shared impressions)
    for query, pages in merged.items():
        if excluded_page_ids & pages.keys():
            continue
        total = sum(p[1] for p in pages.values())
        if total < MIN_QUERY_IMPRESSIONS:
            continue
        contenders = []
        for page_id, (clicks, impr, pos_x_impr) in pages.items():
            pos = pos_x_impr / impr if impr else None
            if impr / total >= MIN_SHARE and pos is not None and pos <= MAX_POSITION:
                contenders.append((page_id, clicks, impr, pos))
        if len(contenders) < 2:
            continue
        contenders.sort(key=lambda c: (-c[1], c[3]))  # most clicks, then best position
        strong_id = contenders[0][0]
        for weak_id, _, impr, _ in contenders[1:]:
            shared = impr + contenders[0][2]
            if weak_id not in best or shared > best[weak_id][2]:
                best[weak_id] = (strong_id, query, shared)
    return {weak: (strong, query) for weak, (strong, query, _) in best.items()}
