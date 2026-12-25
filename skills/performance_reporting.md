---
title: Performance Reporting Recipes
description: Standard Search Console performance reports: daily/weekly/90-day totals and breakdowns by query, page, country, device and position, with the right windows and paging.
---

# Performance Reporting Recipes

**When to use:** Any standard Search Console reporting ask — sitewide totals for 7/28/90 days, daily or weekly trends, top queries, top pages, country or device breakdowns, position bands, or "my last pull was capped at 1,000 rows".

## 0. Get the window right first

- Pass `start_date` and `end_date` as `YYYY-MM-DD`. If you omit them, the server defaults to the **last 30 days ending 3 days ago** (`end_date` = today − 3 days), because finalized GSC data lags about 72 hours.
- Before reporting "last 7 days" or "90 days", call `get_data_status(site_url=...)`. It returns `latest_available_date` and `lag_days`; set `end_date` to `latest_available_date` (never later) and `start_date` to `end_date` minus the window length minus one day.
- `data_state="final"` (default) is verified data only. `data_state="all"` (or `fresh_data=True`) adds preliminary data from the last 24–48 hours. Use `final` for reporting; use `all` only when the user asks about the newest days, and label those rows preliminary.
- 30-day default window is 30 calendar days inclusive; a 28-day window means `end_date` and `start_date = end_date − 27 days`.

## 1. Totals and trends

- **Sitewide totals over a range:** `get_search_analytics(dimensions=["date"], start_date=..., end_date=..., summary_only=True)` returns `summary` with `total_clicks`, `total_impressions`, `avg_ctr`, `row_count` without paying for every daily row.
- **Daily trend:** `dimensions=["date"]`, `row_limit=1000`, same dates. Each row has `date`, `clicks`, `impressions`, `ctr`, `position`.
- **Weekly trend:** there is no native week dimension. Pull `dimensions=["date"]` across the whole range and aggregate `clicks`/`impressions` into weeks in-process; compute weekly CTR as week clicks / week impressions and weekly position as an impression-weighted average of the daily positions.
- **90-day report:** call `get_data_status` for `latest_available_date`, then `dimensions=["date"]` (and a second call with `summary_only=True` for the period totals). Split the 90 days into 28-day or calendar-month buckets client-side when the user wants sub-totals.

## 2. Breakdowns — which dimension call answers which ask

| Ask | `dimensions` | Notes |
|---|---|---|
| Top queries | `["query"]` | Sort/limit client-side: `row_limit=1000` is the default cap; raise it if needed. |
| Top pages | `["page"]` | Filter a section with `filters=[{"dimension": "page", "operator": "contains", "expression": "/blog/"}]`. |
| Country | `["country"]` | Values are ISO 3166-1 alpha-3 codes (`usa`, `gbr`, `ind`). |
| Device | `["device"]` | `MOBILE`, `DESKTOP`, `TABLET`. |
| Country × device | `["country", "device"]` | Both in one call; add `date` for a daily split of one segment. |
| Query × page | `["query", "page"]` | This is the base pull for cannibalisation and striking-distance analysis — see the `keyword-cannibalisation` and `citation-opportunities` skills. |
| Position bands | `["query", "page"]` | `position` is a metric on every row; bucket client-side (e.g. 1–3, 4–10, 11–20, 21+). Average position where a query ranks for several pages is a weighted average, not a single rank. |
| Query on one page | `["query"]` + page filter | Cheaper than `["query", "page"]` when the page is fixed. |
| Rich results / SERP features | `["searchAppearance"]` | Google restricts grouping `searchAppearance` together with `query`; see `search_appearance_audit`. |

## 3. Reading the numbers

- `ctr` is already a percentage (the server multiplies Google's fraction by 100 and rounds to 2 decimals). Do not multiply by 100 again.
- `position` is an average position rounded to 1 decimal where **lower is better**. It is omitted from rows for `scope="generativeAi"`.
- All four metrics (`clicks`, `impressions`, `ctr`, `position`) are returned on every row by the GSC API; you do not pick metrics.
- `metadata` in the response repeats the effective `start_date`, `end_date`, `dimensions`, `search_type`, `data_state`, `row_limit`, `start_row`, `total_rows`.
- An empty `data` list with a `note` is a state, not an error: call `get_data_status` and re-query a window ending on or before `latest_available_date`.

## 4. Paging past 1,000 rows

- `row_limit` defaults to 1,000 and must be between 1 and 25,000 (values are clamped to that range).
- Request a larger `row_limit` first — one call at `row_limit=25000` is cheaper than many pages and is the simplest fix for "capped at 1000 rows".
- To page, advance `start_row` (0-based) by the previous page size:
  1. `get_search_analytics(dimensions=["query", "page"], row_limit=25000, start_row=0)`
  2. If `metadata.total_rows == row_limit`, call again with `start_row=25000`, then `50000`, … until a page returns fewer rows than `row_limit`.
- Keep the same `dimensions`, `filters`, dates and `search_type` across pages or the rows will not line up.

## 5. Period-over-period comparison

- Use `compare_performance(current_start, current_end, prior_start?, prior_end?, dimensions=["query"], row_limit=50)`. If you omit `prior_start`/`prior_end`, it auto-computes the immediately preceding period of matching length. It returns `summary` deltas (`clicks_delta`, `clicks_pct_change`, impressions deltas) and `comparison` rows sorted by absolute click change, with per-row current/prior clicks, impressions and position.
- Use two `get_search_analytics` calls only when you need something `compare_performance` does not return: per-day series in both periods, `summary_only` totals, filters/filter_lists, `data_state` control, or `row_limit` above the comparator's default. Then call both windows with the same `dimensions` and compare in-process.
- For a drop diagnosis, compare the two windows and slice by `date`, `query`, `page`, `device`, `country` one dimension at a time.

## 6. AI-platform visibility

- `get_ai_share(start_date, end_date, dimensions=["date"])` runs the `scope="generativeAi"` and overall queries for you and returns AI share as generativeAi ÷ overall.
- When calling `get_search_analytics(scope="generativeAi", ...)` directly: only `date`, `page`, `country`, `device` dimensions; no query grain or query filter; search types `web`, `webMultimodal`, `discover`; data starts `2026-05-18`. Never sum generativeAi numbers with overall numbers — overall already includes them.
