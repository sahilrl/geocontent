"""Post new surge flags to Telegram, each once. Reuses the diagnosis report's sending and splitting."""

from html import escape

import requests
from django.utils import timezone

from apps.gsc.analysis.surge_run import describe_flag
from apps.gsc.models import GscProperty, SurgeFlag
from apps.gsc.notify.telegram import send_message, split_messages


def unposted(prop: GscProperty) -> list[SurgeFlag]:
    return list(SurgeFlag.objects.filter(property=prop, notified_at__isnull=True)
                .select_related("page").order_by("first_date", "kind", "id"))


def format_flags(prop: GscProperty, flags: list[SurgeFlag]) -> list[tuple[str, tuple[int, ...]]]:
    """Blocks with the flag ids each posts. Empty when there's nothing new."""
    if not flags:
        return []
    n = len(flags)
    blocks = [(f"🤖 <b>{escape(prop.site_url)}</b>\n{n} suspicious surge{'s' if n != 1 else ''} "
               f"(possibly bots). Flag only: nothing was changed.", ())]
    for f in flags:
        where = escape(f.page.url) if f.page else "whole site"
        blocks.append((f"• {where}\n<i>{escape(f.get_kind_display())}</i>: {escape(describe_flag(f))}", (f.id,)))
    return blocks


def mark_posted(ids) -> None:
    SurgeFlag.objects.filter(id__in=list(ids)).update(notified_at=timezone.now())


def post_flags(prop: GscProperty, token: str, chat_id: str, session=requests) -> int:
    """Post the property's unposted flags; each message's flags are marked once it's delivered."""
    messages = split_messages(format_flags(prop, unposted(prop)))
    for text, ids in messages:
        send_message(token, chat_id, text, session=session)
        mark_posted(ids)
    return len(messages)
