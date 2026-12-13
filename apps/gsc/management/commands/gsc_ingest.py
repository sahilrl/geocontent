"""
Ingest Google Search Console data for active properties.

Built for cron/systemd: no prompts, a single advisory lock so runs never overlap, and a
non-zero exit if any day fails (the rest still get ingested and recorded). Every report runs
through one loop; --report narrows it to one. The work itself is apps.gsc.services.ingest.
"""

from datetime import date

from django.core.management.base import BaseCommand, CommandError

from apps.gsc.ingest import REPORTS
from apps.gsc.ingest.base import ingest_lock
from apps.gsc.services.cred import get_service
from apps.gsc.services.ingest import run_ingest
from apps.gsc.services.results import active_properties


class Command(BaseCommand):
    help = "Ingest Google Search Console data for active properties."

    def add_arguments(self, parser):
        parser.add_argument("--report", choices=sorted(REPORTS), action="append",
                            help="Report to run (repeatable); default runs all implemented.")
        parser.add_argument("--property", dest="site_url", help="Limit to one property's site_url.")
        parser.add_argument("--force", action="store_true", help="Refetch days already marked success.")
        parser.add_argument("--since", type=date.fromisoformat, help="Lower bound date (ISO).")
        parser.add_argument("--until", type=date.fromisoformat, help="Upper bound date (ISO).")

    def handle(self, *args, **opts):
        reports = [REPORTS[name]() for name in (opts["report"] or sorted(REPORTS))]
        with ingest_lock() as acquired:
            if not acquired:
                self.stdout.write("Another gsc_ingest run is active; exiting.")
                return
            result = run_ingest(get_service(), active_properties(opts["site_url"]), reports,
                                force=opts["force"], since=opts["since"], until=opts["until"])
        for warning in result.warnings:
            self.stderr.write(warning)
        if not result.ok:
            raise CommandError(f"gsc_ingest finished with {result.failure_count} failed day(s).")
