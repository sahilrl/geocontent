"""
Post a property's diagnosis to a Telegram chat through the Bot API, using plain `requests`.

Messages are rule-based templates: bucket, numbers, reason and the fix to apply by hand. Telegram
caps a message at 4,096 characters, so long reports are split on page boundaries.
"""

from html import escape

import requests

from apps.gsc.analysis.run import PageResult, PropertyResult
from apps.gsc.models import Diagnosis

API = "https://api.telegram.org/bot{token}/sendMessage"
MAX_LEN = 4000  # under Telegram's 4,096 limit, leaving room for HTML entities
TIMEOUT = 15

B = Diagnosis.Bucket
ORDER = (B.SNIPPET, B.STRIKING, B.CANNIBAL, B.MISMATCH)  # most clicks to gain first
FIX = {
    B.SNIPPET: "Rewrite the title and meta description around the queries it already ranks for.",
    B.STRIKING: "Expand the content around the queries it ranks 11–30 for.",
    B.CANNIBAL: "If both pages answer the same search, merge this one into {related} and redirect it.",
    B.MISMATCH: "Check what people searching its queries want, and rewrite the page to match.",
}


class TelegramError(Exception):
    """Sending failed. The message never contains the bot token."""


def send_message(token: str, chat_id: str, text: str, session=requests) -> None:
    try:
        resp = session.post(API.format(token=token), timeout=TIMEOUT, json={
            "chat_id": chat_id, "text": text, "parse_mode": "HTML",
            "disable_web_page_preview": True,
        })
        body = resp.json()
    except (requests.RequestException, ValueError) as exc:
        # requests puts the full URL, token included, into its errors: report only the type.
        raise TelegramError(f"could not reach Telegram ({type(exc).__name__})") from None
    if not body.get("ok"):
        raise TelegramError(f"Telegram refused the message: {body.get('description', resp.status_code)}")


def _page_block(r: PageResult, urls: dict[int, str]) -> str:
    fix = FIX[r.verdict.bucket].format(related=escape(urls.get(r.verdict.related_page_id, "the other page")))
    gain = f"\n~{r.gain:,.0f} more clicks if fixed" if r.gain else ""
    return f"• {escape(r.url)}\n{escape(r.verdict.reason)}{gain}\n<i>Fix:</i> {escape(fix)}"


def format_report(result: PropertyResult, issues: list[PageResult]) -> list[tuple[str, tuple[int, ...]]]:
    """Blocks of the report, each with the diagnosis ids it posts. Empty when there's nothing new."""
    if not issues:
        return []
    scope = ", ".join(c.upper() for c in result.settings.countries) or "all countries"
    header = (f"<b>{escape(result.prop.site_url)}</b>\n"
              f"{result.window_start} → {result.window_end} · {escape(scope)}\n"
              f"{len(issues)} new issue{'s' if len(issues) != 1 else ''}")
    if result.capped_days:
        header += f"\n⚠️ {result.capped_days} day(s) hit GSC's row cap; small pages may be undercounted."

    urls = {r.stats.page_id: r.url for r in result.results}
    blocks = [(header, ())]
    for bucket in ORDER:
        rows = sorted((r for r in issues if r.verdict.bucket == bucket),
                      key=lambda r: (-(r.gain or 0), -r.stats.impressions))
        if rows:
            blocks.append((f"<b>{escape(B(bucket).label)}</b>", ()))
            blocks.extend((_page_block(r, urls), (r.diagnosis_id,)) for r in rows)
    return blocks


def split_messages(blocks, max_len: int = MAX_LEN) -> list[tuple[str, tuple[int, ...]]]:
    """Pack (text, ids) blocks into messages under max_len, never splitting a block."""
    messages, text, ids = [], "", ()
    for block, block_ids in blocks:
        block = block if len(block) <= max_len else block[: max_len - 1] + "…"
        if text and len(text) + 2 + len(block) > max_len:
            messages.append((text, ids))
            text, ids = "", ()
        text = f"{text}\n\n{block}" if text else block
        ids += block_ids
    if text:
        messages.append((text, ids))
    return messages


def post_issues(result: PropertyResult, issues: list[PageResult], token: str, chat_id: str,
                on_sent=lambda ids: None, session=requests) -> int:
    """Post the new issues; call on_sent(ids) after each delivered message. Returns messages sent.

    Marking per message means a failure halfway leaves only the undelivered issues to retry.
    """
    messages = split_messages(format_report(result, issues))
    for text, ids in messages:
        send_message(token, chat_id, text, session=session)
        on_sent(ids)
    return len(messages)
