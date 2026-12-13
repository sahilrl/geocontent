"""
Run the analysis steps across properties: page classification and surge flags, each optionally
posting what's new to Telegram. Moved out of the gsc_classify / gsc_surges commands unchanged.

A Telegram failure is a Failure of the step, but what was saved stays saved: unposted diagnoses
and flags are still "new" on the next run and go out then.
"""

from datetime import date

import structlog
from django.conf import settings

from apps.gsc.analysis.run import CoverageError, PropertyResult, classify_property, default_window, save_diagnoses
from apps.gsc.analysis.surge_run import detect_property, save_flags
from apps.gsc.ingest.base import FINAL_LAG_DAYS, gsc_today
from apps.gsc.models import GscProperty
from apps.gsc.notify.ledger import mark_posted, new_issues
from apps.gsc.notify.surges import post_flags
from apps.gsc.notify.telegram import TelegramError, post_issues
from apps.gsc.services.results import StepResult, for_each_property

log = structlog.get_logger(__name__)


def run_classify(props, *, days: int = 90, allow_gaps: bool = False, dry_run: bool = False,
                 notify: bool = False, today: date | None = None) -> StepResult:
    """Diagnose each property's pages over `days` ending FINAL_LAG_DAYS ago.

    details: one PropertyResult per classified property, for printing.
    counts: diagnoses saved, issues posted, Telegram messages sent.
    """
    today = today or gsc_today()
    start, end = default_window(days, today, FINAL_LAG_DAYS)

    def one(prop: GscProperty, result: StepResult) -> None:
        try:
            classified = classify_property(prop, start, end, today, allow_gaps=allow_gaps)
        except CoverageError as exc:
            log.error("gsc_classify_incomplete_data", property=prop.site_url, error=str(exc))
            result.fail(prop, f"{exc}; run gsc_ingest or pass --allow-gaps.")
            return

        if not dry_run:
            saved = save_diagnoses(classified)
            log.info("gsc_classify_saved", property=prop.site_url, diagnoses=saved)
            result.add("diagnoses", saved)
        result.details.append(classified)

        if notify:
            _notify_issues(classified, result)

    return for_each_property("gsc_classify", props, one)


def _notify_issues(classified: PropertyResult, result: StepResult) -> None:
    prop = classified.prop
    issues = new_issues(classified)
    if not issues:
        log.info("gsc_classify_nothing_new", property=prop.site_url)
        return
    try:
        sent = post_issues(classified, issues, settings.TELEGRAM_BOT_TOKEN, settings.TELEGRAM_CHAT_ID,
                           on_sent=mark_posted)
    except TelegramError as exc:  # diagnoses are saved; unposted issues stay new for next run
        log.error("gsc_classify_notify_failed", property=prop.site_url, error=str(exc))
        result.fail(prop, exc)
        return
    log.info("gsc_classify_notified", property=prop.site_url, issues=len(issues), messages=sent)
    result.add("issues_posted", len(issues))
    result.add("messages", sent)


def run_surges(props, *, dry_run: bool = False, notify: bool = False,
               today: date | None = None) -> StepResult:
    """Flag suspicious surges per property; save them unless dry_run; post new ones if notify.

    details: (property, [Found]) per property, for printing.
    counts: flags found, Telegram messages sent.
    """
    today = today or gsc_today()

    def one(prop: GscProperty, result: StepResult) -> None:
        found = detect_property(prop, today)
        if not dry_run:
            save_flags(prop, found)
        log.info("gsc_surges", property=prop.site_url, flags=len(found))
        result.add("flags", len(found))
        result.details.append((prop, found))

        if notify:
            try:
                sent = post_flags(prop, settings.TELEGRAM_BOT_TOKEN, settings.TELEGRAM_CHAT_ID)
            except TelegramError as exc:  # flags are saved; unposted ones go out next run
                log.error("gsc_surges_notify_failed", property=prop.site_url, error=str(exc))
                result.fail(prop, exc)
                return
            log.info("gsc_surges_notified", property=prop.site_url, messages=sent)
            result.add("messages", sent)

    return for_each_property("gsc_surges", props, one)
