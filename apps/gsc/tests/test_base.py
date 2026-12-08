from contextlib import contextmanager
from io import StringIO
from unittest import mock, skipUnless

from django.core.management import call_command
from django.db import connection, connections
from django.test import TestCase, TransactionTestCase

from apps.gsc.ingest.base import _LOCK_KEY, ingest_lock, upsert_pages
from apps.gsc.models import GscProperty, Page
from apps.gsc.models.base import md5


class UpsertPagesTests(TestCase):
    def setUp(self):
        self.prop = GscProperty.objects.create(site_url="sc-domain:x.com", is_active=True)

    def test_creates_missing_and_reuses_existing(self):
        existing = Page.objects.create(property=self.prop, url="https://x.com/a")
        ids = upsert_pages(self.prop, {"https://x.com/a", "https://x.com/b"})

        self.assertEqual(ids["https://x.com/a"], existing.id)
        new = Page.objects.get(url="https://x.com/b")
        self.assertEqual(ids["https://x.com/b"], new.id)
        self.assertEqual(new.url_hash, md5("https://x.com/b"))

    def test_row_missing_after_insert_raises_with_url(self):
        # Simulate ignore_conflicts skipping the insert for a reason other than "already exists".
        with mock.patch.object(Page.objects, "bulk_create", return_value=[]):
            with self.assertRaisesMessage(RuntimeError, "https://x.com/lost"):
                upsert_pages(self.prop, {"https://x.com/lost"})


class RunLockTests(TestCase):
    def test_second_run_exits_without_ingesting(self):
        @contextmanager
        def held():
            yield False

        out = StringIO()
        with mock.patch("apps.gsc.management.commands.gsc_ingest.ingest_lock", held), \
                mock.patch("apps.gsc.management.commands.gsc_ingest.get_service") as get_service:
            call_command("gsc_ingest", stdout=out)  # no CommandError: a skipped run is not a failure

        self.assertIn("Another gsc_ingest run is active", out.getvalue())
        get_service.assert_not_called()


@skipUnless(connection.vendor == "postgresql", "advisory locks are Postgres-only")
class PostgresIngestLockTests(TransactionTestCase):
    """Exercises the real pg_advisory_lock; a second connection stands in for another run."""

    def setUp(self):
        self.other = connections.create_connection("default")

    def tearDown(self):
        self.other.close()

    def _other_try_lock(self) -> bool:
        with self.other.cursor() as cur:
            cur.execute("SELECT pg_try_advisory_lock(%s)", [_LOCK_KEY])
            got = cur.fetchone()[0]
            if got:
                cur.execute("SELECT pg_advisory_unlock(%s)", [_LOCK_KEY])
        return got

    def test_lock_excludes_other_sessions_and_is_released(self):
        with ingest_lock() as acquired:
            self.assertTrue(acquired)
            self.assertFalse(self._other_try_lock())
        self.assertTrue(self._other_try_lock())

    def test_not_acquired_when_another_session_holds_it(self):
        with self.other.cursor() as cur:
            cur.execute("SELECT pg_advisory_lock(%s)", [_LOCK_KEY])
        try:
            with ingest_lock() as acquired:
                self.assertFalse(acquired)
        finally:
            with self.other.cursor() as cur:
                cur.execute("SELECT pg_advisory_unlock(%s)", [_LOCK_KEY])
