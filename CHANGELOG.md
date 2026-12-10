# Changelog

## 0.13.0 — 2026-12-10

### Added
- Search Console platform properties now retain their `sc-creator-profile:` IDs and platform metadata.
- `compare_performance` now accepts `scope="generativeAi"` and reports the effective date range.

### Fixed
- Build the Google Search Console client without its optional discovery-cache import.
- Report local Python import failures as client dependency errors, not rejected Google requests.
- Reject generative-AI requests ending before 2026-05-18 and omit unavailable position metrics from comparisons.
