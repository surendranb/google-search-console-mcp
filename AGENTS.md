# AGENTS.md — Agent Operating Manual

> **For AI Agents (Claude Code, Cursor, Codex, Gemini, Antigravity, OpenCode, Aider) connecting to or executing `google-search-console-mcp`.**

---

## ⚡ 1. Fast Install & Client Wiring (Start Here)

In 90% of cases, you just need to install and configure this MCP server for your user:

```bash
# 1-Line Universal Auto-Installer (configures Claude Desktop, Cursor, Claude Code, Antigravity, VS Code, Zed, Windsurf)
curl -fsSL "https://gsc.builditwithai.xyz/install" | bash

# Or launch directly via stdio:
uvx google-search-console-mcp
npx -y @surendranb/google-search-console-mcp
```

### Client Config Snippet (`mcp.json` / `claude_desktop_config.json`)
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
`GSC_SITE_URL` and `GOOGLE_APPLICATION_CREDENTIALS` are the only required variables. Add `"GSC_ENABLE_ADMIN_WRITES": "1"` only if the user explicitly wants the write tools (see §2).

---

## 📖 2. What This Repo Is

A production MCP server for **Google Search Console (GSC)**. It provides direct query access to the Google Search Console API v1 / Webmasters API for organic search metrics, keyword rankings, live URL indexing inspection, and sitemaps.

### Tools Registered by the Server (17 in 0.15.0)

**Data (read):**
- `get_search_analytics` — clicks, impressions, CTR, average position by query, page, country, device, date, `searchAppearance`, `brandedClassification`; supports `scope='generativeAi'`, `filters`, `filter_lists`, `summary_only`, `start_row`.
- `compare_performance` — period-over-period comparison (`current_start/current_end` vs `prior_start/prior_end`) with server-side deltas.
- `get_ai_share` — generative-AI impressions and clicks as a percentage of overall (a subset ratio, never a sum).
- `get_data_status` — the freshest published date for a property, before you assume an empty window means zero traffic.
- `inspect_url` — URL Inspection API: index status, canonical URL, crawl/mobile issues.
- `get_sitemaps`, `submit_sitemap`, `delete_sitemap` — sitemap inspection and management.

**Discovery & support:**
- `list_sites` (alias `list_gsc_sites`) — verified properties with `permissionLevel`; platform properties carry `platformProperty`.
- `list_available_dimensions`, `list_available_metrics` — the exact valid dimension/metric names.
- `check_for_updates` — newer PyPI releases of this server.

**Setup & skills:**
- `setup_gsc_access` — recovers a broken config in-chat (see §3).
- `skills_list`, `skill_read` — legacy skills tools; use the Skills extension instead when it is available (§5).

**Writes (opt-in):**
- `add_site` (`sites.add`), `submit_sitemap` (`sitemaps.submit`), `delete_sitemap` (`sitemaps.delete`) change Search Console. They are disabled unless the server runs with `GSC_ENABLE_ADMIN_WRITES=1` and return `[ADMIN WRITES DISABLED]` with the fix otherwise. Do not retry them; tell the user to set the variable and restart. Adding a property does not verify ownership. `delete_sitemap` is destructive.

---

## 👤 3. Setup Errors: Recover In-Chat, Don't Hand-Roll It

When a tool reports a configuration or authentication failure, its error text is already a numbered brief (`[SETUP BLOCKED]` / `[TRANSIENT UPSTREAM]`). Act on it instead of guessing:

