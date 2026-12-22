from datetime import date

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from apps.gsc.models import Diagnosis, GscProperty, Page


class AdminPagesTests(TestCase):
    def setUp(self):
        user = get_user_model().objects.create_superuser("admin", "a@example.com", "pw")
        self.client.force_login(user)
        prop = GscProperty.objects.create(site_url="sc-domain:x.com")
        self.page = Page.objects.create(property=prop, url="https://x.com/a/")
        Diagnosis.objects.create(page=self.page, window_start=date(2026, 9, 1), window_end=date(2026, 11, 29),
                                 bucket="snippet", impressions=1000, clicks=20, position=3.2,
                                 expected_ctr=0.1, reason="r")

    def test_lists_render(self):
        for name in ("admin:gsc_page_changelist", "admin:gsc_diagnosis_changelist",
                     "admin:gsc_surgeflag_changelist"):
            resp = self.client.get(reverse(name))
            self.assertEqual(resp.status_code, 200, name)
        self.assertContains(self.client.get(reverse("admin:gsc_diagnosis_changelist")), "10.0%")

    def test_page_lock_editable(self):
        url = reverse("admin:gsc_page_change", args=[self.page.id])
        self.assertEqual(self.client.get(url).status_code, 200)
        resp = self.client.post(url, {"excluded": "", "locked_until": "2027-02-01", "content_path": "",
                                      "kind": "", "published_at": ""})
        self.assertEqual(resp.status_code, 302)
        self.page.refresh_from_db()
        self.assertEqual(self.page.locked_until, date(2027, 2, 1))
