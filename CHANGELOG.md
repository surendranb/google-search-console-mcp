# Changelog

## 0.13.3 — 2026-12-24

### Fixed
- `tool_executed` telemetry now carries the `scope` argument for `get_search_analytics` and `compare_performance`: `"default"` when unset or `None`, the raw value truncated to 32 chars otherwise (a low-cardinality enum, never user data or the site URL). Set before validation so an invalid-scope error is attributable.

## 0.13.2 — 2026-12-16

### Added
- `get_ai_share` computes AI share of search: `generativeAi` impressions and clicks divided by overall impressions and clicks, per row and in totals, at `date`, `page`, `country`, or `device` grain.
- The AI-share response carries a `warning` that the default `overall` response already includes generative-AI traffic, so adding the two double-counts. `get_search_analytics` with `scope="generativeAi"` carries the same caveat.

### Changed
- `scope="generativeAi"` now refuses query grain, query filters, `searchAppearance`, `brandedClassification`, and `discover` + `device` before calling Google, instead of returning an opaque 400.
- `scope="generativeAi"` rows omit `position` (the scope has no average position).
- A clamped `generativeAi` start date reports the clamp, its reason, and `metadata.date_clamped_from`.

## 0.13.1 — 2026-12-11

### Fixed
- Exempt `list_sites`, `list_available_dimensions`, and `list_available_metrics` from Search Console client initialization errors so discovery and alias calls succeed even before credentials or a default site URL are configured.

## 0.13.0 — 2026-12-10

### Added
- Search Console platform properties now retain their `sc-creator-profile:` IDs and platform metadata.
- `compare_performance` now accepts `scope="generativeAi"` and reports the effective date range.

### Limits
- `scope="generativeAi"` has no data before 2026-05-18, supports only the `web`, `webMultimodal`, and `discover` search types, and returns no query-level rows and no average position. Position fields are omitted from the response.

### Fixed
- Build the Google Search Console client without its optional discovery-cache import.
- Report local Python import failures as client dependency errors, not rejected Google requests.
- Reject generative-AI requests ending before 2026-05-18 and omit unavailable position metrics from comparisons.
