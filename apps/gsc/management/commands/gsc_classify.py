"""
Diagnose every page of active properties from the ingested GSC data, using fixed rules (no LLM).

Writes one Diagnosis row per page per run and prints a summary. --dry-run prints without saving.
--notify also posts new problems to Telegram (TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID): each problem
once, and nothing at all when a run finds nothing new.
Exits non-zero if any property could not be classified (the others still run).
"""

import structlog
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from apps.gsc.analysis.run import (
    CoverageError, PropertyResult, classify_property, default_window, save_diagnoses,
)
from apps.gsc.ingest.base import FINAL_LAG_DAYS, gsc_today
from apps.gsc.models import Diagnosis, GscProperty
from apps.gsc.notify.ledger import mark_posted, new_issues
from apps.gsc.notify.telegram import TelegramError, post_issues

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
        parser.add_argument("--notify", action="store_true", help="Post new problems to Telegram, each once.")

    def handle(self, *args, **opts):
        if opts["days"] < 1:
            raise CommandError("--days must be at least 1.")
        if opts["notify"] and not (settings.TELEGRAM_BOT_TOKEN and settings.TELEGRAM_CHAT_ID):
            raise CommandError("--notify needs TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID set.")
        if opts["notify"] and opts["dry_run"]:
            raise CommandError("--notify can't be used with --dry-run: only saved diagnoses are posted.")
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

            if opts["notify"]:
                failures += self._notify(result)

        if failures:
            raise CommandError(f"gsc_classify had {failures} failure(s); see the log above.")

    def _notify(self, result: PropertyResult) -> int:
        site = result.prop.site_url
        issues = new_issues(result)
        if not issues:
            log.info("gsc_classify_nothing_new", property=site)
            return 0
        try:
            sent = post_issues(result, issues, settings.TELEGRAM_BOT_TOKEN, settings.TELEGRAM_CHAT_ID,
                               on_sent=mark_posted)
        except TelegramError as exc:  # diagnoses are saved; unposted issues stay new for next run
            log.error("gsc_classify_notify_failed", property=site, error=str(exc))
            self.stderr.write(f"{site}: {exc}")
            return 1
        log.info("gsc_classify_notified", property=site, issues=len(issues), messages=sent)
        return 0

    def _print(self, result: PropertyResult, top: int, dry_run: bool) -> None:
        w = self.stdout.write
        scope = ", ".join(c.upper() for c in result.settings.countries) or "all countries"
        w(f"\n{result.prop.site_url} · {result.window_start} -> {result.window_end} · {scope}"
          + (" · dry run, nothing saved" if dry_run else ""))
        if result.settings.countries:
            w("  note: per-country numbers: GSC hides rare page x country rows, so small pages undercount")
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
