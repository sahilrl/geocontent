"""
Flag suspicious surges in clicks or impressions (likely bots), from hourly and daily GSC data.

Flag only: saves SurgeFlag rows and prints them; nothing else changes. --dry-run prints without
saving. Run gsc_ingest and gsc_ingest_hourly first so the data is current.
"""

import structlog
from django.core.management.base import BaseCommand, CommandError

from apps.gsc.analysis.surge_run import Found, describe, detect_property, save_flags
from apps.gsc.ingest.base import gsc_today
from apps.gsc.models import GscProperty

log = structlog.get_logger(__name__)


class Command(BaseCommand):
    help = "Flag suspicious click/impression surges (likely bots) for active properties."

    def add_arguments(self, parser):
        parser.add_argument("--property", dest="site_url", help="Limit to one property's site_url.")
        parser.add_argument("--dry-run", action="store_true", help="Print the flags, save nothing.")

    def handle(self, *args, **opts):
        today = gsc_today()
        properties = GscProperty.objects.filter(is_active=True)
        if opts["site_url"]:
            properties = properties.filter(site_url=opts["site_url"])

        failures = 0
        for prop in properties:
            try:
                found = detect_property(prop, today)
                if not opts["dry_run"]:
                    save_flags(prop, found)
            except Exception as exc:  # one property's error must not stop the others
                log.error("gsc_surges_failed", property=prop.site_url, error=str(exc), exc_info=True)
                failures += 1
                continue
            log.info("gsc_surges", property=prop.site_url, flags=len(found))
            self._print(prop, found, opts["dry_run"])

        if failures:
            raise CommandError(f"gsc_surges had {failures} failure(s); see the log above.")

    def _print(self, prop: GscProperty, found: list[Found], dry_run: bool) -> None:
        w = self.stdout.write
        w(f"\n{prop.site_url} · {len(found)} surge flag(s)" + (" · dry run, nothing saved" if dry_run else ""))
        for f in sorted(found, key=lambda f: (f.surge.first_date, f.url or ""), reverse=True):
            s = f.surge
            w(f"  {f.url or 'whole site'}\n    "
              + describe(s.kind, s.metric, s.first_date, s.last_date, s.hour, s.value, s.baseline))
