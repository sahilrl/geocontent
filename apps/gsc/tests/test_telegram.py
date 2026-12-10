from datetime import date, timedelta
from io import StringIO
from unittest import mock

import requests
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import SimpleTestCase, TestCase, override_settings
from django.utils import timezone

from apps.gsc.analysis.rules import PageStats, Thresholds, Verdict
from apps.gsc.analysis.run import PageResult, PropertyResult, Settings
from apps.gsc.ingest.base import FINAL_LAG_DAYS, gsc_today
from apps.gsc.models import Diagnosis, GscProperty, IngestionLog, Page, PageDailyRow
from apps.gsc.notify.telegram import (
    TelegramError, format_report, post_report, send_message, split_messages,
)

B = Diagnosis.Bucket
TOKEN = "123:SECRET"


class FakeSession:
    def __init__(self, body=None, exc=None):
        self.body = body if body is not None else {"ok": True}
        self.exc = exc
        self.calls = []

    def post(self, url, json, timeout):
        self.calls.append((url, json))
        if self.exc:
            raise self.exc
        resp = mock.Mock(status_code=200)
        resp.json.return_value = self.body
        return resp


def result(rows):
    prop = GscProperty(site_url="sc-domain:x.com")
    return PropertyResult(prop, date(2026, 9, 1), date(2026, 11, 29), Settings(Thresholds(), ("usa",)),
                          results=rows)


def row(page_id, path, bucket, reason="r", gain=None, related=None, impressions=1000):
    return PageResult(PageStats(page_id, f"https://x.com{path}", impressions=impressions),
                      Verdict(bucket, reason, related_page_id=related), gain)


class FormatTests(SimpleTestCase):
    def test_report_lists_actionable_pages_with_fix(self):
        rows = [row(1, "/a/", B.SNIPPET, "CTR 2% vs 8%", gain=40), row(2, "/b/", B.HEALTHY),
                row(3, "/c/", B.CANNIBAL, related=1), row(4, "/d/<x>", B.STRIKING, gain=5)]
        text = "\n\n".join(format_report(result(rows)))
        self.assertIn("<b>sc-domain:x.com</b>", text)
        self.assertIn("USA", text)
        self.assertIn("CTR 2% vs 8%", text)
        self.assertIn("~40 more clicks if fixed", text)
        self.assertIn("Rewrite the title and meta description", text)
        self.assertIn("merge this one into https://x.com/a/", text)  # related page resolved
        self.assertIn("/d/&lt;x&gt;", text)  # HTML escaped
        self.assertNotIn("https://x.com/b/", text)  # healthy pages aren't listed
        self.assertLess(text.index("Snippet"), text.index("Striking"))

    def test_top_limits_pages_per_bucket(self):
        rows = [row(i, f"/p{i}/", B.STRIKING, gain=i) for i in range(1, 9)]
        text = "\n\n".join(format_report(result(rows), top=3))
        self.assertIn("(top 3 of 8)", text)
        self.assertIn("/p8/", text)  # biggest gain first
        self.assertNotIn("/p5/", text)

    def test_nothing_to_fix(self):
        self.assertIn("Nothing to fix", format_report(result([row(1, "/a/", B.HEALTHY)]))[-1])

    def test_split_keeps_blocks_whole_and_under_limit(self):
        blocks = ["x" * 30, "y" * 30, "z" * 30]
        msgs = split_messages(blocks, max_len=70)
        self.assertEqual(msgs, ["x" * 30 + "\n\n" + "y" * 30, "z" * 30])
        self.assertTrue(all(len(m) <= 70 for m in split_messages(["a" * 200], max_len=70)))


class SendTests(SimpleTestCase):
    def test_posts_html_message(self):
        s = FakeSession()
        send_message(TOKEN, "42", "<b>hi</b>", session=s)
        url, payload = s.calls[0]
        self.assertEqual(url, f"https://api.telegram.org/bot{TOKEN}/sendMessage")
        self.assertEqual((payload["chat_id"], payload["parse_mode"]), ("42", "HTML"))

    def test_api_refusal_raises(self):
        with self.assertRaisesMessage(TelegramError, "chat not found"):
            send_message(TOKEN, "42", "x", session=FakeSession({"ok": False, "description": "chat not found"}))

    def test_network_error_hides_token(self):
        exc = requests.ConnectionError(f"failed for https://api.telegram.org/bot{TOKEN}/sendMessage")
        with self.assertRaises(TelegramError) as ctx:
            send_message(TOKEN, "42", "x", session=FakeSession(exc=exc))
        self.assertNotIn("SECRET", str(ctx.exception))
        self.assertIsNone(ctx.exception.__cause__)

    def test_post_report_sends_every_message(self):
        s = FakeSession()
        rows = [row(i, f"/{'p' * 900}{i}/", B.STRIKING, gain=1) for i in range(10)]
        sent = post_report(result(rows), TOKEN, "42", top=10, session=s)
        self.assertGreater(sent, 1)
        self.assertEqual(len(s.calls), sent)


@override_settings(TELEGRAM_BOT_TOKEN=TOKEN, TELEGRAM_CHAT_ID="42")
class NotifyCommandTests(TestCase):
    def setUp(self):
        end = gsc_today() - timedelta(days=FINAL_LAG_DAYS)
        self.prop = GscProperty.objects.create(site_url="sc-domain:x.com", is_active=True,
                                               earliest_available_date=end)
        IngestionLog.objects.create(property=self.prop, data_date=end, report="pages", status="success")
        IngestionLog.objects.create(property=self.prop, data_date=end, report="queries", status="success")
        page = Page.objects.create(property=self.prop, url="https://x.com/a/")
        PageDailyRow.objects.create(page=page, data_date=end, country="usa", device="DESKTOP",
                                    clicks=1, impressions=500, position=20.0, fetched_at=timezone.now())

    def classify(self, **opts):
        call_command("gsc_classify", days=1, stdout=StringIO(), stderr=StringIO(), **opts)

    def test_notify_posts_after_saving(self):
        with mock.patch("apps.gsc.management.commands.gsc_classify.post_report", return_value=1) as post:
            self.classify(notify=True)
        post.assert_called_once()
        self.assertEqual(post.call_args.args[1:], (TOKEN, "42"))
        self.assertEqual(Diagnosis.objects.count(), 1)

    def test_no_post_without_flag(self):
        with mock.patch("apps.gsc.management.commands.gsc_classify.post_report") as post:
            self.classify()
        post.assert_not_called()

    def test_send_failure_keeps_diagnoses_and_exits_nonzero(self):
        with mock.patch("apps.gsc.management.commands.gsc_classify.post_report",
                        side_effect=TelegramError("could not reach Telegram (ConnectionError)")):
            with self.assertRaisesMessage(CommandError, "1 failure"):
                self.classify(notify=True)
        self.assertEqual(Diagnosis.objects.count(), 1)

    @override_settings(TELEGRAM_BOT_TOKEN="")
    def test_notify_without_settings_refused_up_front(self):
        with self.assertRaisesMessage(CommandError, "TELEGRAM_BOT_TOKEN"):
            self.classify(notify=True)
        self.assertEqual(Diagnosis.objects.count(), 0)
