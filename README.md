# GeoContent

SEO for local service websites built with [Hugo](https://gohugo.io).

Most sites don't need more pages. They need the pages they already have to work.
GeoContent reads Google Search Console data, finds pages that underperform, and fixes them in place.

- **geo**: built for local service sites, where searchers are nearby
- **content**: improves existing pages instead of publishing new ones

> Early stage. I'm building this for my own sites first.

## How it works

1. **Fetch** page performance from Search Console (clicks, impressions, CTR, position, country).
2. **Classify** each page by what's wrong:

   | Signal | Fix |
   |---|---|
   | Ranks on page 1, CTR below expected for its position | Rewrite title and meta description |
   | Position 11–30 | Expand content around the queries it already ranks for |
   | Position 30+ | Rewrite to match search intent |
   | Zero impressions, not indexed | Fix indexing (noindex, canonical, links) |
   | Zero impressions, indexed, 90+ days old | Redirect or merge |
   | Two pages competing for one query | Merge |

3. **Draft** the fix with an LLM, using the page's Markdown file and its real search queries.
4. **Ship** it as a pull request: one commit per page, never straight to `main`.
5. **Measure** after 28 days against similar pages that weren't changed.

## Status

- [x] Search Console auth and property discovery
- [x] Page-level performance report in the terminal
- [ ] Map GSC URLs to Hugo content files
- [ ] Page classifier with noise handling for low-traffic sites
- [ ] Location intent from queries (service + city)
- [ ] LLM drafts and the pull-request flow
- [ ] Before/after measurement with control pages

## Setup

Requires Python and [uv](https://docs.astral.sh/uv/).

```bash
git clone https://github.com/sahilrl/geocontent.git
cd geocontent
uv sync
```

1. Create a Google Cloud service account and enable the Search Console API.
2. Add the service account's email as a user on each Search Console property.
3. Point the credentials loader in `apps/gsc/services/` at your key file.
   Keep the key out of git.

## Usage

List the properties the service account can read:

```bash
uv run python scripts/01_get_properties.py
```

Print page performance for one property (read-only, saves nothing):

```bash
uv run python scripts/02_page_analytics_data.py sc-domain:example.com
uv run python scripts/02_page_analytics_data.py sc-domain:example.com --days 28 --country usa
```

| Option | Default | Description |
|---|---|---|
| `--days` | 90 | Range length, ending 3 days ago (GSC data takes ~3 days to finalize) |
| `--country` | all | Only count one country (GSC alpha-3 code, e.g. `usa`) |
| `--limit` | 25 | Pages to list, `0` for all |

The report shows totals, top pages, CTR by position band and the top countries.

## Stack

Python · Django · Google Search Console API · Hugo · git
