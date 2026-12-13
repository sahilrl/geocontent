"""
Shared pieces for the pipeline services: what a step returns, which properties it runs on, and
the per-property loop that keeps one property's error from stopping the others.

Services follow the same rules as sync.py: they return results, raise or record errors, and never
print. Printing and exit codes are the management commands' job.
"""

from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import date

import structlog
from django.conf import settings

from apps.gsc.models import GscProperty

log = structlog.get_logger(__name__)


@dataclass(frozen=True)
class Failure:
    """One thing that went wrong: a whole property, or one report day of it."""

    site_url: str
    error: str
    report: str | None = None
    day: date | None = None

    def __str__(self) -> str:
        where = " ".join(str(p) for p in (self.report, self.day) if p)
        return f"{self.site_url}{' · ' + where if where else ''}: {self.error}"


@dataclass
class StepResult:
    """What one pipeline step did across properties.

    counts: step-specific totals (rows stored, diagnoses saved, messages sent, ...).
    warnings: notes for the person running it, e.g. a clamped date range.
    details: per-property results the command prints (PropertyResult, Found lists, ...).
    """

    step: str
    failures: list[Failure] = field(default_factory=list)
    counts: dict[str, int] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    details: list = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.failures

    @property
    def failure_count(self) -> int:
        return len(self.failures)

    def add(self, name: str, n: int = 1) -> None:
        self.counts[name] = self.counts.get(name, 0) + n

    def fail(self, prop: GscProperty, error, report: str | None = None, day: date | None = None) -> None:
        self.failures.append(Failure(prop.site_url, str(error), report, day))


def active_properties(site_url: str | None = None):
    """Active properties, or just the one named by --property."""
    props = GscProperty.objects.filter(is_active=True)
    return props.filter(site_url=site_url) if site_url else props


def telegram_configured() -> bool:
    return bool(settings.TELEGRAM_BOT_TOKEN and settings.TELEGRAM_CHAT_ID)


def for_each_property(step: str, props: Iterable[GscProperty],
                      fn: Callable[[GscProperty, StepResult], None], *, event: str | None = None) -> StepResult:
    """Run fn(prop, result) for each property. An exception becomes that property's Failure.

    fn records its own expected failures with result.fail(); anything it doesn't catch is logged
    as `event` (default `<step>_failed`) and the next property runs.
    """
    result = StepResult(step)
    for prop in props:
        try:
            fn(prop, result)
        except Exception as exc:  # one property's surprise error must not sink the others
            log.error(event or f"{step}_failed", property=prop.site_url, error=str(exc), exc_info=True)
            result.fail(prop, exc)
    return result
