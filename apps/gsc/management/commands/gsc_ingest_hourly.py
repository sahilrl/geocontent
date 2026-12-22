"""
Fetch GSC's hourly data (last ~10 days) for active properties, for surge detection.

Run it at least every few days: hourly data older than ~10 days is gone from GSC for good.
Shares gsc_ingest's lock so the two never overlap. Exits non-zero if any property failed.
"""

import structlog
from django.core.management.base import BaseCommand, CommandError

from apps.gsc.ingest.base import ingest_lock
from apps.gsc.ingest.hourly import HOURLY_DAYS, ingest_hourly
from apps.gsc.models import GscProperty
from apps.gsc.services.cred import get_service

log = structlog.get_logger(__name__)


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
            failures = self._run(opts)
        if failures:
            raise CommandError(f"gsc_ingest_hourly failed for {failures} property(ies).")

    def _run(self, opts) -> int:
        service = get_service()
        properties = GscProperty.objects.filter(is_active=True)
        if opts["site_url"]:
            properties = properties.filter(site_url=opts["site_url"])
        failures = 0
        for prop in properties:
            try:
                stored = ingest_hourly(service, prop, opts["days"])
            except Exception as exc:  # one property's error must not stop the others
                log.error("gsc_ingest_hourly_failed", property=prop.site_url, error=str(exc))
                failures += 1
                continue
            log.info("gsc_ingest_hourly", property=prop.site_url, rows=stored)
        return failures
