"""
Sync GscProperty rows with the properties the service account can read live in GSC.

GSC's sites.list() only returns properties the service account can *currently* read, with
no timestamp for when access was gained or lost. So we cannot know when access was revoked:
a property that was synced before but is absent now is treated as a soft delete — the row is
kept and forced inactive, never hard-deleted.
"""

from dataclasses import dataclass, field
from enum import StrEnum

import structlog
from django.db import transaction

from apps.gsc.models import GscProperty
from apps.gsc.services.cred import get_service

log = structlog.get_logger(__name__)


class PermissionLevel(StrEnum):
    OWNER = "siteOwner"
    FULL = "siteFullUser"
    RESTRICTED = "siteRestrictedUser"
    UNVERIFIED = "siteUnverifiedUser"


ACCESS_LEVELS = frozenset({PermissionLevel.OWNER, PermissionLevel.FULL, PermissionLevel.RESTRICTED})


def list_site_entries(service=None) -> list[dict]:
    """Raw siteEntry list from GSC (siteUrl + permissionLevel), unfiltered.

    Raises CredentialError (from get_service) or googleapiclient HttpError on API failure.
    """
    service = service or get_service()
    return service.sites().list().execute().get("siteEntry", [])


def fetch_accessible_site_urls(service=None) -> set[str]:
    """siteUrls the service account actually has access to, right now."""
    return {
        entry["siteUrl"]
        for entry in list_site_entries(service)
        if entry.get("permissionLevel") in ACCESS_LEVELS
    }


@dataclass
class SyncResult:
    created: list[str] = field(default_factory=list)
    deactivated: list[str] = field(default_factory=list)
    accessible: int = 0


@transaction.atomic
def sync_properties(service=None) -> SyncResult:
    """Reconcile the GscProperty table with the live set of accessible properties.

    - New accessible property -> created, inactive by default.
    - Stored property missing from the live set -> forced inactive (soft delete), row kept.
    - Everything else is left untouched (an admin's activation choice is preserved).
    """
    live = fetch_accessible_site_urls(service)
    result = SyncResult(accessible=len(live))

    existing = {prop.site_url: prop for prop in GscProperty.objects.all()}

    for site_url in live:
        if site_url not in existing:
            GscProperty.objects.create(site_url=site_url)
            result.created.append(site_url)

    for site_url, prop in existing.items():
        if site_url not in live and prop.is_active:
            prop.is_active = False
            prop.save(update_fields=["is_active", "updated_at"])
            result.deactivated.append(site_url)

    log.info(
        "gsc_properties_synced",
        accessible=result.accessible,
        created=len(result.created),
        deactivated=len(result.deactivated),
    )
    return result
