"""
Which problems are new, so each one is posted to Telegram once.

A problem is a page sitting in one actionable bucket over consecutive runs. It's new when no
diagnosis in that unbroken streak was posted yet. When the page changes bucket (or recovers),
the streak ends, so the same problem coming back later is posted again.
"""

from collections import defaultdict

from django.utils import timezone

from apps.gsc.analysis.run import PageResult, PropertyResult
from apps.gsc.models import Diagnosis, TelegramPost

B = Diagnosis.Bucket
ACTIONABLE = frozenset({B.SNIPPET, B.STRIKING, B.CANNIBAL, B.MISMATCH})


def new_issues(result: PropertyResult) -> list[PageResult]:
    """Saved, actionable results whose problem hasn't been posted yet."""
    candidates = [r for r in result.results if r.verdict.bucket in ACTIONABLE and r.diagnosis_id]
    if not candidates:
        return []
    current_ids = {r.diagnosis_id for r in candidates}
    history = defaultdict(list)  # page id -> [(bucket, notified_at)], newest first
    for page_id, bucket, notified_at in (
        Diagnosis.objects.filter(page_id__in=[r.stats.page_id for r in candidates])
        .exclude(id__in=current_ids)
        .order_by("-evaluated_at", "-id")
        .values_list("page_id", "bucket", "telegram_post__posted_at")
    ):
        history[page_id].append((bucket, notified_at))

    fresh = []
    for r in candidates:
        posted = False
        for bucket, notified_at in history[r.stats.page_id]:
            if bucket != r.verdict.bucket:
                break  # streak ended before any post
            if notified_at:
                posted = True
                break
        if not posted:
            fresh.append(r)
    return fresh


def mark_posted(diagnosis_ids) -> None:
    now = timezone.now()
    TelegramPost.objects.bulk_create(
        [TelegramPost(diagnosis_id=d, posted_at=now) for d in diagnosis_ids], ignore_conflicts=True,
    )
