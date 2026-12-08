"""
The diagnosis rules, as pure functions over a page's window numbers. No DB access, so every rule
is tested with made-up numbers. Rules are checked in order and the first match wins:

    1. skipped   excluded page type, cooling down after a change, too new, or too little data
    2. cannibal  loses a shared query to another of the site's pages (decided in cannibal.py)
    3. snippet   page 1, but clicks are well below the site's expected CTR (and not by chance)
    4. striking  position 10.5-30: close to page 1
    5. mismatch  position worse than 30
    6. healthy   everything else

Dead and not-indexed pages need the Hugo page list and URL Inspection data, so they come later.
"""

import math
import re
from dataclasses import dataclass
from datetime import date
from urllib.parse import urlsplit

from apps.gsc.models import Diagnosis

Bucket = Diagnosis.Bucket

PAGE_ONE_MAX = 10.5      # weighted position at or above this is page 1
STRIKING_MAX = 30.0      # page 2-3; worse than this is a mismatch
SNIPPET_Z = -2.0         # click shortfall this unlikely to be chance (about 2 standard deviations)
SNIPPET_MIN_GAP = 0.8    # and CTR below 80% of expected, so tiny gaps on big pages don't count

# First path segment of pages that never need an SEO fix (English and Spanish, the sites'
# languages). Used until Hugo fills Page.excluded.
EXCLUDED_SEGMENTS = frozenset({
    # about / contact / legal
    "about", "about-us", "contact", "contact-us", "privacy", "privacy-policy", "terms",
    "terms-of-service", "terms-and-conditions", "legal", "cookie-policy", "cookies",
    "nosotros", "sobre-nosotros", "quienes-somos", "contacto", "contactanos", "contactenos",
    "privacidad", "politica-de-privacidad", "politica-privacidad", "aviso-legal", "terminos",
    "terminos-y-condiciones", "politica-de-cookies",
    # taxonomy lists, authors, search
    "tags", "tag", "categories", "category", "author", "authors", "search",
    "etiquetas", "etiqueta", "categorias", "categoria", "autor", "autores", "buscar",
})
_LANGUAGE = re.compile(r"[a-z]{2}(-[a-z]{2})?")         # /en/, /es/, /pt-br/ prefixes
_PAGINATION = re.compile(r"/(page|pagina)/\d+$")


@dataclass(frozen=True)
class Thresholds:
    """Defaults for properties without a Site row; a Site sets its own.

    Kept low on purpose: the real sites get a few hundred impressions per page in 90 days at
    best, and young ones have little history. The snippet z-test already guards against noise,
    so these only screen out pages with next to no data.
    """

    min_impressions: int = 30
    min_page_age_days: int = 30


@dataclass(frozen=True)
class PageStats:
    """One page's numbers over the window (target countries only) plus its flags."""

    page_id: int
    url: str
    impressions: int = 0
    clicks: int = 0
    position: float | None = None       # impression-weighted
    expected_clicks: float = 0.0        # Σ impressions × expected CTR, per position bucket
    expected_var: float = 0.0           # Σ impressions × exp × (1 − exp): binomial variance
    excluded: bool = False
    locked_until: date | None = None
    published_at: date | None = None    # from Hugo, once mapped
    first_seen: date | None = None      # first day with data; age stand-in until Hugo
    data_start: date | None = None      # first day the property has data at all

    @property
    def ctr(self) -> float:
        return self.clicks / self.impressions if self.impressions else 0.0

    @property
    def expected_ctr(self) -> float:
        return self.expected_clicks / self.impressions if self.impressions else 0.0


@dataclass(frozen=True)
class Verdict:
    bucket: str
    reason: str
    related_page_id: int | None = None
    expected_ctr: float | None = None


def exclusion_reason(url: str) -> str | None:
    """Why a URL never gets an SEO verdict, judged by URL until Hugo fills Page.excluded."""
    parts = urlsplit(url)
    if parts.query:
        return "URL with query parameters (tracking or a duplicate of another page)"
    path = parts.path.lower().rstrip("/")
    if _PAGINATION.search(path):
        return "excluded page type (paginated list)"
    segments = [seg for seg in path.split("/") if seg]
    if segments and _LANGUAGE.fullmatch(segments[0]):
        segments = segments[1:]  # /en/about/ is judged like /about/
    if not segments:
        return "excluded page type (home page)"
    if segments[0] in EXCLUDED_SEGMENTS:
        return "excluded page type (about, contact, legal, lists)"
    return None


def is_excluded_url(url: str) -> bool:
    return exclusion_reason(url) is not None


def skip_reason(s: PageStats, t: Thresholds, today: date) -> str | None:
    if s.excluded:
        return "excluded page type"
    if reason := exclusion_reason(s.url):
        return reason
    if s.locked_until and s.locked_until >= today:
        return f"cooling down after a change until {s.locked_until.isoformat()}"
    if s.published_at:
        age = (today - s.published_at).days
        if age < t.min_page_age_days:
            return f"published {age} days ago, minimum {t.min_page_age_days}"
    elif s.first_seen and s.data_start and s.first_seen > s.data_start:
        # Only a real "new page" signal when the page appeared after the property's data began.
        age = (today - s.first_seen).days
        if age < t.min_page_age_days:
            return f"first seen in Search Console {age} days ago, minimum {t.min_page_age_days}"
    if s.impressions < t.min_impressions:
        return f"{s.impressions:,} impressions, minimum {t.min_impressions:,}"
    return None


def snippet_z(s: PageStats) -> float | None:
    """How many standard deviations clicks fall below expectation; None if it can't be judged."""
    if s.expected_var <= 0:
        return None
    return (s.clicks - s.expected_clicks) / math.sqrt(s.expected_var)


def classify(s: PageStats, t: Thresholds, today: date,
             cannibal: tuple[int, str] | None = None) -> Verdict:
    """Bucket for one page. `cannibal` is (stronger page id, query) when the page loses a query."""
    reason = skip_reason(s, t, today)
    if reason:
        return Verdict(Bucket.SKIPPED, reason)

    if cannibal:
        strong_id, query = cannibal
        return Verdict(Bucket.CANNIBAL,
                       f'competes with another page for "{query}" and gets fewer clicks',
                       related_page_id=strong_id)

    pos = s.position
    if pos is not None and pos <= PAGE_ONE_MAX:
        exp = s.expected_ctr
        z = snippet_z(s)
        numbers = (f"position {pos:.1f}, CTR {s.ctr:.1%} vs expected {exp:.1%} "
                   f"({s.clicks:,} clicks vs {s.expected_clicks:,.0f} expected)")
        if z is not None and z < SNIPPET_Z and s.ctr < SNIPPET_MIN_GAP * exp:
            return Verdict(Bucket.SNIPPET, numbers, expected_ctr=exp)
        return Verdict(Bucket.HEALTHY, numbers, expected_ctr=exp)

    if pos is not None and pos <= STRIKING_MAX:
        return Verdict(Bucket.STRIKING, f"position {pos:.1f} on {s.impressions:,} impressions")

    return Verdict(Bucket.MISMATCH, f"position {pos:.1f} on {s.impressions:,} impressions")