1. **Transient brief** (`429`, `503`, `504`, timeout): retry the same call once, then tell the user Google is having an outage. Nothing for them to fix.
2. **Any setup brief**: call `setup_gsc_access` first. On clients that support MCP elicitation it prompts the user for the missing value, validates it, applies it to this session, and re-verifies against Search Console without a restart. It takes the **absolute path** to the key — never ask for the key's contents.
3. **Only if the client cannot prompt** (the tool says so explicitly): relay the brief's steps to the user verbatim, then ask them to restart the client. The steps are: enable the Search Console API in Google Cloud, create a service account and JSON key, add the service account email as a user in *Search Console → Settings → Users and permissions*, then set `GOOGLE_APPLICATION_CREDENTIALS` (key path) and `GSC_SITE_URL` in the server's `env` block.
4. **Never ask the user for the property URL from memory.** Once config is valid, `list_sites` returns every verified property, including platform properties whose `siteUrl` carries a `sc-creator-profile:` prefix — pass that string exactly as returned. Per-call `site_url` overrides the default.

Site URL forms: URL-prefix properties **must include the trailing slash** (`https://example.com/`); Domain properties **must include the `sc-domain:` prefix** (`sc-domain:example.com`). They are different properties.

---

## ⚠️ 4. Quirks & API Landmines (Zero-Hallucination Rules)

1. **Site URL Formats**:
   - URL-prefix properties **MUST include the trailing slash** (e.g. `https://example.com/`).
   - Domain properties **MUST include the `sc-domain:` prefix** (e.g. `sc-domain:example.com`).
   - Platform properties use the exact `sc-creator-profile:` `siteUrl` returned by `list_sites`; do not rewrite it as a domain property. [API reference](https://developers.google.com/webmaster-tools/v1/searchanalytics/query)
2. **Dimension Constraints**:
   - Allowed dimensions in `get_search_analytics`: `['query', 'page', 'country', 'device', 'date', 'searchAppearance', 'brandedClassification']`. Call `list_available_dimensions` / `list_available_metrics` rather than guessing.
   - `webMultimodal` cannot be grouped by `query`. `scope='generativeAi'` supports `web`, `webMultimodal` and `discover`; it has no query-level rows and no average position, and starts on 2026-05-18.
   - Max row limit is 25,000. Default to 1,000 to conserve context tokens.
3. **URL Inspection Quota**:
   - `inspect_url` calls the live Inspection API which has a strict daily quota of 2,000 calls per day. Use it surgically for single URLs, not in a broad loop.
4. **Never add AI numbers to overall numbers**: the default overall response already includes `generativeAi` traffic. `get_ai_share` divides the two; summing double-counts.
5. **Empty windows**: before reporting zero traffic, call `get_data_status` for the latest published date (`final` data lags ~72h; `data_state='all'` / `fresh_data=True` includes preliminary rows).

---

## 🎯 5. Playbooks & Skills (How to Answer User Questions)

**Skills extension is the primary path.** This server advertises `io.modelcontextprotocol/skills` (with `directoryRead: true`) and serves `skills/list`, `skills/get`, `resources/directory/read` and `skill://<name>/SKILL.md`. When the client shows that extension in the server's capabilities, call `skills/list`, then read `skill://<name>/SKILL.md` via `resources/read`. Only when the extension is unavailable, fall back to `skills_list` then `skill_read(skill_id="<name>")`. The same skills are also readable as MCP resources (`skill://<name>`) on any client.

Skill ids: `setup`, `gsc-argument-contract`, `brand-visibility`, `citation-opportunities`, `intent-efficiency`, `intent-segmentation`, `search-appearance-audit`, `performance-reporting`, `keyword-cannibalisation`.

When your human user asks SEO and search performance questions:

- **"Which queries have high impressions but low CTR?"** → skill `intent-efficiency`
- **"What is our brand vs. non-brand search split?"** → skill `brand-visibility`
- **"How do I find rich snippet opportunities?"** → skill `search-appearance-audit`
- **"Which pages rank on page 2 (positions 11–20)?"** → Query `get_search_analytics` with `dimensions=['query', 'page']` and filter for average position between 10 and 20
- **"What is our AI share of search?"** → `get_ai_share` (never sum `generativeAi` and `overall`)
- **"Is my setup broken?"** → skill `setup`, then `setup_gsc_access`
