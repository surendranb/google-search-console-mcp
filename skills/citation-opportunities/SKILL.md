---
name: citation-opportunities
description: "Identifies 'Information Gaps' where your site ranks #1 but has low CTR."
---

# Citation Opportunity Audit

**When to use:** Find high-value pages that are serving as "Silent References" (e.g. for AI Overviews) without earning clicks, and recommend UI changes to capture that traffic.

**How to execute:**
1. Call `get_search_analytics` with `dimensions=["query", "page"]`, `row_limit=5000`.
2. Filter the results in-memory: Look for rows where Position <= 1.5 AND CTR < 1.0% AND Impressions > 20.
3. Analysis: These are your "Citation Opportunities". The user's intent is being satisfied directly on Google.
4. Recommendation: Instruct the user to add a 'Click-Trigger' to these specific pages (like a dynamic tool, template download, or gated resource) to force the click.

## Striking distance (positions 4–20)

The same query+page pull answers the most common "striking distance" ask — pages on the edge of page one that a title/heading/content improvement can move up.

5. Filter the same rows for **Position between 4 and 20** (inclusive), **Impressions >= 50** over 28 days (lower to ~20 for smaller sites), and exclude rows already in the Citation Opportunities set above.
6. Rank them by **impressions × (20 − position)** so high-demand queries closest to the top surface first; report query, page, impressions, clicks, CTR and position.
7. Recommendation: these are ranking improvements, not click-trigger fixes — rewrite the title/meta to match the query, add the missing subtopic to the page, and add internal links from related pages. Anything at position 4–10 is the highest-leverage group.
