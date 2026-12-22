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


def format_report(result: PropertyResult, top: int = 5, dry_run: bool = False) -> list[str]:
    """The report as a list of blocks; split_messages packs them into messages."""
    scope = ", ".join(c.upper() for c in result.settings.countries) or "all countries"
    counts = " · ".join(
        f"{B(b).label}: {n}" for b in B.values if (n := len(result.by_bucket(b)))
    )
    header = (f"<b>{escape(result.prop.site_url)}</b>\n"
              f"{result.window_start} → {result.window_end} · {escape(scope)}"
              + (" · dry run, not saved" if dry_run else "") + f"\n{escape(counts)}")
    if result.capped_days:
        header += f"\n⚠️ {result.capped_days} day(s) hit GSC's row cap; small pages may be undercounted."

    urls = {r.stats.page_id: r.url for r in result.results}
    blocks = [header]
    for bucket in ORDER:
        rows = result.by_bucket(bucket)
        if not rows:
            continue
        more = f" (top {top} of {len(rows)})" if len(rows) > top else ""
        blocks.append(f"<b>{escape(B(bucket).label)}</b>{more}")
        blocks.extend(_page_block(r, urls) for r in rows[:top])
    if len(blocks) == 1:
        blocks.append("Nothing to fix in this window. ✅")
    return blocks


def split_messages(blocks: list[str], max_len: int = MAX_LEN) -> list[str]:
    """Pack blocks into messages under max_len, never splitting a block (truncating if one is huge)."""
    messages, current = [], ""
    for block in blocks:
        block = block if len(block) <= max_len else block[: max_len - 1] + "…"
        if current and len(current) + 2 + len(block) > max_len:
            messages.append(current)
            current = ""
        current = f"{current}\n\n{block}" if current else block
    if current:
        messages.append(current)
    return messages


def post_report(result: PropertyResult, token: str, chat_id: str, top: int = 5,
                dry_run: bool = False, session=requests) -> int:
    messages = split_messages(format_report(result, top, dry_run))
    for text in messages:
        send_message(token, chat_id, text, session=session)
    return len(messages)
