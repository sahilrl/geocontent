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
- [x] Surge flags (likely bots) from hourly and daily data, posted to Telegram
- [x] One daily command (`gsc_daily`) with a Telegram alert when anything fails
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

One command runs the whole daily job: ingest days and hours, diagnose pages and flag surges
(posting what's new to Telegram), then post **one alert** if any step failed. Every step runs even if
an earlier one failed, and the command exits non-zero on any failure:

```bash
uv run python manage.py gsc_daily
```

Each step is also its own command, for running by hand:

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

### Surge flags (likely bots)

Bots can inflate clicks and impressions, often in a burst at one hour or at the same hour every
day. `gsc_surges` flags them. It only flags: nothing is removed from the numbers.

```bash
uv run python manage.py gsc_ingest_hourly        # last ~10 days of hours (GSC drops older ones)
uv run python manage.py gsc_surges --dry-run     # print only
uv run python manage.py gsc_surges --notify      # save and post new flags to Telegram
```

Each rule runs for clicks and impressions, for the whole site and for every page:

| Flag | Rule |
|---|---|
| Surge in one hour | The hour is very unlikely given that same hour on the previous 14 days (a Poisson-style test, widened for bursty impressions), corrected for the number of hours tested that day, at least 3× the expected rate, and above the 99th percentile of ordinary hours with traffic in the history (page-hours for pages, site-hours for the site). No fixed minimums. |
| Same hour on consecutive days | The day's top hour holds at least 40% of the day and that share is very unlikely for the hour (binomial test), at the same hour ±1 on 2+ days in a row |
| Surge over a whole day | A finalized day at least 3× normal (the higher of the 7-day and 28-day averages before it, so steady growth isn't flagged), and at least 5 clicks / 100 impressions |

The hourly rules only judge completed hours: GSC's first incomplete hour is stored with each
hourly fetch. A site flag appears only when no single page carries most of the extra traffic;
otherwise the page is flagged. Hours already flagged and streak days are left out of later
baselines, so a bot that keeps running doesn't become "normal". All the numbers are constants
at the top of `apps/gsc/analysis/surges.py`.

Hours are grouped and shown in `REPORT_TIME_ZONE` (default `America/Guayaquil`; set it in `.env`
for another site), so "03:00" means 03:00 where the business is. GSC's Pacific Time is converted
on the way in. Each flag is posted once, and is never deleted or posted again when a later run
finds it slightly differently. A run with nothing new sends nothing. Flags are listed in Django
admin.

The percentile floor keeps tiny hours on quiet pages from being flagged just because the
expected rate there is near 0. For clicks it is usually 1 (most hours with a click have
exactly one), so 2 clicks in a normally empty hour can still be flagged.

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

The daily job is `deploy/daily.sh`, which runs `gsc_daily` (ingest days and hours, diagnose, flag
surges, post what's new, alert on failure). Run it with the
systemd timer in `deploy/` (instructions at the top of the `.service` file), or from cron:

```cron
0 6 * * *  /opt/geocontent/deploy/daily.sh
```

## Code layout

| Package | Holds |
|---|---|
| `apps/gsc/ingest/` | How to fetch and store one report for one day, and the hourly data |
| `apps/gsc/analysis/` | The diagnosis and surge rules (pure functions), plus per-property gather and save |
| `apps/gsc/notify/` | Telegram formatting and sending, and the post-once ledgers |
| `apps/gsc/services/` | The use cases: run a step across properties, collect failures, return a `StepResult`. `ingest.py` (`run_ingest`, `run_hourly`), `diagnose.py` (`run_classify`, `run_surges`), `pipeline.py` (`run_daily` and the failure alert), plus `cred.py` and `sync.py` |
| `apps/gsc/management/commands/` | Command-line only: parse options, call a service, print its result, set the exit code |

Services never print and are callable from anywhere (admin, a future task queue), so new entry
points don't need to go through the command line.

API rows are typed at the boundary. `apps/gsc/ingest/rows.py` has one frozen dataclass per
request shape, such as `PageRow` or `HourPageRow`. Each class's `DIMENSIONS` tuple is the only
place its dimension order is defined. `query_rows()` sends those dimensions and parses the answer
into the same class, so code reads `row.page` instead of `row["keys"][1]`. To add a report, add
a row class, then call `query_rows(..., YourRow)` in `fetch`.

## Stack

Python · Django · Google Search Console API · Hugo · git
