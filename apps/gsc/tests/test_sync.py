from django.test import TestCase

from apps.gsc.models import GscProperty
from apps.gsc.services import sync as sync_service
from apps.gsc.services.sync import PermissionLevel


class FakeService:
    """Stand-in for the Search Console client: service.sites().list().execute()."""

    def __init__(self, entries):
        self._entries = entries

    def sites(self):
        return self

    def list(self):
        return self

    def execute(self):
        return {"siteEntry": self._entries}


def entry(site_url, permission=PermissionLevel.OWNER):
    return {"siteUrl": site_url, "permissionLevel": str(permission)}


class FetchAccessibleTests(TestCase):
    def test_excludes_unverified(self):
        service = FakeService([
            entry("sc-domain:a.com", PermissionLevel.OWNER),
            entry("sc-domain:b.com", PermissionLevel.FULL),
            entry("sc-domain:c.com", PermissionLevel.RESTRICTED),
            entry("sc-domain:d.com", PermissionLevel.UNVERIFIED),
        ])
        urls = sync_service.fetch_accessible_site_urls(service)
        self.assertEqual(urls, {"sc-domain:a.com", "sc-domain:b.com", "sc-domain:c.com"})


class SyncPropertiesTests(TestCase):
    def test_new_property_created_inactive(self):
        service = FakeService([entry("sc-domain:a.com")])
        result = sync_service.sync_properties(service)

        prop = GscProperty.objects.get(site_url="sc-domain:a.com")
        self.assertFalse(prop.is_active)
        self.assertEqual(result.created, ["sc-domain:a.com"])
        self.assertEqual(result.accessible, 1)

    def test_unverified_not_created(self):
        service = FakeService([entry("sc-domain:d.com", PermissionLevel.UNVERIFIED)])
        sync_service.sync_properties(service)
        self.assertFalse(GscProperty.objects.filter(site_url="sc-domain:d.com").exists())

    def test_missing_property_soft_deleted(self):
        # Previously synced and activated, now gone from GSC.
        GscProperty.objects.create(site_url="sc-domain:gone.com", is_active=True)
        service = FakeService([entry("sc-domain:a.com")])

        result = sync_service.sync_properties(service)

        gone = GscProperty.objects.get(site_url="sc-domain:gone.com")
        self.assertFalse(gone.is_active)
        self.assertIn("sc-domain:gone.com", result.deactivated)

    def test_idempotent(self):
        service = FakeService([entry("sc-domain:a.com")])
        sync_service.sync_properties(service)
        result = sync_service.sync_properties(service)

        self.assertEqual(GscProperty.objects.count(), 1)
        self.assertEqual(result.created, [])

    def test_active_property_still_present_is_untouched(self):
        GscProperty.objects.create(site_url="sc-domain:a.com", is_active=True)
        service = FakeService([entry("sc-domain:a.com")])

        result = sync_service.sync_properties(service)

        self.assertTrue(GscProperty.objects.get(site_url="sc-domain:a.com").is_active)
        self.assertEqual(result.deactivated, [])
