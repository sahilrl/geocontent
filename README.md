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

3. **Report** the diagnosis and the fix to apply to a Telegram chat. Diagnosis is rule-based, no LLM.
4. **Draft** the fix with an LLM, using the page's Markdown file and its real search queries.
5. **Ship** it as a pull request: one commit per page, never straight to `main`.
6. **Measure** after 28 days against similar pages that weren't changed.

## Status

- [x] Search Console auth and property discovery
- [x] Page-level performance report in the terminal
- [x] Daily ingestion of pages, queries and totals into Postgres
- [x] Page classifier with noise handling for low-traffic sites (snippet, striking, intent mismatch, cannibalization)
- [x] Diagnosis report posted to Telegram
- [ ] Map GSC URLs to Hugo content files
- [ ] Dead and not-indexed pages (need the Hugo page list and URL Inspection)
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

### Daily pipeline

Ingest finalized days for every active property, then diagnose its pages:

```bash
uv run python manage.py gsc_ingest
uv run python manage.py gsc_classify --dry-run      # print only
uv run python manage.py gsc_classify --notify       # save and post to Telegram
```

| `gsc_classify` option | Default | Description |
|---|---|---|
| `--days` | 90 | Window length, ending 3 days ago |
| `--property` | all active | Limit to one property's `site_url` |
| `--dry-run` | off | Print the diagnosis, save nothing |
| `--notify` | off | Post new problems to Telegram, each once |
| `--top` | 5 | Pages printed per bucket |
| `--allow-gaps` | off | Run even if some days in the window weren't ingested |

Each page gets one bucket per run, the first rule that matches:

| Bucket | Rule |
|---|---|
| Skipped | Home, about, contact, legal and list pages (English or Spanish, any `/en/`-style prefix), URLs with query parameters, a page in its cooldown, a page under 30 days old, or under 30 impressions |
| Cannibalization | Another page of the site takes a bigger share of a query both rank for (50+ impressions, each page 20%+, both top 30) |
| Snippet | Page 1, and clicks are below the site's expected CTR by more than chance (z < −2) and by more than 20% |
| Striking distance | Position 11–30 |
| Intent mismatch | Position past 30 |
| Healthy | Everything else |

Expected CTR is the site's own CTR by position, pulled toward a default curve when the site has
few impressions. Thresholds and target countries come from the property's `Site` row when it has one.

Page numbers come from the `page_totals` report (page per day, no other dimension). GSC hides rare
page × country combinations for privacy, which on a small site hides most pages, so the
page × country table is used only when a `Site` sets target countries.

For `--notify`, set `TELEGRAM_BOT_TOKEN` (from @BotFather) and `TELEGRAM_CHAT_ID` in `.env`.
A problem (a page staying in one bucket) is posted once; a run with nothing new sends nothing.
If a page changes bucket, or recovers and later has the problem again, it's posted again.
After applying a fix by hand, set the page's **locked until** date in Django admin so it isn't
reported again during the cooldown.

## Production

Set in `.env` (or the service environment):

| Variable | Notes |
|---|---|
| `DJANGO_SECRET_KEY` | Required when `DJANGO_DEBUG` is off |
| `DJANGO_ALLOWED_HOSTS`, `DJANGO_CSRF_TRUSTED_ORIGINS` | Host(s) the admin is served on |
| `DJANGO_BEHIND_TLS_PROXY` | `true` when nginx/Caddy terminates HTTPS in front of gunicorn |
| `DJANGO_SECURE_SSL_REDIRECT`, `DJANGO_SECURE_HSTS_SECONDS` | Turn on once HTTPS works |
| `DB_*`, `GSC_SA_KEY_PATH`, `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID` | As in development |

```bash
uv sync --no-dev
uv run python manage.py migrate
uv run python manage.py collectstatic --noinput
uv run gunicorn config.wsgi --bind 127.0.0.1:8000   # admin, behind a reverse proxy
```

The daily job (ingest, then diagnose and post new problems) is `deploy/daily.sh`. Run it with the
systemd timer in `deploy/` (instructions at the top of the `.service` file), or from cron:

```cron
0 6 * * *  /opt/geocontent/deploy/daily.sh
```

## Stack

Python · Django · Google Search Console API · Hugo · git
