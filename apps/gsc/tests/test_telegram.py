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
from apps.gsc.models import Diagnosis, GscProperty, IngestionLog, Page, PageTotalRow, TelegramPost
from apps.gsc.notify.telegram import (
    TelegramError, format_report, post_issues, send_message, split_messages,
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
                      Verdict(bucket, reason, related_page_id=related), gain, diagnosis_id=100 + page_id)


def report_text(rows, issues=None):
    return "\n\n".join(text for text, _ in format_report(result(rows), rows if issues is None else issues))


class FormatTests(SimpleTestCase):
    def test_report_lists_new_issues_with_fix(self):
        rows = [row(1, "/a/", B.SNIPPET, "CTR 2% vs 8%", gain=40), row(3, "/c/", B.CANNIBAL, related=1),
                row(4, "/d/<x>", B.STRIKING, gain=5)]
        text = report_text(rows)
        self.assertIn("<b>sc-domain:x.com</b>", text)
        self.assertIn("USA", text)
        self.assertIn("3 new issues", text)
        self.assertIn("CTR 2% vs 8%", text)
        self.assertIn("~40 clicks more if fixed", text)
        self.assertIn("Rewrite the title and meta description", text)
        self.assertIn("merge this one into https://x.com/a/", text)  # related page resolved
        self.assertIn("/d/&lt;x&gt;", text)  # HTML escaped
        self.assertLess(text.index("Snippet"), text.index("Striking"))

    def test_gain_under_one_click_not_shown(self):
        text = report_text([row(1, "/a/", B.STRIKING, gain=0.4), row(2, "/b/", B.STRIKING, gain=1.2)])
        self.assertNotIn("~0", text)
        self.assertIn("~1 click more if fixed", text)

    def test_only_issues_passed_are_listed(self):
        rows = [row(1, "/a/", B.SNIPPET), row(2, "/b/", B.SNIPPET)]
        text = report_text(rows, issues=[rows[1]])
        self.assertIn("/b/", text)
        self.assertNotIn("/a/", text)
        self.assertIn("1 new issue\n", text + "\n")

    def test_nothing_new_means_no_message(self):
        self.assertEqual(format_report(result([row(1, "/a/", B.SNIPPET)]), []), [])

    def test_biggest_gain_first(self):
        rows = [row(i, f"/p{i}/", B.STRIKING, gain=i) for i in range(1, 4)]
        text = report_text(rows)
        self.assertLess(text.index("/p3/"), text.index("/p1/"))

    def test_split_keeps_blocks_whole_and_tracks_ids(self):
        blocks = [("x" * 30, ()), ("y" * 30, (1,)), ("z" * 30, (2,))]
        msgs = split_messages(blocks, max_len=70)
        self.assertEqual(msgs, [("x" * 30 + "\n\n" + "y" * 30, (1,)), ("z" * 30, (2,))])
        self.assertTrue(all(len(m) <= 70 for m, _ in split_messages([("a" * 200, ())], max_len=70)))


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

    def test_marks_each_delivered_message(self):
        rows = [row(i, f"/{'p' * 900}{i}/", B.STRIKING, gain=1) for i in range(10)]
        marked = []
        sent = post_issues(result(rows), rows, TOKEN, "42", on_sent=marked.extend, session=FakeSession())
        self.assertGreater(sent, 1)
        self.assertEqual(sorted(marked), [100 + i for i in range(10)])

    def test_failure_leaves_undelivered_unmarked(self):
        class FailSecond(FakeSession):
            def post(self, url, json, timeout):
                if self.calls:
                    self.exc = requests.Timeout()
                return super().post(url, json, timeout)

        rows = [row(i, f"/{'p' * 900}{i}/", B.STRIKING, gain=1) for i in range(10)]
        marked = []
        with self.assertRaises(TelegramError):
            post_issues(result(rows), rows, TOKEN, "42", on_sent=marked.extend, session=FailSecond())
        self.assertTrue(0 < len(marked) < 10)


@override_settings(TELEGRAM_BOT_TOKEN=TOKEN, TELEGRAM_CHAT_ID="42")
class NotifyCommandTests(TestCase):
    def setUp(self):
        end = gsc_today() - timedelta(days=FINAL_LAG_DAYS)
        self.prop = GscProperty.objects.create(site_url="sc-domain:x.com", is_active=True,
                                               earliest_available_date=end)
        IngestionLog.objects.create(property=self.prop, data_date=end, report="page_totals", status="success")
        IngestionLog.objects.create(property=self.prop, data_date=end, report="queries", status="success")
        page = Page.objects.create(property=self.prop, url="https://x.com/a/")
        PageTotalRow.objects.create(page=page, data_date=end, clicks=1, impressions=500, position=20.0,
                                    fetched_at=timezone.now())

    def classify(self, **opts):
        call_command("gsc_classify", days=1, stdout=StringIO(), stderr=StringIO(), **opts)

    def test_new_issue_posted_once(self):
        with mock.patch("apps.gsc.notify.telegram.send_message") as send:
            self.classify(notify=True)
            self.classify(notify=True)
        send.assert_called_once()  # second run: same problem, nothing posted
        self.assertEqual(send.call_args.args[:2], (TOKEN, "42"))
        self.assertIn("https://x.com/a/", send.call_args.args[2])
        self.assertEqual(Diagnosis.objects.count(), 2)
        self.assertEqual(TelegramPost.objects.count(), 1)

    def test_nothing_actionable_sends_nothing(self):
        PageTotalRow.objects.update(position=2.0, clicks=100)  # healthy
        with mock.patch("apps.gsc.notify.telegram.send_message") as send:
            self.classify(notify=True)
        send.assert_not_called()

    def test_no_post_without_flag(self):
        with mock.patch("apps.gsc.notify.telegram.send_message") as send:
            self.classify()
        send.assert_not_called()

    def test_send_failure_keeps_diagnoses_retries_next_run(self):
        with mock.patch("apps.gsc.notify.telegram.send_message",
                        side_effect=TelegramError("could not reach Telegram (ConnectionError)")):
            with self.assertRaisesMessage(CommandError, "1 failure"):
                self.classify(notify=True)
        self.assertEqual(Diagnosis.objects.count(), 1)
        self.assertEqual(TelegramPost.objects.count(), 0)

        with mock.patch("apps.gsc.notify.telegram.send_message") as send:
            self.classify(notify=True)
        send.assert_called_once()  # still new, so posted now

    def test_notify_with_dry_run_refused(self):
        with self.assertRaisesMessage(CommandError, "--dry-run"):
            self.classify(notify=True, dry_run=True)

    @override_settings(TELEGRAM_BOT_TOKEN="")
    def test_notify_without_settings_refused_up_front(self):
        with self.assertRaisesMessage(CommandError, "TELEGRAM_BOT_TOKEN"):
            self.classify(notify=True)
        self.assertEqual(Diagnosis.objects.count(), 0)
