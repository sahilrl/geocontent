"""
The daily job in one process: ingest → hourly ingest → classify → surge flags, then one Telegram
alert if anything failed.

Every step runs even when an earlier one failed: classify refuses properties with incomplete data
on its own, and one bad property shouldn't block the others' reports. The run lock is held once
for the whole job and the GSC client is built once, so steps never overlap with a manual
gsc_ingest and share one connection.

Without the alert a failed run is silent: Telegram only hears about new problems, so "the job
broke" looks the same as "nothing new". The alert makes the difference visible.
"""

from collections.abc import Callable
from dataclasses import dataclass, field
from html import escape

import structlog
from django.conf import settings

from apps.gsc.ingest import REPORTS
from apps.gsc.ingest.base import ingest_lock
from apps.gsc.notify.telegram import TelegramError, send_message
from apps.gsc.services.cred import get_service
from apps.gsc.services.diagnose import run_classify, run_surges
from apps.gsc.services.ingest import run_hourly, run_ingest
from apps.gsc.services.results import Failure, StepResult, active_properties, telegram_configured

log = structlog.get_logger(__name__)

ALL_PROPERTIES = "all properties"  # Failure.site_url when a whole step failed before any property
ALERT_MAX_FAILURES = 10            # listed in the alert; the rest are counted
ALERT_MAX_ERROR = 200              # characters of each error shown


@dataclass
class DailyReport:
    steps: list[StepResult] = field(default_factory=list)
    alert_sent: bool = False

    @property
    def failures(self) -> list[tuple[str, Failure]]:
        return [(s.step, f) for s in self.steps for f in s.failures]

    @property
    def ok(self) -> bool:
        return not self.failures


def run_daily() -> DailyReport | None:
    """Run the four steps once. None if another run holds the lock (that's not a failure).

    If the job crashes outright (e.g. the database is down), an alert is still attempted (it
    needs no database) and the error is re-raised so systemd records the failure.
    """
    try:
        with ingest_lock() as acquired:
            if not acquired:
                log.info("gsc_daily_skipped_locked")
                return None
            report = DailyReport(_run_steps())
    except Exception as exc:
        log.error("gsc_daily_crashed", error=str(exc), exc_info=True)
        send_alert(format_crash(exc))
        raise

    for step, failure in report.failures:
        log.error("gsc_daily_failure", step=step, failure=str(failure))
    if not report.ok:
        report.alert_sent = send_alert(format_alert(report))
    log.info("gsc_daily_done", failures=len(report.failures), alert_sent=report.alert_sent,
             **{s.step: s.counts for s in report.steps})
    return report


def _run_steps() -> list[StepResult]:
    notify = telegram_configured()
    props = active_properties
    reports = [REPORTS[name]() for name in sorted(REPORTS)]
    steps: list[tuple[str, Callable[[], StepResult]]] = [
        ("gsc_ingest", lambda: run_ingest(get_service(), props(), reports)),
        ("gsc_ingest_hourly", lambda: run_hourly(get_service(), props())),
        ("gsc_classify", lambda: run_classify(props(), notify=notify)),
        ("gsc_surges", lambda: run_surges(props(), notify=notify)),
    ]
    results = [_guarded(name, fn) for name, fn in steps]
    if not notify:
        # Nothing could be posted, so the job didn't do its job, even if every step ran.
        results.append(StepResult("telegram", [Failure(
            ALL_PROPERTIES, "TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID not set; nothing was posted")]))
    return results


def _guarded(step: str, fn: Callable[[], StepResult]) -> StepResult:
    """Run a step; an exception that escapes it (bad credentials, ...) fails the step, not the job."""
    try:
        return fn()
    except Exception as exc:
        log.error("gsc_daily_step_failed", step=step, error=str(exc), exc_info=True)
        return StepResult(step, [Failure(ALL_PROPERTIES, f"{type(exc).__name__}: {exc}")])


def _short(text: str) -> str:
    return text if len(text) <= ALERT_MAX_ERROR else text[: ALERT_MAX_ERROR - 1] + "…"


def format_alert(report: DailyReport) -> str:
    failures = report.failures
    n = len(failures)
    lines = [f"⚠️ <b>Daily job: {n} failure{'s' if n != 1 else ''}</b>"]
    for step, f in failures[:ALERT_MAX_FAILURES]:
        lines.append(f"• {escape(step)} · {escape(_short(str(f)))}")
    if n > ALERT_MAX_FAILURES:
        lines.append(f"… and {n - ALERT_MAX_FAILURES} more")
    ran = ", ".join(f"{s.step} {'ok' if s.ok else 'failed'}" for s in report.steps)
    lines.append(f"<i>{escape(ran)}. Details: journalctl -u geocontent-daily</i>")
    return "\n".join(lines)


def format_crash(exc: Exception) -> str:
    return (f"🛑 <b>Daily job crashed</b>\n{escape(_short(f'{type(exc).__name__}: {exc}'))}\n"
            f"<i>Nothing after the crash ran. Details: journalctl -u geocontent-daily</i>")


def send_alert(text: str) -> bool:
    """Post the alert; never raises, so it can't hide the failure it reports."""
    if not telegram_configured():
        log.warning("gsc_daily_alert_skipped", reason="Telegram not configured")
        return False
    token = settings.TELEGRAM_BOT_TOKEN
    try:
        send_message(token, settings.TELEGRAM_CHAT_ID, text.replace(token, "<token>"))
    except TelegramError as exc:
        log.error("gsc_daily_alert_failed", error=str(exc))
        return False
    except Exception as exc:  # anything else must not mask the original failure either
        log.error("gsc_daily_alert_failed", error=type(exc).__name__)
        return False
    return True
