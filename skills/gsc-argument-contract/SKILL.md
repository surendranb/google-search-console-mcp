---
name: gsc-argument-contract
description: "Valid dimensions, search types, data_state, scope, filter operators, and the argument combinations Google rejects."
---

# GSC Argument Contract

**When to use:** Before calling `get_search_analytics` (or `compare_performance` / `get_ai_share`) when you are unsure an argument value is legal, or after a `ValidationError` / `Invalid ...` response. The server validates these values before calling Google — an invalid value comes back as a JSON `error`, not a crash. Fix the argument and retry once; do not resend the same invalid value.

## Dimensions

`get_search_analytics` accepts only these `dimensions` (list of strings):

| Canonical value | Accepted spellings | Notes |
|---|---|---|
| `query` | `query` | Search query text. |
| `page` | `page` | Full page URL. |
| `country` | `country` | ISO 3166-1 alpha-3 (`usa`, `gbr`, `ind`). |
| `device` | `device` | `MOBILE`, `DESKTOP`, `TABLET`. |
| `date` | `date` | `YYYY-MM-DD`. |
| `searchAppearance` | `search_appearance`, `searchappearance`, `search appearance` | SERP feature / rich result type. Do not group it together with `query`. |
| `brandedClassification` | `branded`, `branded_classification`, `branded classification` | Native BRANDED / NON_BRANDED split; only eligible properties. |

Anything else (for example `bogus`) returns `Invalid dimension '...'`. The server runs `list_available_dimensions` / `list_available_metrics` against the live property if you need the property's exact names before querying.

`get_ai_share` dimensions are only `date`, `page`, `country`, `device`.

## search_type

Default `web`. Valid values: `web`, `image`, `video`, `news`, `discover`, `googleNews`, `webMultimodal` (`google_news` / `googlenews` normalize to `googleNews`).

- `webMultimodal` covers Google Lens, Circle to Search and image uploads — **it cannot be grouped by `query`**.
- `discover` has **no device split** — do not ask for `device` on discover.

## data_state

- `final` (default): verified data, about a 72-hour lag.
- `all`: also includes the last 24–48 hours of preliminary data. `fresh_data=True` is a shorthand for `data_state="all"`; `fresh`, `preliminary`, `fresh_data` are accepted aliases.
- Anything else (e.g. `weekly`) returns `Invalid data_state '...'. Valid values: ['final', 'all']`.

## scope

Default `overall`. Valid: `overall`, `generativeAi` (`generative`, `genai`, `ai`, `generative-ai`, `generative_ai` normalize to `generativeAi`; `default` normalizes to `overall`).

`scope="generativeAi"` is stricter:

- Valid `search_type`: `web`, `webMultimodal`, `discover` only — not `image`, `video`, `news`, `googleNews`.
- Valid `dimensions`: `date`, `page`, `country`, `device` only — **not** `query`, `searchAppearance`, `brandedClassification`.
- No query filter.
- No data before `2026-05-18`; an earlier `end_date` is rejected and an earlier `start_date` is clamped to that floor (reported in `metadata.date_clamped_from`).
- Rows have no `position` metric.
- Never add generativeAi impressions/clicks to overall numbers: overall already includes them.

## Filters

`filters` is a list of `{dimension, operator, expression}` objects (or a JSON string of that list). The filter `dimension` must be one of the valid dimensions above.

Valid `operator` values (case-insensitive):

`equals`, `notEquals`, `contains`, `notContains`, `includingRegex`, `excludingRegex`

- `containing` is not a valid operator — use `contains`.
- `brandedClassification` filters take `equals` only, with expression `BRANDED` or `NON_BRANDED`.
- Do not mix a `brandedClassification` filter with a `query` filter in the same request; Google rejects it.
- Do not filter `country` in both `filters` and `filter_lists` in one request.

`filter_lists` is multi-value filtering in one request: a list of `{dimension, expressions}` where `dimension` is `country` or `device`, for example `[{"dimension": "country", "expressions": ["usa", "gbr", "deu"]}]`. A dimension cannot appear in both `filters` and `filter_lists`.

## Limits and defaults

- `row_limit`: default 1,000, clamped to 1..25,000. `start_row`: 0-based, non-negative.
- Dates: `YYYY-MM-DD`. Defaults when omitted: `start_date` = today − 30 days, `end_date` = today − 3 days.
- `summary_only=True` returns only aggregated totals.
- `fresh_data` and `data_state` together: `fresh_data=True` wins (`all`).

## Combinations Google / the server reject

| Request | Error you get | Fix |
|---|---|---|
| `dimensions` includes `query` + `search_type="webMultimodal"` | `webMultimodal cannot be grouped by query` | Drop `query`, or use `search_type="web"`. |
| `scope="generativeAi"` + `query` / `searchAppearance` / `brandedClassification` dimension | `scope='generativeAi' does not support dimension ...` | Use `date`/`page`/`country`/`device`, or drop scope. |
| `scope="generativeAi"` + query filter | `scope='generativeAi' does not support a query filter` | Drop the filter or the scope. |
| `scope="generativeAi"` + `search_type` in `image`/`video`/`news`/`googleNews` | `scope='generativeAi' is only valid with search_type in [...]` | Switch search type or drop scope. |
| `scope="generativeAi"` + end date before `2026-05-18` | `has no data before 2026-05-18` | Move the window to on/after that date. |
| `search_type="discover"` + `device` (generativeAi scope) | `discover has no device split` | Drop `device`, or use `search_type="web"`. |
| `country`/`device` in both `filters` and `filter_lists` | `cannot filter '...' in both filters and filter_lists` | Use one mechanism per dimension. |
| `brandedClassification` filter with any operator other than `equals` or value other than BRANDED / NON_BRANDED | `brandedClassification filters take the 'equals' operator ...` | Use `equals` + `BRANDED` / `NON_BRANDED`. |
| Invalid filter operator (e.g. `containing`) | `Invalid filter operator ...` | Use one of the six valid operators. |

Also: `end_date` earlier than `start_date`, an unknown `site_url`, or an unconfigured property return their own error text — read it and fix the argument instead of retrying unchanged.
