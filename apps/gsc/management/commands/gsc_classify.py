"""
Diagnose every page of active properties from the ingested GSC data, using fixed rules (no LLM).

Writes one Diagnosis row per page per run and prints a summary. --dry-run prints without saving.
--notify also posts new problems to Telegram (TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID): each problem
once, and nothing at all when a run finds nothing new.
Exits non-zero if any property could not be classified (the others still run).
The work itself is apps.gsc.services.diagnose.run_classify.
"""

from django.core.management.base import BaseCommand, CommandError

from apps.gsc.analysis.run import PropertyResult
from apps.gsc.models import Diagnosis
from apps.gsc.services.diagnose import run_classify
from apps.gsc.services.results import active_properties, telegram_configured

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
        if opts["notify"] and not telegram_configured():
            raise CommandError("--notify needs TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID set.")
        if opts["notify"] and opts["dry_run"]:
            raise CommandError("--notify can't be used with --dry-run: only saved diagnoses are posted.")

        result = run_classify(active_properties(opts["site_url"]), days=opts["days"],
                              allow_gaps=opts["allow_gaps"], dry_run=opts["dry_run"], notify=opts["notify"])
        for classified in result.details:
            self._print(classified, opts["top"], opts["dry_run"])
        for failure in result.failures:
            self.stderr.write(str(failure))
        if not result.ok:
            raise CommandError(f"gsc_classify had {result.failure_count} failure(s); see the log above.")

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
                gain = f" · {r.gain_text} to gain" if r.gain_text else ""
                w(f"    {r.url}\n      {r.verdict.reason}{gain}")
