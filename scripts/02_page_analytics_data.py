"""
scripts/02_page_analytics_data.py

Usage:
    python scripts/02_page_analytics_data.py sc-domain:example.com
    python scripts/02_page_analytics_data.py sc-domain:example.com --days 28 --limit 50
    python scripts/02_page_analytics_data.py sc-domain:example.com --country usa
"""

import _bootstrap  # noqa: F401

import argparse
from datetime import date, timedelta
from urllib.parse import urlsplit

from googleapiclient.discovery import build

from apps.gsc.services import cred as gsc_auth

PAGE_SIZE = 25_000  # API max rows per request
FINAL_LAG_DAYS = 3  # GSC data takes ~2-3 days to finalize
BANDS = [(1, 3), (4, 10), (11, 20), (21, 30), (31, None)]
BAR_WIDTH = 20


def parse_args():
    p = argparse.ArgumentParser(description="Print page performance for one GSC property.")
    p.add_argument("site", help='siteUrl exactly as 01 prints it, e.g. "sc-domain:example.com"')
    p.add_argument("--days", type=int, default=90, help="Range length, ending 3 days ago (default 90)")
    p.add_argument("--country", help='Count only this country, GSC alpha-3 code, e.g. "usa"')
    p.add_argument("--limit", type=int, default=25, help="Pages to list (default 25, 0 = all)")
    return p.parse_args()


def query_all(service, site, body):
    rows, start = [], 0
    while True:
        resp = service.searchanalytics().query(
            siteUrl=site, body={**body, "rowLimit": PAGE_SIZE, "startRow": start}
        ).execute(num_retries=5)
        batch = resp.get("rows", [])
        rows.extend(batch)
        if len(batch) < PAGE_SIZE:
            return rows
        start += PAGE_SIZE


# --- formatting ---------------------------------------------------------------

def num(x):
    return f"{int(x):,}"


def pct(x):
    return f"{x * 100:.1f}%"


def pos(x):
    return f"{x:.1f}"


def bar(share):
    return "█" * round(share * BAR_WIDTH)


def short_url(url, host, width=70):
    parts = urlsplit(url)
    text = (parts.path or "/") if parts.netloc == host else parts.netloc + parts.path
    if parts.query:
        text += "?" + parts.query
    return text if len(text) <= width else text[: width - 1] + "…"


def print_table(title, headers, rows, right=()):
    print(f"\n{title}\n")
    if not rows:
        print("  (no data)")
        return
    widths = [max(len(h), *(len(r[i]) for r in rows)) for i, h in enumerate(headers)]

    def line(cells):
        return " | ".join(
            c.rjust(widths[i]) if i in right else c.ljust(widths[i]) for i, c in enumerate(cells)
        )

    print(line(headers))
    print("-+-".join("-" * w for w in widths))
    for r in rows:
        print(line(r))


def metrics(r):
    return [num(r["clicks"]), num(r["impressions"]), pct(r["ctr"]), pos(r["position"])]


# --- report -------------------------------------------------------------------

def main():
    args = parse_args()
    service = build(
        "searchconsole",
        "v1",
        credentials=gsc_auth.get_credentials(),
        cache_discovery=False,
    )

    end = date.today() - timedelta(days=FINAL_LAG_DAYS)
    start = end - timedelta(days=args.days - 1)
    base = {
        "startDate": start.isoformat(),
        "endDate": end.isoformat(),
        "type": "web",
        "dataState": "final",
    }
    if args.country:
        base["dimensionFilterGroups"] = [{"filters": [
            {"dimension": "country", "operator": "equals", "expression": args.country.lower()}
        ]}]

    totals = query_all(service, args.site, base)
    pages = query_all(service, args.site, {**base, "dimensions": ["page"]})
    countries = [] if args.country else query_all(service, args.site, {**base, "dimensions": ["country"]})

    scope = f"country = {args.country.upper()}" if args.country else "all countries"
    print(f"\n{args.site} · web · {start} -> {end} ({args.days} days) · {scope}")

    if not totals:
        print("\nNo data for this range.")
        return

    t = totals[0]
    zero_click = sum(1 for p in pages if p["clicks"] == 0)
    print(f"\nTotals   clicks {num(t['clicks'])} · impressions {num(t['impressions'])} · "
          f"CTR {pct(t['ctr'])} · avg position {pos(t['position'])}")
    print(f"Pages    {len(pages):,} with impressions · {zero_click:,} with 0 clicks")

    # Pages, most impressions first
    hosts = {urlsplit(p["keys"][0]).netloc for p in pages}
    host = hosts.pop() if len(hosts) == 1 else None
    pages.sort(key=lambda p: p["impressions"], reverse=True)
    shown = pages if args.limit == 0 else pages[: args.limit]
    print_table(
        f"Top {len(shown)} of {len(pages):,} pages by impressions" + (f"  ({host})" if host else ""),
        ["#", "Page", "Clicks", "Impr.", "CTR", "Pos."],
        [[str(i), short_url(p["keys"][0], host), *metrics(p)] for i, p in enumerate(shown, 1)],
        right={0, 2, 3, 4, 5},
    )

    # Position bands: how CTR falls off with rank on this site (your "expected CTR")
    impr_total = sum(p["impressions"] for p in pages) or 1
    band_rows = []
    for lo, hi in BANDS:
        group = [p for p in pages if p["position"] >= lo and (hi is None or p["position"] < hi + 1)]
        clicks = sum(p["clicks"] for p in group)
        impr = sum(p["impressions"] for p in group)
        band_rows.append([
            f"{lo}–{hi}" if hi else f"{lo}+",
            f"{len(group):,}",
            num(clicks),
            num(impr),
            pct(clicks / impr) if impr else "-",
            bar(impr / impr_total),
        ])
    print_table(
        "Pages by average position (bar = share of impressions)",
        ["Position", "Pages", "Clicks", "Impr.", "CTR", ""],
        band_rows,
        right={1, 2, 3, 4},
    )

    # Countries: where the impressions actually come from
    if countries:
        c_total = sum(c["impressions"] for c in countries) or 1
        countries.sort(key=lambda c: c["impressions"], reverse=True)
        print_table(
            f"Top {min(10, len(countries))} of {len(countries)} countries (bar = share of impressions)",
            ["Country", "Clicks", "Impr.", "CTR", "Pos.", ""],
            [[c["keys"][0].upper(), *metrics(c), bar(c["impressions"] / c_total)] for c in countries[:10]],
            right={1, 2, 3, 4},
        )

    print("\nNote: pages with zero impressions never appear in GSC. "
          "Finding those needs the Hugo page list (later script).\n")


if __name__ == "__main__":
    main()