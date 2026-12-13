"""
Flag suspicious surges in clicks or impressions (likely bots), from hourly and daily GSC data.

Flag only: saves SurgeFlag rows and prints them; nothing else changes. --dry-run prints without
saving. --notify posts new flags to Telegram, each once; nothing is sent when there are none.
Run gsc_ingest and gsc_ingest_hourly first so the data is current.
The work itself is apps.gsc.services.diagnose.run_surges.
"""

from django.core.management.base import BaseCommand, CommandError

from apps.gsc.analysis.surge_run import Found, describe
from apps.gsc.models import GscProperty
from apps.gsc.services.diagnose import run_surges
from apps.gsc.services.results import active_properties, telegram_configured


class Command(BaseCommand):
    help = "Flag suspicious click/impression surges (likely bots) for active properties."

    def add_arguments(self, parser):
        parser.add_argument("--property", dest="site_url", help="Limit to one property's site_url.")
        parser.add_argument("--dry-run", action="store_true", help="Print the flags, save nothing.")
        parser.add_argument("--notify", action="store_true", help="Post new flags to Telegram, each once.")

    def handle(self, *args, **opts):
        if opts["notify"] and opts["dry_run"]:
            raise CommandError("--notify can't be used with --dry-run: only saved flags are posted.")
        if opts["notify"] and not telegram_configured():
            raise CommandError("--notify needs TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID set.")

        result = run_surges(active_properties(opts["site_url"]), dry_run=opts["dry_run"], notify=opts["notify"])
        for prop, found in result.details:
            self._print(prop, found, opts["dry_run"])
        for failure in result.failures:
            self.stderr.write(str(failure))
        if not result.ok:
            raise CommandError(f"gsc_surges had {result.failure_count} failure(s); see the log above.")

    def _print(self, prop: GscProperty, found: list[Found], dry_run: bool) -> None:
        w = self.stdout.write
        w(f"\n{prop.site_url} · {len(found)} surge flag(s)" + (" · dry run, nothing saved" if dry_run else ""))
        for f in sorted(found, key=lambda f: (f.surge.first_date, f.url or ""), reverse=True):
            s = f.surge
            w(f"  {f.url or 'whole site'}\n    "
              + describe(s.kind, s.metric, s.first_date, s.last_date, s.hour, s.value, s.baseline))
