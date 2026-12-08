from datetime import date, datetime, timedelta
from io import StringIO
from unittest import mock

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase, override_settings
from django.utils import timezone

from apps.gsc.ingest.base import GSC_TZ, gsc_today
from apps.gsc.models import GscProperty, HourlyRow, Page, SurgeFlag
from apps.gsc.notify.surges import format_flags
from apps.gsc.notify.telegram import TelegramError

SEND = "apps.gsc.notify.surges.send_message"


@override_settings(TELEGRAM_BOT_TOKEN="123:SECRET", TELEGRAM_CHAT_ID="42")
class SurgeNotifyTests(TestCase):
    def setUp(self):
        self.today = gsc_today()
        self.prop = GscProperty.objects.create(site_url="sc-domain:x.com", is_active=True)
        d = self.today - timedelta(days=2)
        HourlyRow.objects.create(property=self.prop, clicks=14, impressions=15, fetched_at=timezone.now(),
                                 hour=datetime(d.year, d.month, d.day, 3, tzinfo=GSC_TZ))

    def run_cmd(self, **opts):
        call_command("gsc_surges", stdout=StringIO(), stderr=StringIO(), **opts)

    def test_new_flags_posted_once(self):
        with mock.patch(SEND) as send:
            self.run_cmd(notify=True)
            self.run_cmd(notify=True)
        send.assert_called_once()
        text = send.call_args.args[2]
        self.assertIn("1 suspicious surge", text)
        self.assertIn("whole site", text)
        self.assertIn("14 clicks in the hour from 03:00", text)
        self.assertTrue(SurgeFlag.objects.get().notified_at)

    def test_nothing_new_sends_nothing(self):
        HourlyRow.objects.all().delete()
        with mock.patch(SEND) as send:
            self.run_cmd(notify=True)
        send.assert_not_called()

    def test_send_failure_retried_next_run(self):
        with mock.patch(SEND, side_effect=TelegramError("could not reach Telegram (Timeout)")):
            with self.assertRaisesMessage(CommandError, "1 failure"):
                self.run_cmd(notify=True)
        self.assertIsNone(SurgeFlag.objects.get().notified_at)
        with mock.patch(SEND) as send:
            self.run_cmd(notify=True)
        send.assert_called_once()

    def test_no_post_without_flag(self):
        with mock.patch(SEND) as send:
            self.run_cmd()
        send.assert_not_called()
        self.assertEqual(SurgeFlag.objects.count(), 1)

    def test_notify_with_dry_run_refused(self):
        with self.assertRaisesMessage(CommandError, "--dry-run"):
            self.run_cmd(notify=True, dry_run=True)

    def test_page_flag_shows_url_escaped(self):
        page = Page.objects.create(property=self.prop, url="https://x.com/a/?q=<b>")
        flag = SurgeFlag.objects.create(property=self.prop, page=page, key="k", kind="day", metric="clicks",
                                        first_date=date(2026, 12, 1), last_date=date(2026, 12, 1),
                                        value=20, baseline=2.0)
        text = "\n".join(t for t, _ in format_flags(self.prop, [flag]))
        self.assertIn("https://x.com/a/?q=&lt;b&gt;", text)
        self.assertIn("20 clicks on 2026-12-01, vs about 2.0 on a normal day", text)
