"""
Diagnose every page of active properties from the ingested GSC data, using fixed rules (no LLM).

Writes one Diagnosis row per page per run and prints a summary. --dry-run prints without saving.
Exits non-zero if any property could not be classified (the others still run).
"""

import structlog
from django.core.management.base import BaseCommand, CommandError

from apps.gsc.analysis.run import (
    CoverageError, PropertyResult, classify_property, default_window, save_diagnoses,
)
from apps.gsc.ingest.base import FINAL_LAG_DAYS, gsc_today
from apps.gsc.models import Diagnosis, GscProperty

log = structlog.get_logger(__name__)

B = Diagnosis.Bucket
ACTIONABLE = (B.SNIPPET, B.STRIKING, B.CANNIBAL, B.MISMATCH)


class Command(BaseCommand):
    help = "Diagnose pages of active GSC properties with rule-based checks."

    def add_arguments(self, parser):
        parser.add_argument("--property", dest="site_url", help="Limit to one property's site_url.")
        parser.add_argument("--days", type=int, default=90, help="Window length, ending 3 days ago (default 90).")
        parser.add_argument("--dry-run", action="store_true", help="Print the diagnosis, save nothing.")
        parser.add_argument("--allow-gaps", action="store_true",
                            help="Classify even if some days in the window weren't ingested.")
        parser.add_argument("--top", type=int, default=5, help="Pages to list per actionable bucket.")

    def handle(self, *args, **opts):
        if opts["days"] < 1:
            raise CommandError("--days must be at least 1.")
        today = gsc_today()
        start, end = default_window(opts["days"], today, FINAL_LAG_DAYS)

        properties = GscProperty.objects.filter(is_active=True)
        if opts["site_url"]:
            properties = properties.filter(site_url=opts["site_url"])

        failures = 0
        for prop in properties:
            try:
                result = classify_property(prop, start, end, today, allow_gaps=opts["allow_gaps"])
            except CoverageError as exc:
                log.error("gsc_classify_incomplete_data", property=prop.site_url, error=str(exc))
                self.stderr.write(f"{prop.site_url}: {exc}; run gsc_ingest or pass --allow-gaps.")
                failures += 1
                continue
            except Exception as exc:  # one property's surprise error must not sink the others
                log.error("gsc_classify_failed", property=prop.site_url, error=str(exc), exc_info=True)
                failures += 1
                continue

            if not opts["dry_run"]:
                saved = save_diagnoses(result)
                log.info("gsc_classify_saved", property=prop.site_url, diagnoses=saved)
            self._print(result, opts["top"], opts["dry_run"])

        if failures:
            raise CommandError(f"gsc_classify could not classify {failures} property(ies).")

    def _print(self, result: PropertyResult, top: int, dry_run: bool) -> None:
        w = self.stdout.write
        scope = ", ".join(c.upper() for c in result.settings.countries) or "all countries"
        w(f"\n{result.prop.site_url} · {result.window_start} -> {result.window_end} · {scope}"
          + (" · dry run, nothing saved" if dry_run else ""))
        if result.capped_days:
            w(f"  warning: {result.capped_days} day(s) hit GSC's row cap; small pages may be undercounted")
        counts = {b: len(result.by_bucket(b)) for b in B.values}
        w("  " + " · ".join(f"{B(b).label}: {n}" for b, n in counts.items() if n))
        for bucket in ACTIONABLE:
            rows = result.by_bucket(bucket)
            if not rows:
                continue
            w(f"\n  {B(bucket).label}")
            for r in rows[:top]:
                gain = f" · ~{r.gain:,.0f} clicks to gain" if r.gain else ""
                w(f"    {r.url}\n      {r.verdict.reason}{gain}")
