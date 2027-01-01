# Changelog

## 0.15.0 — 2027-01-01

### Added
- **`add_site`** (Search Console `sites.add`): adds a site property to the account. Takes `site_url` — URL-prefix (`https://example.com/`), Domain (`sc-domain:example.com`), or a bare domain normalized to `sc-domain:`.
- **Opt-in admin write gate** (`GSC_ENABLE_ADMIN_WRITES=1`): `add_site`, `submit_sitemap` and `delete_sitemap` now return `[ADMIN WRITES DISABLED]` with instructions unless the variable is set to `1`/`true`/`yes`/`on`. Read tools are unaffected. Tool descriptions say WRITE explicitly, and annotations stay honest (`read_only_hint: false`; `delete_sitemap` also `destructive_hint: true`).
- Server instructions note that write tools are opt-in and must not be retried after `[ADMIN WRITES DISABLED]`; `skills/setup/SKILL.md` gains an onboarding section (`add_site` → `submit_sitemap` → `get_sitemaps` → `delete_sitemap`).
- Mocked tests (`tests/test_admin_writes.py`) for the gate, `sites.add` calls, domain normalization, error mapping, transient retry and write annotations.

### Fixed
- Docs listed a non-existent `list_sitemaps` tool; the actual name is `get_sitemaps` (sitemaps.list). README, `llms.txt`, `AGENTS.md`, website and plugin manifest corrected, and the sitemap parameters are documented as `sitemap_url` / `site_url`.

## 0.14.3 — 2026-12-30

### Fixed
- `compare_performance` joins current and prior rows on the canonical dimension and scope names reported by the query metadata, so accepted aliases (`search_appearance` → `searchAppearance`, `genai` → `generativeAi`) no longer collapse rows onto one key or mismatch prior-period rows. Generative AI scope aliases now return the canonical scope and the start-date caveat, and omit the position fields Google does not return. Contributed by @xmacg198620 in [#31](https://github.com/surendranb/google-search-console-mcp/pull/31).

## 0.14.2 — 2026-12-29

### Fixed
- Client-side Windows socket failures (`[WinError 10060] A connection attempt failed ...`) are now classified as transient upstream errors (retry once) instead of falling through to the residual "SEARCH CONSOLE REJECTED THIS CALL" query-shape brief. `_TRANSIENT_MARKERS` adds the WinError 10060 wording and the connection-failure phrases, so `_api_error_text` and `_is_transient_error` both take the transient branch.

## 0.14.1 — 2026-12-27

### Fixed
- **Skills catalog loading**: new `skills_catalog.py` with one GitHub-first loader (raw GitHub, bundled `skills/` fallback), concurrent fetch (up to 8 workers), and a 5-minute TTL single-flight cache shared by `skills/list`, `skills/get`, `skill://<name>/SKILL.md`, `skills_list`, and `skill_read` — one GitHub fetch per skill per 5 minutes.
- **Extension-first instructions**: server instructions and the `skills_list` / `skill_read` tool descriptions now direct models to use `skills/list` + `skill://<name>/SKILL.md` when the client advertises `io.modelcontextprotocol/skills`, with the legacy tools as the fallback.
- **Canonical skills layout**: every skill lives only at `skills/<name>/SKILL.md` (added `skills/setup/SKILL.md`, removed the duplicate `skills/*.md` copies); extension, resources, and tools share the same loader and cache, and legacy snake_case ids continue to work as aliases. The wheel now ships `skills_catalog.py` and `skills/`.

## 0.14.0 — 2026-12-25

### Added
- **Skills over MCP extension** (`io.modelcontextprotocol/skills`, SEP-2640): the server advertises `directoryRead: true` plus resources, and serves `skills/list`, `skills/get`, `resources/directory/read` and `skill://<name>/SKILL.md` via `resources/read` from the same GitHub-first loader as `skills_list` / `skill_read` (local `skills/` fallback). Payloads are normalized SKILL.md (frontmatter `name` = directory name, description, body) with per-file sha256 + byte-size manifest. The legacy tools are unchanged and remain the fallback.
- **New skills**: `performance-reporting` (reporting recipes: totals, query/page/country/device/position breakdowns, data_state and the ~3-day lag, 28-day windows, row_limit and start_row paging, compare_performance, get_data_status), `keyword-cannibalisation` (query+page pull, noise filter, canonical page choice), and `gsc-argument-contract` (valid dimensions, search types, data_state, scope, filter operators and the combinations Google rejects).
- `citation-opportunities` now also covers striking-distance queries (positions 4–20).
- Telemetry: `skills_ext_supported` (client declared the extension) on capability-carrying events, and the `skills_ext_called` event (`skills_ext_method`, `skills_ext_skill`, `status`) for extension requests.

### Changed
- `requires-python >= 3.11` and `mcp[skills]>=2.4.1,<3` (the SDK that ships the Skills provider).
- `skill_read` tool description now says it reads a server playbook by skill id and is not a search tool.
- Dependency note: mcp 2.4.1 serializes dict tool returns as compact JSON text (the JSON content is unchanged).

## 0.13.4 — 2026-12-25

### Fixed
- Telemetry attribution: `mcp_protocol_version` is emitted whenever the request carries one, no longer gated on `mcp_client_name` (a 2026-07-28 envelope may omit `clientInfo`). Protocol version is also read from the request context, and `client_supports_*` capabilities are read from the session as well as per-request `_meta`.
- Test runs no longer ship synthetic `tool_executed` events to the production gateway (`tests/conftest.py` disables telemetry for in-process unit tests); those ctx-less calls were inflating the error rate and the attribution null-rate on the newest version.
- Transient upstream failures (429/503/504/timeouts) are retried once in-process before an error reaches the model; an empty upstream body is retried once and is then classified `TransientError`.
- Parameter validation now coerces the common model spellings (`scope` `generative`/`genai`/`default`, `data_state` `fresh`/`preliminary`, dimension aliases) and adds a closest-match suggestion on invalid dimension, scope, data_state and `skill_read` id.
- Parameter-validation errors are always classified `ValidationError` (`Invalid filter:`, `Invalid combination:`, `Invalid date range:`, skill not-found), so they no longer count as `APIError`.
- `compare_performance` returns a validation error for malformed dates instead of raising.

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
