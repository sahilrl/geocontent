from contextlib import contextmanager
from io import StringIO
from unittest import mock

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase, override_settings

from apps.gsc.notify.telegram import TelegramError
from apps.gsc.services.pipeline import (
    ALERT_MAX_FAILURES, DailyReport, format_alert, run_daily,
)
from apps.gsc.services.results import Failure, StepResult

P = "apps.gsc.services.pipeline"
STEPS = ("run_ingest", "run_hourly", "run_classify", "run_surges")
TOKEN = "123:SECRET"


def ok(step, **counts):
    return StepResult(step, counts=counts)


def failed(step, error="boom", site="sc-domain:x.com"):
    return StepResult(step, [Failure(site, error)])


@contextmanager
def lock(acquired):
    yield acquired


@override_settings(TELEGRAM_BOT_TOKEN=TOKEN, TELEGRAM_CHAT_ID="42")
class RunDailyTests(TestCase):
    def run_with(self, send_effect=None, **step_results):
        """Run the pipeline with each step mocked; step_results maps run_* name -> StepResult or exception."""
        names = {"run_ingest": "gsc_ingest", "run_hourly": "gsc_ingest_hourly",
                 "run_classify": "gsc_classify", "run_surges": "gsc_surges"}
        patches = [mock.patch(f"{P}.get_service")]
        self.mocks = {}
        for fn in STEPS:
            value = step_results.get(fn, ok(names[fn]))
            kw = {"side_effect": value} if isinstance(value, Exception) else {"return_value": value}
            patches.append(mock.patch(f"{P}.{fn}", **kw))
        self.send = mock.MagicMock(side_effect=send_effect)
        patches.append(mock.patch(f"{P}.send_message", self.send))
        for p in patches:
            m = p.start()
            self.addCleanup(p.stop)
            if p.attribute in STEPS:
                self.mocks[p.attribute] = m
        return run_daily()

    def test_all_ok_sends_no_alert(self):
        report = self.run_with()
        self.assertTrue(report.ok)
        self.assertEqual([s.step for s in report.steps],
                         ["gsc_ingest", "gsc_ingest_hourly", "gsc_classify", "gsc_surges"])
        self.send.assert_not_called()
        self.assertTrue(self.mocks["run_classify"].call_args.kwargs["notify"])

    def test_one_failure_runs_every_step_and_alerts_once(self):
        report = self.run_with(run_ingest=failed("gsc_ingest", "HttpError 500"))
        for fn in STEPS:
            self.mocks[fn].assert_called_once()
        self.send.assert_called_once()
        token, chat, text = self.send.call_args.args
        self.assertEqual((token, chat), (TOKEN, "42"))
        self.assertIn("1 failure", text)
        self.assertIn("gsc_ingest · sc-domain:x.com: HttpError 500", text)
        self.assertTrue(report.alert_sent)
        self.assertFalse(report.ok)

    def test_step_that_raises_fails_only_that_step(self):
        report = self.run_with(run_hourly=RuntimeError("bad key"))
        self.mocks["run_classify"].assert_called_once()
        self.mocks["run_surges"].assert_called_once()
        (step, failure), = report.failures
        self.assertEqual((step, failure.site_url, failure.error),
                         ("gsc_ingest_hourly", "all properties", "RuntimeError: bad key"))
        self.send.assert_called_once()

    def test_alert_failure_does_not_hide_the_failure(self):
        report = self.run_with(send_effect=TelegramError("down"), run_surges=failed("gsc_surges"))
        self.send.assert_called_once()
        self.assertFalse(report.ok)
        self.assertFalse(report.alert_sent)

    def test_lock_held_runs_nothing(self):
        with mock.patch(f"{P}.ingest_lock", return_value=lock(False)):
            self.assertIsNone(self.run_with())
        for fn in STEPS:
            self.mocks[fn].assert_not_called()
        self.send.assert_not_called()

    def test_crash_alerts_and_reraises(self):
        with mock.patch(f"{P}.ingest_lock", side_effect=RuntimeError("db down")):
            with self.assertRaisesMessage(RuntimeError, "db down"):
                self.run_with()
        self.assertIn("crashed", self.send.call_args.args[2])

    @override_settings(TELEGRAM_BOT_TOKEN="", TELEGRAM_CHAT_ID="")
    def test_without_telegram_runs_but_fails(self):
        report = self.run_with()
        self.assertFalse(self.mocks["run_classify"].call_args.kwargs["notify"])
        self.assertEqual([s for s, _ in report.failures], ["telegram"])
        self.send.assert_not_called()


class FormatAlertTests(TestCase):
    def test_escapes_caps_and_summarizes(self):
        many = StepResult("gsc_ingest", [Failure(f"sc-domain:{i}.com", "<HttpError 500>") for i in range(13)])
        text = format_alert(DailyReport([many, ok("gsc_classify")]))
        self.assertIn("13 failures", text)
        self.assertIn("&lt;HttpError 500&gt;", text)
        self.assertNotIn("<HttpError", text)
        self.assertEqual(text.count("• "), ALERT_MAX_FAILURES)
        self.assertIn("and 3 more", text)
        self.assertIn("gsc_ingest failed, gsc_classify ok", text)

    def test_long_errors_cut(self):
        text = format_alert(DailyReport([failed("gsc_surges", "x" * 1000)]))
        self.assertLess(len(text), 500)

    @override_settings(TELEGRAM_BOT_TOKEN=TOKEN, TELEGRAM_CHAT_ID="42")
    def test_token_never_sent(self):
        with mock.patch(f"{P}.send_message") as send, mock.patch(f"{P}.get_service"), \
                mock.patch(f"{P}.run_ingest", return_value=failed("gsc_ingest", f"url .../bot{TOKEN}/x")), \
                mock.patch(f"{P}.run_hourly", return_value=ok("gsc_ingest_hourly")), \
                mock.patch(f"{P}.run_classify", return_value=ok("gsc_classify")), \
                mock.patch(f"{P}.run_surges", return_value=ok("gsc_surges")):
            run_daily()
        self.assertNotIn(TOKEN, send.call_args.args[2])


@override_settings(TELEGRAM_BOT_TOKEN=TOKEN, TELEGRAM_CHAT_ID="42")
class GscDailyCommandTests(TestCase):
    def call(self, report):
        out, err = StringIO(), StringIO()
        with mock.patch("apps.gsc.management.commands.gsc_daily.run_daily", return_value=report):
            call_command("gsc_daily", stdout=out, stderr=err)
        return out.getvalue(), err.getvalue()

    def test_success_prints_steps(self):
        out, _ = self.call(DailyReport([ok("gsc_ingest", days=2, rows=1500)]))
        self.assertIn("gsc_ingest: ok · days 2 · rows 1,500", out)

    def test_failure_exits_non_zero(self):
        with self.assertRaisesMessage(CommandError, "1 failure(s); alert sent"):
            self.call(DailyReport([failed("gsc_surges")], alert_sent=True))

    def test_locked_exits_zero(self):
        out, _ = self.call(None)
        self.assertIn("Another run is active", out)
