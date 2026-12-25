---
title: Keyword Cannibalisation Check
description: Find queries where two or more of your pages compete, and pick the canonical page from clicks and position.
---

# Keyword Cannibalisation Check

**When to use:** The user asks whether pages are competing for the same query, which page should be the canonical one, or "is my keyword cannibalising itself". Also runs inside striking-distance work when a query shows several URLs.

## 1. Pull query + page

1. Call `get_data_status(site_url=...)` and set `end_date` to `latest_available_date`; use a 28- or 90-day window ending there (no data in the last 3 days).
2. Call `get_search_analytics` with:
   - `dimensions=["query", "page"]`
   - `row_limit=25000` (default is 1,000 — if the property has more rows, page with `start_row` until a page returns fewer rows than `row_limit`)
   - `data_state="final"`
   - optional `filters=[{"dimension": "page", "operator": "contains", "expression": "/blog/"}]` to scope the check to a section
3. Every row has `query`, `page`, `clicks`, `impressions`, `ctr`, `position`.

## 2. Group and flag

- Group rows by `query`. A query is a **cannibalisation candidate** when it has **2 or more distinct `page` values** with impressions in the same window.
- Keep the per-query totals: `total_clicks`, `total_impressions`, number of competing pages.
- For each page in the group, keep its `clicks`, `impressions`, `ctr`, `position`.

## 3. Filter the noise before reporting

Cannibalisation is ordinary when the competing pages are clearly different intent. Drop:

- Query/page rows with **fewer than 5 impressions** — Google returns long tails of one-off lookups.
- Queries whose combined impressions across pages are below ~20 in 28 days (in proportionally higher for 90 days) — not enough signal to act on.
- Branded queries where the second page is a different product or locale that legitimately ranks for the brand.
- Queries where all competing pages already sit at position 20+ — low-value.
- Variant-only differences: `query` matched to the same page with only a query-string or tracking-parameter difference (`?utm_`, `?ref=`). Normalize the page URL before grouping so one page is not counted twice.

Optionally exclude navigational lookups (single-word brand terms, exact URLs).

## 4. Pick the canonical page

For each remaining query, choose the winner in this order:

1. **Highest `clicks`** — the page Google and searchers already reward.
2. Tie-break by **lowest `position`** (best average rank).
3. Tie-break by **highest `impressions`**.
4. If still tied, keep the page whose URL matches the query more closely and say the tie was broken on relevance.

Note whether the winner also has the best CTR; if a lower-ranked page has more clicks, the winner is still the clicks leader but flag that CTR is the reason the group is split.

## 5. Report and recommend

For every flagged query (show the top 10–20 by total impressions), report:

- The query and its `total_clicks` / `total_impressions`.
- Each competing page with clicks, impressions, CTR, average position, and a **KEEP / MERGE / DEMOTE** verdict on the non-canonical page.
- The recommended action per losing page:
  - **Consolidate** — merge unique content into the canonical page and 301-redirect the loser.
  - **Re-target** — the pages target different intents; rewrite the losing page's title/content for its own query.
  - **De-internal-link** — remove internal links that point to the non-canonical page for this topic.
  - **Canonical tag** — only when the content is truly duplicated.

## 6. Caveats to state

- Use a single consistent window for every row; comparing a page's 28-day total with another's 90-day total makes the winner meaningless.
- `position` is an average where lower is better; the losing page showing a better position than the winner means Google is still testing it — that case is the strongest candidate for consolidation.
- `ctr` is already a percentage.
- Rows with zero clicks still matter: a second page with real impressions is cannibalising even if it does not click through.
