"""
Fetch GSC's hourly data (last ~10 days) for active properties, for surge detection.

Run it at least every few days: hourly data older than ~10 days is gone from GSC for good.
Shares gsc_ingest's lock so the two never overlap. Exits non-zero if any property failed.
The work itself is apps.gsc.services.ingest.run_hourly.
"""

from django.core.management.base import BaseCommand, CommandError

from apps.gsc.ingest.base import ingest_lock
from apps.gsc.ingest.hourly import HOURLY_DAYS
from apps.gsc.services.cred import get_service
from apps.gsc.services.ingest import run_hourly
from apps.gsc.services.results import active_properties


class Command(BaseCommand):
    help = "Fetch the last ~10 days of hourly GSC data for active properties."

    def add_arguments(self, parser):
        parser.add_argument("--property", dest="site_url", help="Limit to one property's site_url.")
        parser.add_argument("--days", type=int, default=HOURLY_DAYS, help="Days back to fetch (default 10).")

    def handle(self, *args, **opts):
        with ingest_lock() as acquired:
            if not acquired:
                self.stdout.write("Another gsc_ingest run is active; exiting.")
                return
            result = run_hourly(get_service(), active_properties(opts["site_url"]), opts["days"])
        if not result.ok:
            raise CommandError(f"gsc_ingest_hourly failed for {result.failure_count} property(ies).")
