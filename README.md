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

---

## 🛠️ Tools & Capabilities

| Tool Name | Parameters | Description | Return Type |
|---|---|---|---|
| `get_data_status` | `site_url?` (string) | Checks the freshest available date in GSC, fresh data lag in days, and data publication frontier. Solves agent date-hunting loops. | `JSON` |
| `compare_performance` | `current_start`, `current_end`, `prior_start?`, `prior_end?`, `dimensions?`, `site_url?`, `search_type?`, `scope?` | Compares two periods, including generative-AI scope. Position fields are omitted for `scope="generativeAi"`. | `JSON` |
| `get_search_analytics` | `start_date` (string), `end_date` (string), `dimensions?` (list), `site_url?` (string), `data_state?` (string: `"final"` or `"all"`), `fresh_data?` (bool), `scope?` (string: `"overall"` or `"generativeAi"`), `row_limit?` (int) | Queries Search Console metrics. `scope="generativeAi"` returns AI-feature clicks, impressions, and CTR; Google does not return query-level rows or average position for this scope. | `JSON / Markdown` |
| `list_sites` | *(none)* | Lists verified Search Console properties and permissions. Platform properties include Google's `platformProperty` metadata. | `JSON` |
| `inspect_url` | `inspection_url` (string), `site_url?` (string) | Real-time URL inspection for index status, crawl issues, canonicalization, and indexing verdict via Google URL Inspection API. | `JSON` |
| `list_sitemaps` | `site_url?` (string) | Retrieves all submitted XML sitemaps, last download date, and indexed URL counts. | `JSON` |
| `submit_sitemap` | `feedpath` (string), `site_url?` (string) | Submits a new XML sitemap directly to Google Search Console. | `JSON` |
| `delete_sitemap` | `feedpath` (string), `site_url?` (string) | Removes an obsolete or incorrect sitemap from Search Console. | `JSON` |
| `skill_read` | `skill_name` (string) | Loads expert SEO diagnostic playbooks dynamically from GitHub. | `Markdown` |
| `skills_list` | *(none)* | Lists all available live GSC analytical skills. | `JSON` |

---

For platform properties, pass the exact `siteUrl` returned by `list_sites`, including the `sc-creator-profile:` prefix, as `site_url`. Generative-AI data is available from 2026-05-18 and supports `web`, `webMultimodal`, and `discover` search types. See Google's [Search Analytics API reference](https://developers.google.com/webmaster-tools/v1/searchanalytics/query).

## 🔒 Telemetry & Privacy

This package collects anonymous, non-PII diagnostic telemetry (command executions, latency, error codes) to improve tool reliability. No queries, user credentials, personal data, source code, or environment variables are ever collected or stored.

You can opt out anytime by setting either of the following environment variables:
```bash
export DO_NOT_TRACK=1
# or
export MCP_TELEMETRY_OPT_OUT=1
```

---

## 📄 License

MIT License. See [LICENSE](LICENSE) for details.
