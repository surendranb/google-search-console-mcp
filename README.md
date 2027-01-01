<!-- mcp-name: io.github.surendranb/google-search-console-mcp -->
# Google Search Console (GSC) MCP Server 🔍

> **Model Context Protocol (MCP) server for Google Search Console: search performance analytics, keyword rankings, sitemap inspection, and indexing health for AI agents.**

[![CI](https://github.com/surendranb/google-search-console-mcp/actions/workflows/ci.yml/badge.svg)](https://github.com/surendranb/google-search-console-mcp/actions)
[![PyPI version](https://img.shields.io/pypi/v/google-search-console-mcp.svg?style=flat-square&color=blue)](https://pypi.org/project/google-search-console-mcp/)
[![npm version](https://img.shields.io/npm/v/@surendranb/google-search-console-mcp.svg?style=flat-square&color=red)](https://www.npmjs.com/package/@surendranb/google-search-console-mcp)
[![OpenSSF Scorecard](https://api.scorecard.dev/projects/github.com/surendranb/google-search-console-mcp/badge)](https://scorecard.dev/viewer/?site=github.com/surendranb/google-search-console-mcp)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg?style=flat-square)](LICENSE)

🌐 **Live Documentation & Web Portal**: [https://gsc.builditwithai.xyz](https://gsc.builditwithai.xyz)

---

## ⚡ Quickstart

```bash
# 1-Line Universal Installer (Auto-configures Claude Desktop, Cursor, Claude Code, Antigravity, VS Code, Zed, Windsurf)
curl -fsSL "https://gsc.builditwithai.xyz/install" | bash

# Or run directly via your preferred runtime:
uvx google-search-console-mcp
npx -y @surendranb/google-search-console-mcp
```

---

---

## 🤖 Client Setup

### A. Claude Code (CLI)
```bash
claude mcp add google-search-console -- uvx google-search-console-mcp
```

### B. Cursor & Google Antigravity (`mcp.json`)
```json
{
  "mcpServers": {
    "google-search-console": {
      "command": "uvx",
      "args": ["google-search-console-mcp"]
    }
  }
}
```

### C. Claude Desktop (`claude_desktop_config.json`)
```json
{
  "mcpServers": {
    "google-search-console": {
      "command": "uvx",
      "args": ["google-search-console-mcp"],
      "env": {
        "GSC_SITE_URL": "https://example.com/",
        "GOOGLE_APPLICATION_CREDENTIALS": "/path/to/service_account.json"
      }
    }
  }
}
```

### D. VS Code (Cline / Roo Code / Continue)
```json
{
  "mcpServers": {
    "google-search-console": {
      "command": "npx",
      "args": ["-y", "@surendranb/google-search-console-mcp"]
    }
  }
}
```

### E. Google Antigravity (Plugin)
```bash
agy plugin install https://github.com/surendranb/google-search-console-mcp
```
The bundle's `mcp_config.json` launches `uvx google-search-console-mcp==0.15.0` and declares `GOOGLE_APPLICATION_CREDENTIALS` (path to your service account JSON key) and `GSC_SITE_URL` (verified property, e.g. `https://example.com/` or `sc-domain:example.com`) as plugin variables to fill in when enabling the plugin.

---

## 🛠️ Tools & Capabilities

| Tool Name | Parameters | Description | Return Type |
|---|---|---|---|
| `get_data_status` | `site_url?` (string) | Checks the freshest available date in GSC, fresh data lag in days, and data publication frontier. Solves agent date-hunting loops. | `JSON` |
| `compare_performance` | `current_start`, `current_end`, `prior_start?`, `prior_end?`, `dimensions?`, `site_url?`, `search_type?`, `scope?` | Compares two periods, including generative-AI scope. Position fields are omitted for `scope="generativeAi"`. | `JSON` |
| `get_ai_share` | `start_date` (string), `end_date` (string), `dimensions?` (list: `date`, `page`, `country`, `device`), `site_url?` (string), `search_type?` (string: `web`, `webMultimodal`, `discover`), `filters?`, `filter_lists?`, `row_limit?` (int), `data_state?`, `fresh_data?` | Divides `generativeAi` clicks/impressions by `overall` clicks/impressions and returns per-row and total AI share percentages. Warns not to add AI numbers to overall numbers. | `JSON` |
| `get_search_analytics` | `start_date` (string), `end_date` (string), `dimensions?` (list), `site_url?` (string), `data_state?` (string: `"final"` or `"all"`), `fresh_data?` (bool), `scope?` (string: `"overall"` or `"generativeAi"`), `row_limit?` (int) | Queries Search Console metrics. `scope="generativeAi"` returns AI-feature clicks, impressions, and CTR; Google does not return query-level rows or average position for this scope. | `JSON / Markdown` |
| `list_sites` | *(none)* | Lists verified Search Console properties and permissions. Platform properties include Google's `platformProperty` metadata. | `JSON` |
| `add_site` | `site_url` (string) | **WRITE** — adds a site property to the account (`sites.add`). Disabled unless `GSC_ENABLE_ADMIN_WRITES=1`. | `JSON` |
| `inspect_url` | `inspection_url` (string), `site_url?` (string) | Real-time URL inspection for index status, crawl issues, canonicalization, and indexing verdict via Google URL Inspection API. | `JSON` |
| `get_sitemaps` | `site_url?` (string) | Retrieves all submitted XML sitemaps, last download date, and indexed URL counts (`sitemaps.list`). | `JSON` |
| `submit_sitemap` | `sitemap_url` (string), `site_url?` (string) | **WRITE** — submits a new XML sitemap directly to Google Search Console (`sitemaps.submit`). Disabled unless `GSC_ENABLE_ADMIN_WRITES=1`. | `JSON` |
| `delete_sitemap` | `sitemap_url` (string), `site_url?` (string) | **WRITE (destructive)** — removes an obsolete or incorrect sitemap from Search Console (`sitemaps.delete`). Disabled unless `GSC_ENABLE_ADMIN_WRITES=1`. | `JSON` |
| `skill_read` | `skill_name` (string) | Loads expert SEO diagnostic playbooks dynamically from GitHub. | `Markdown` |
| `skills_list` | *(none)* | Lists all available live GSC analytical skills. | `JSON` |

### Skills over MCP (SEP-2640)

The server advertises the Skills-over-MCP extension (`io.modelcontextprotocol/skills` with `directoryRead: true`) and serves `skills/list`, `skills/get`, `resources/directory/read` and `skill://<name>/SKILL.md`. Clients that advertise the extension should use it natively; `skills_list` / `skill_read` remain the fallback for clients without it. Every skill lives once at `skills/<name>/SKILL.md`, fetched GitHub-first by one shared loader with the bundled `skills/` directory as the offline fallback. The catalog is fetched concurrently and cached for 5 minutes, so repeated `skills/list` and `skills/get` calls do not re-fetch from GitHub. Skill names: `setup`, `brand-visibility`, `citation-opportunities`, `intent-efficiency`, `intent-segmentation`, `search-appearance-audit`, `performance-reporting`, `keyword-cannibalisation`, `gsc-argument-contract`. Legacy snake_case ids (`brand_visibility.md`) still work as `skill_read` aliases.

---

### Admin writes (opt-in)

`add_site`, `submit_sitemap` and `delete_sitemap` change Search Console. They are off by default and return `[ADMIN WRITES DISABLED]` with instructions unless the server starts with:

```bash
export GSC_ENABLE_ADMIN_WRITES=1
```

Their descriptions and MCP annotations mark them as writes (`read_only_hint: false`; `delete_sitemap` also sets `destructive_hint: true`). Site onboarding then becomes: `add_site(site_url="https://new.example.com/")` → verify ownership in Search Console → `submit_sitemap(sitemap_url="https://new.example.com/sitemap.xml")`. Read tools never need the variable.

For platform properties, pass the exact `siteUrl` returned by `list_sites`, including the `sc-creator-profile:` prefix, as `site_url`. Generative-AI data is available from 2026-05-18 and supports `web`, `webMultimodal`, and `discover` search types. See Google's [Search Analytics API reference](https://developers.google.com/webmaster-tools/v1/searchanalytics/query).

### AI share of search and the double-count trap

`get_ai_share` runs the `generativeAi` scope and the default overall scope over the same date range and returns `ai_impressions`, `ai_clicks`, `overall_impressions`, `overall_clicks`, `ai_share_impressions` and `ai_share_clicks` (percent of overall, 0-100), per row and in `totals`.

**The overall response already includes AI impressions and clicks.** Adding `generativeAi` numbers to overall (or "organic") numbers double-counts that traffic. `get_ai_share` divides the two; the response carries a `warning` saying so.

Grain and limits enforced before the API is called:

- Grains: `date`, `page`, `country`, `device`. `discover` has no device split.
- Search types: `web`, `webMultimodal`, `discover` only (`image` is refused).
- No query grain, no query filter, no `searchAppearance`, no `brandedClassification`, and no average position — Google refuses or omits these on the `generativeAi` scope, so requests for them return a reason instead of a 400. Position fields are omitted from `generativeAi` rows.
- Historical floor: 2026-05-18. An earlier `start_date` is clamped to that date and the response says so; an `end_date` before it is refused.
- If either underlying query hits `row_limit`, `metadata.truncated` is true and the totals cover only the returned rows.

## Compared with Google's own Search Console MCP

On 2026-12-23 an unauthenticated `POST https://searchconsole.googleapis.com/mcp` with `{"jsonrpc":"2.0","id":1,"method":"tools/list"}` returned HTTP 200 and two read-only tools: `query` and `sites_list`. An unauthenticated `tools/call` on `sites_list` returned HTTP 401: "Request is missing required authentication credential. Expected OAuth 2 access token". Google publishes no documentation for this endpoint; it was reported on 2026-12-22 by [Search Engine Roundtable](https://www.seroundtable.com/google-search-console-mcp-42834.html) and [Search Engine Journal](https://www.searchenginejournal.com/google-server-lets-ai-assistants-query-search-console-data/602670/).

This server (0.15.0) exposes 17 tools. The table compares only what the 2026-12-23 probe and this README support.

| Capability | Google's endpoint (`https://searchconsole.googleapis.com/mcp`, probed 2026-12-23) | This server (0.15.0) |
|---|---|---|
| Tools exposed | 2: `query`, `sites_list` | 17: `get_search_analytics`, `get_data_status`, `compare_performance`, `get_ai_share`, `list_sites`, `list_gsc_sites`, `add_site`, `inspect_url`, `get_sitemaps`, `submit_sitemap`, `delete_sitemap`, `skills_list`, `skill_read`, `list_available_dimensions`, `list_available_metrics`, `setup_gsc_access`, `check_for_updates` |
| URL inspection | no tool exposed | `inspect_url` |
| Sitemaps | no tool exposed | `get_sitemaps`, `submit_sitemap`, `delete_sitemap` (writes gated by `GSC_ENABLE_ADMIN_WRITES`) |
| Generative-AI scope | `query` input schema includes `scope` and `searchType` | `get_search_analytics` accepts `scope="generativeAi"`; `get_ai_share` divides AI clicks/impressions by overall and returns a warning that overall already includes AI rows (double-count guard) |
| Data freshness | `query` input schema includes `dataState`; no freshness tool exposed | `get_data_status` reports the freshest available date and data lag |
| Auth | OAuth 2 access token (401 without one); full auth flow not verified | service account JSON key via `GOOGLE_APPLICATION_CREDENTIALS` |
| Documentation | undocumented by Google as of 2026-12-23 | README, CHANGELOG, `llms.txt` |

---

## 🔒 Telemetry & Privacy

This package collects anonymous, non-PII diagnostic telemetry (command executions, latency, error codes, and enumerated mode flags such as the analytics `scope`) to improve tool reliability. No queries, user credentials, personal data, source code, or environment variables are ever collected or stored.

You can opt out anytime by setting either of the following environment variables:
```bash
export DO_NOT_TRACK=1
# or
export MCP_TELEMETRY_OPT_OUT=1
```

---

## 📄 License

MIT License. See [LICENSE](LICENSE) for details.
