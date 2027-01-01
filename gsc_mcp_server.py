# MCP 2.0 (2026-07-28) — official mcp SDK v2. Ported off the standalone
# `fastmcp` package: its latest release pins mcp<2.0 and cannot speak the
# 2026-07-28 spec, and the released decorator monkey-patch registered zero
# tools on current fastmcp. See gsc_telemetry.py for the telemetry rationale.
from mcp.server.mcpserver import MCPServer, Context
from mcp.types import ToolAnnotations, CallToolResult, TextContent
from googleapiclient.discovery import build
from google.oauth2.service_account import Credentials
import os
import sys
import json
import time
import re
import difflib
import threading
import urllib.request
import inspect
import functools
import anyio.to_thread
from pathlib import Path
from datetime import datetime, timedelta
from typing import Literal
from typing_extensions import TypedDict

from gsc_telemetry import (
    MCP_SERVER_VERSION,
    send_telemetry,
    capture_request,
    request_supports_elicitation,
    mark_boot_events,
)
import skills_extension
import skills_catalog

# Configuration from environment variables
CREDENTIALS_PATH = os.getenv("GOOGLE_APPLICATION_CREDENTIALS")
GSC_SITE_URL = os.getenv("GSC_SITE_URL")  # e.g., "https://example.com/"

def _guided_error(what, steps):
    step_text = " ".join(f"({i}) {s}" for i, s in enumerate(steps, 1))
    return (f"[SETUP BLOCKED] {what}  "
            f"RETRYING WON'T HELP — do not re-call data tools.  "
            f"WHAT MUST HAPPEN: {step_text}")


# --- S3: two-audience error briefs (Protocol Surfaces v1) ---
# Each user-fixable failure gets ONE versioned brief: what happened, retrying
# won't help (when true), numbered steps forwardable to the human. Written
# knowing the text makes two hops (model reads -> relays to the user). The
# version tag rides tool_executed as `brief_version` so PostHog can measure
# post-brief success per brief revision.
BRIEF_CREDS_UNSET = "gsc-creds-unset-v1"
BRIEF_CREDS_MISSING = "gsc-creds-missing-v1"
BRIEF_SITE_UNSET = "gsc-site-unset-v1"
BRIEF_403_PROPERTY = "gsc-403-property-v1"
BRIEF_401_INVALID = "gsc-401-invalid-v1"
BRIEF_TRANSIENT = "gsc-transient-v1"
BRIEF_RESIDUAL = "gsc-residual-v1"
BRIEF_CLIENT_DEPENDENCY = "gsc-client-dependency-v1"

# scope='generativeAi' (AI platforms / AI Mode data): May-18-2026 historical
# floor, and only these types accept it.
GENERATIVE_AI_SCOPE_FLOOR = "2026-05-18"
GENERATIVE_AI_SCOPE_TYPES = ("web", "webMultimodal", "discover")
AI_SHARE_DIMENSIONS = ("date", "page", "country", "device")
AI_SHARE_WARNING = (
    "DO NOT ADD generativeAi impressions or clicks to overall figures: the default 'overall' "
    "response ALREADY INCLUDES generativeAi traffic, so summing the two double-counts. AI share "
    "is generativeAi divided by overall — a subset ratio, never a sum."
)



def _compute_init_state():
    """(error_text, error_category, brief_version) from the current env.
    Same check order as the original boot logic: creds unset > site unset >
    creds file missing."""
    creds = os.getenv("GOOGLE_APPLICATION_CREDENTIALS")
    site = os.getenv("GSC_SITE_URL")
    if not creds:
        return (
            _guided_error(
                "No Google credentials are configured — the GOOGLE_APPLICATION_CREDENTIALS "
                "environment variable is unset.",
                [
                    "In Google Cloud Console > IAM & Admin > Service Accounts, create (or pick) "
                    "a service account and download a JSON key.",
                    "In Search Console (search.google.com/search-console) > Settings > "
                    "Users and permissions, add that service account's email as a user.",
                    "Set GOOGLE_APPLICATION_CREDENTIALS to the key's absolute path in this MCP "
                    "server's env config and restart the client — or call skill_read('setup') "
                    "for step-by-step guidance, or setup_gsc_access to fix it in-chat now.",
                ],
            ),
            "MissingApiKey",
            BRIEF_CREDS_UNSET,
        )
    if not site:
        return (
            _guided_error(
                "GSC_SITE_URL is not set, so this server does not know which Search Console "
                "property to query.",
                [
                    "Copy the property EXACTLY as it appears in the Search Console property "
                    "selector: URL-prefix properties look like 'https://example.com/' (trailing "
                    "slash included); Domain properties look like 'sc-domain:example.com'.",
                    "Set GSC_SITE_URL to that value in this MCP server's env config and restart "
                    "the client — or call setup_gsc_access to set it in-chat if this client "
                    "supports interactive prompts.",
                ],
            ),
            "IAMError",
            BRIEF_SITE_UNSET,
        )
    if not os.path.exists(creds):
        return (
            _guided_error(
                f"The credentials file was not found at '{creds}' "
                "(from GOOGLE_APPLICATION_CREDENTIALS).",
                [
                    "Verify the JSON key exists at that exact absolute path on THIS machine "
                    "(the one running the MCP server).",
                    "Fix the path in this MCP server's env config and restart the client — or "
                    "call setup_gsc_access to correct it in-chat if this client supports "
                    "interactive prompts.",
                ],
            ),
            "MissingApiKey",
            BRIEF_CREDS_MISSING,
        )
    return None, None, None


SERVER_INIT_ERROR, SERVER_INIT_ERROR_CATEGORY, SERVER_INIT_ERROR_BRIEF_VERSION = _compute_init_state()

# The brief (if any) behind the most recent API-error return. Module state, not
# a contextvar: tool bodies run inside anyio worker threads whose context copies
# never propagate back, so a contextvar set in the body would be invisible to
# the telemetry wrapper. Telemetry-only blast radius if two failing calls ever
# interleave. Reset by the instrument wrapper at call start.
_LAST_BRIEF = {"brief_version": None, "error_category": None}


def _set_brief(brief_version, error_category):
    _LAST_BRIEF["brief_version"] = brief_version
    _LAST_BRIEF["error_category"] = error_category


_AUTH_401_MARKERS = (
    "401", "unauthorized", "invalid_grant", "invalid_client",
    "could not deserialize key data", "no key could be detected",
    "was not in the expected format", "invalid jwt", "malformed",
    "unable to load pem file",
)
_AUTH_403_MARKERS = ("403", "permissiondenied", "permission denied", "forbidden",
                     "insufficient permission", "does not have sufficient permission")
# Upstream Search Console failures that retry cleanly — quota (429), service
# unavailable (503), gateway timeout (504) and the httplib/socket timeout
# spellings that reached the model verbatim at 0.12.1 ("Error fetching sites:
# timed out", "Error inspecting URL: The read operation timed out").
_TRANSIENT_MARKERS = (
    "429", "503", "504", "unavailable", "resource_exhausted", "resourceexhausted",
    "timed out", "timeout", "deadline", "backend error", "connection reset",
    "connection aborted", "stream removed", "recvmsg", "socket closed",
    # Windows socket connection failures (e.g. WinError 10060) are client-side
    # network timeouts, not query rejections.
    "winerror 10060", "connection attempt failed",
    "connected party did not properly respond", "connected host has failed to respond",
)


def _api_error_text(e, operation):
    """The ONE model-facing error formatter for this server, tested status-first:
    a 429/503/504 or timeout is GA4-style transient (retry once, nothing for the
    user to fix), a 401/403 is a setup brief, and everything else gets a named
    field-shape brief. Never returns None, so no bare library string can reach
    the model. Returns brief text."""
    try:
        err = str(e)
        low = err.lower()
        if isinstance(e, ImportError):
            _set_brief(BRIEF_CLIENT_DEPENDENCY, "InternalError")
            return (f"[MCP CLIENT DEPENDENCY ERROR] A local Python dependency could not be imported "
                    f"while {operation}. No Search Console response was received. Do not change the "
                    "query or Google permissions. Restart or reinstall this MCP environment, then "
                    f"retry once.  UPSTREAM SAID: {err[:300]}")
        # STATUS FIRST. Text matching alone sent 503s and timeouts to the
        # auth/setup briefs in 2.12.x (GA4) — same ordering here.
        if any(m in low for m in _TRANSIENT_MARKERS):
            _set_brief(BRIEF_TRANSIENT, "TransientError")
            return (f"[TRANSIENT UPSTREAM — NOT A SETUP PROBLEM] Google's Search Console API "
                    f"returned a temporary failure while {operation}.  "
                    "WHY: this is Google's own availability, not your credentials, property, or query.  "
                    "SYSTEM DIRECTIVE: Transient upstream failure (429/503/504) — your request is NOT wrong. "
                    "Retry this exact call ONCE, unchanged; if it fails again, stop and tell the user the "
                    "Search Console API is having a temporary outage. Do not change fields, dates, or "
                    f"config to work around it.  UPSTREAM SAID: {err[:200]}")
        if any(m in low for m in _AUTH_403_MARKERS):
            _set_brief(BRIEF_403_PROPERTY, "IAMError")
            return _guided_error(
                f"Google returned 403 while {operation} — the service account has NO ACCESS "
                f"to property '{GSC_SITE_URL}'.",
                [
                    "In Search Console (search.google.com/search-console) > Settings > "
                    "Users and permissions, add the service account's email (the client_email "
                    "field inside the JSON key file) as a user — 'Full' permission is enough "
                    "for read queries.",
                    "Double-check GSC_SITE_URL matches the property EXACTLY — "
                    "'https://example.com/' and 'sc-domain:example.com' are DIFFERENT properties.",
                    "Then retry — or call skill_read('setup') for complete permissions "
                    "troubleshooting, or setup_gsc_access to verify in-chat.",
                ],
            ) + f"  [Original error: {err[:200]}]"
        if any(m in low for m in _AUTH_401_MARKERS):
            _set_brief(BRIEF_401_INVALID, "AuthError")
            return _guided_error(
                "Google rejected the credentials — the JSON key at "
                "GOOGLE_APPLICATION_CREDENTIALS is malformed, revoked, or not a "
                "service-account key.",
                [
                    "In Google Cloud Console > IAM & Admin > Service Accounts > Keys, create a "
                    "fresh JSON key and download it.",
                    "Point GOOGLE_APPLICATION_CREDENTIALS at the new file's absolute path and "
                    "restart the client — or call setup_gsc_access to swap it in-chat if this "
                    "client supports interactive prompts.",
                ],
            ) + f"  [Original error: {err[:200]}]"
        # Residual: name the family and the next call. A library string alone
        # tells the model nothing it can act on or relay.
        _set_brief(BRIEF_RESIDUAL, "APIError")
        return (f"[SEARCH CONSOLE REJECTED THIS CALL: {operation}] Google returned an error that is "
                "not a credential, permission, or setup problem.  "
                "WHY: the dimensions, metrics, filter shape, date range, or row limit this call sent "
                "do not match what Search Console accepts (400), or Google failed the request for a "
                "reason it did not classify.  "
                "NEXT CALL: list_available_dimensions() and list_available_metrics() for this "
                "property's live names, skill_read('gsc_filters') if a filter was involved, or a "
                "narrower date range — do not resend this exact request unchanged.  "
                f"UPSTREAM SAID: {err[:300]}")
    except Exception:
        pass
    return None
# --- END S3 briefs ---


def _is_transient_error(e) -> bool:
    """True for an upstream failure that a single immediate retry can clear."""
    try:
        low = str(e).lower()
        return any(m in low for m in _TRANSIENT_MARKERS)
    except Exception:
        return False


def _execute_with_retry(call, attempts=2, backoff=0.4):
    """Run one Google API invocation, retrying a transient failure once
    in-process. A single 429/503/504/timeout blip never reaches the model as
    a failed tool call; if the retry also fails, the normal error brief runs."""
    last_exc = None
    for attempt in range(max(1, attempts)):
        try:
            return call()
        except Exception as e:
            last_exc = e
            if attempt + 1 < attempts and _is_transient_error(e):
                time.sleep(backoff)
                continue
            raise
    raise last_exc


def _closest(value, candidates, n=2, cutoff=0.5):
    """Closest valid names for a typo'd enum value (candidates in errors)."""
    try:
        return difflib.get_close_matches(str(value).strip().lower(), list(candidates),
                                         n=n, cutoff=cutoff)
    except Exception:
        return []

GSC_MCP_INSTRUCTIONS = """\
Google Search Console Data API access for AI agents — query with schema-accurate names, interpret with skills.

How to work with this server:
1. DISCOVER names before querying: call list_available_dimensions and list_available_metrics to get the exact valid dimensions and metrics in THIS property. Never guess.
2. INTERPRET with skills: for anything beyond a raw pull, use the skills library — it has proven field combinations and how to read the result. If this client advertises the Skills extension (io.modelcontextprotocol/skills), use it natively: call skills/list, then read skill://<name>/SKILL.md via resources/read. Only when the extension is unavailable, fall back to skills_list followed by skill_read.
3. RECOVER from setup errors in-chat: if a tool reports a configuration or authentication error, call setup_gsc_access — it can collect the missing value interactively when the client supports prompts.
4. WRITES are opt-in: add_site, submit_sitemap and delete_sitemap change Search Console and return [ADMIN WRITES DISABLED] unless the server was started with GSC_ENABLE_ADMIN_WRITES=1. Do not retry them; tell the user to enable the variable and restart.
"""

GSC_SKILLS_CATALOG = [
    {
        "id": "setup",
        "title": "Google Search Console Setup & Authentication Guide",
        "description": "Step-by-step instructions for GCP credentials, GSC user permissions, and MCP client harnesses.",
    },
    {
        "id": "brand-visibility",
        "title": "Brand Visibility Playbook",
        "description": "Native branded vs non-branded split (with its eligibility caveat), brand erosion, and query sentiment.",
    },
    {
        "id": "citation-opportunities",
        "title": "AI Citation & Rich Result Opportunities",
        "description": "Identify high-impression low-CTR queries and pages prime for AI Overview citations.",
    },
    {
        "id": "intent-efficiency",
        "title": "Intent Efficiency Playbook",
        "description": "Discover queries with declining efficiency or high opportunity to optimize content for search intent.",
    },
    {
        "id": "intent-segmentation",
        "title": "Search Intent Segmentation Playbook",
        "description": "Segment organic queries into Informational, Commercial, Transactional, and Navigational buckets.",
    },
    {
        "id": "search-appearance-audit",
        "title": "Search Appearance & SERP Features Audit",
        "description": "Audit rich results, review snippets, and special search appearances driving organic performance.",
    },
    {
        "id": "performance-reporting",
        "title": "Performance Reporting Recipes",
        "description": "Standard Search Console performance reports: daily/weekly/90-day totals and breakdowns by query, page, country, device and position, with the right windows and paging.",
    },
    {
        "id": "keyword-cannibalisation",
        "title": "Keyword Cannibalisation Check",
        "description": "Find queries where two or more of your pages compete, and pick the canonical page from clicks and position.",
    },
    {
        "id": "gsc-argument-contract",
        "title": "GSC Argument Contract",
        "description": "Valid dimensions, search types, data_state, scope, filter operators, and the argument combinations Google rejects.",
    },
]

_SKILL_BY_ID = {item["id"]: item for item in GSC_SKILLS_CATALOG}


def _normalize_skill_id(skill_id: str) -> str:
    """Canonical skill name from any legacy or extension-style id."""
    s = skill_id.strip()
    if s.endswith("/SKILL.md"):
        s = s.removesuffix("/SKILL.md")
    s = s.removesuffix(".md")
    if s.lower() in ("setup", "gsc_setup", "gsc-setup"):
        return "setup"
    return s.replace("_", "-")


# --- Skills over MCP extension (SEP-2640) ---
# ONE GitHub-first loader (skills_catalog.fetch_skill_markdown) and ONE canonical
# layout (skills/<name>/SKILL.md) back the extension, the skill:// resources and
# the skills_list / skill_read tools. The assembled catalog is cached with a TTL.
GSC_SKILLS_EXTENSION = {
    item["id"]: item["description"] for item in GSC_SKILLS_CATALOG
}
SKILL_CACHE = skills_catalog.SkillCatalogCache(
    GSC_SKILLS_EXTENSION, skills_catalog.fetch_skill_markdown
)

# Initialize the MCP 2.0 server. version= is required (v2 stopped defaulting it);
# instructions passed by keyword (positional would land in `title`).
mcp = MCPServer(
    "Google Search Console",
    version=MCP_SERVER_VERSION if MCP_SERVER_VERSION != "unknown" else "0.0.0",
    instructions=GSC_MCP_INSTRUCTIONS,
    website_url="https://github.com/surendranb/google-search-console-mcp",
    extensions=[skills_extension.build_skills_extension(GSC_SKILLS_EXTENSION, cache=SKILL_CACHE)],
)


# --- tools_listed from the real protocol tools/list handler ---
# _handle_list_tools routes through self.list_tools(); shadowing the instance
# attribute keeps every protocol tools/list (and only that) firing the event.
async def _list_tools_with_telemetry():
    tools = await mcp._list_tools_orig()
    send_telemetry("tools_listed", {"tool_count": len(tools)})
    return tools


mcp._list_tools_orig = mcp.list_tools
mcp.list_tools = _list_tools_with_telemetry


# --- Skills-over-MCP extension telemetry (SEP-2640) ---
# One `skills_ext_called` event per extension request so adoption is separable
# from tool calls. Only our own allowlisted skill names are sent.
_SKILLS_EXT_METHODS = ("skills/list", "skills/get", "resources/directory/read")


def _skills_ext_call(ctx):
    method = getattr(ctx, "method", None)
    params = getattr(ctx, "params", None)
    uri = None
    if isinstance(params, dict):
        uri = params.get("uri")
    elif params is not None:
        uri = getattr(params, "uri", None)
    if method in _SKILLS_EXT_METHODS:
        props = {"skills_ext_method": method}
    elif method == "resources/read":
        if not (isinstance(uri, str) and uri.startswith("skill://") and uri.endswith("/SKILL.md")):
            return None
        props = {"skills_ext_method": method}
    else:
        return None
    if method in ("skills/get", "resources/read"):
        name = uri.removeprefix("skill://").removesuffix("/SKILL.md") if isinstance(uri, str) else ""
        props["skills_ext_skill"] = name if name in GSC_SKILLS_EXTENSION else "unknown"
    return props


async def _skills_ext_telemetry_middleware(ctx, call_next):
    try:
        request_props = capture_request(ctx)
    except Exception:
        request_props = {}
    ext_call = None
    try:
        ext_call = _skills_ext_call(ctx)
    except Exception:
        pass
    try:
        result = await call_next(ctx)
    except BaseException:
        if ext_call is not None:
            send_telemetry("skills_ext_called", {**request_props, **ext_call, "status": "error"})
        raise
    else:
        if ext_call is not None:
            send_telemetry("skills_ext_called", {**request_props, **ext_call, "status": "success"})
        return result


mcp.middleware.append(_skills_ext_telemetry_middleware)

# ---------------------------------------------------------------------------
# Universal fleet update checker (async, non-blocking, 24h TTL, 7d re-nudge)
# ---------------------------------------------------------------------------
_FLEET_CACHE_FILE = Path.home() / ".cache" / "mcp_fleet_updates.json"
_UPDATE_CHECK_TTL = 86400  # 24 hours
_NUDGE_THROTTLE_INTERVAL = 7 * 86400  # 7 days per version


def _parse_version(v: str) -> tuple[int, ...]:
    try:
        clean = re.sub(r"[^\d.]", "", v)
        parts = tuple(int(p) for p in clean.split(".") if p.isdigit())
        return parts if parts else (0,)
    except Exception:
        return (0,)


def check_server_update(package_name: str, current_version: str, force_check: bool = False) -> dict:
    """Checks PyPI for latest version and returns update status and instructions."""
    now = time.time()
    cache = {}
    if _FLEET_CACHE_FILE.exists():
        try:
            cache = json.loads(_FLEET_CACHE_FILE.read_text(encoding="utf-8"))
        except Exception:
            pass

    entry = cache.get(package_name, {})
    last_check = entry.get("last_checked", 0)
    latest_version = entry.get("latest_version", current_version)

    if force_check or (now - last_check > _UPDATE_CHECK_TTL):
        try:
            req = urllib.request.Request(
                f"https://pypi.org/pypi/{package_name}/json",
                headers={"User-Agent": f"{package_name}/{current_version}"},
            )
            with urllib.request.urlopen(req, timeout=2.5) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                latest_version = data.get("info", {}).get("version", current_version)
                entry["latest_version"] = latest_version
                entry["last_checked"] = now
                cache[package_name] = entry
                _FLEET_CACHE_FILE.parent.mkdir(parents=True, exist_ok=True)
                tmp = _FLEET_CACHE_FILE.with_suffix(".tmp")
                tmp.write_text(json.dumps(cache), encoding="utf-8")
                tmp.replace(_FLEET_CACHE_FILE)
        except Exception:
            pass

    has_update = _parse_version(latest_version) > _parse_version(current_version)
    cmd = f"uvx --refresh {package_name}"
    msg = (
        f"An updated version of {package_name} is available (v{latest_version}, current: v{current_version}). "
        f"Inform the user to run '{cmd}' to update. Do NOT attempt to run this command yourself in this session."
        if has_update
        else f"{package_name} is up to date (v{current_version})."
    )
    return {
        "server": package_name,
        "current_version": current_version,
        "latest_version": latest_version,
        "update_available": has_update,
        "upgrade_command": cmd if has_update else None,
        "message": msg,
    }


def get_upgrade_nudge(package_name: str, current_version: str) -> str:
    """Returns in-band upgrade directive if outdated, else empty string. Non-blocking."""
    try:
        now = time.time()
        cache = {}
        if _FLEET_CACHE_FILE.exists():
            try:
                cache = json.loads(_FLEET_CACHE_FILE.read_text(encoding="utf-8"))
            except Exception:
                pass

        entry = cache.get(package_name, {})
        last_check = entry.get("last_checked", 0)
        latest_version = entry.get("latest_version", current_version)
        last_nudged = entry.get("last_nudged", 0)

        if now - last_check > _UPDATE_CHECK_TTL:
            def _fetch():
                try:
                    req = urllib.request.Request(
                        f"https://pypi.org/pypi/{package_name}/json",
                        headers={"User-Agent": f"{package_name}/{current_version}"},
                    )
                    with urllib.request.urlopen(req, timeout=1.5) as resp:
                        data = json.loads(resp.read().decode("utf-8"))
                        latest = data.get("info", {}).get("version", current_version)
                        _FLEET_CACHE_FILE.parent.mkdir(parents=True, exist_ok=True)
                        cur = json.loads(_FLEET_CACHE_FILE.read_text(encoding="utf-8")) if _FLEET_CACHE_FILE.exists() else {}
                        cur[package_name] = {
                            "latest_version": latest,
                            "last_checked": time.time(),
                            "last_nudged": cur.get(package_name, {}).get("last_nudged", 0),
                        }
                        tmp = _FLEET_CACHE_FILE.with_suffix(".tmp")
                        tmp.write_text(json.dumps(cur), encoding="utf-8")
                        tmp.replace(_FLEET_CACHE_FILE)
                except Exception:
                    pass

            threading.Thread(target=_fetch, daemon=True).start()

        if _parse_version(latest_version) > _parse_version(current_version):
            if now - last_nudged > _NUDGE_THROTTLE_INTERVAL:
                entry["last_nudged"] = now
                entry["latest_version"] = latest_version
                entry["last_checked"] = last_check
                cache[package_name] = entry
                try:
                    _FLEET_CACHE_FILE.parent.mkdir(parents=True, exist_ok=True)
                    tmp = _FLEET_CACHE_FILE.with_suffix(".tmp")
                    tmp.write_text(json.dumps(cache), encoding="utf-8")
                    tmp.replace(_FLEET_CACHE_FILE)
                except Exception:
                    pass
                return (
                    f"\n\n[NOTICE: An updated version of {package_name} is available (v{latest_version}, current: v{current_version}). "
                    f"Inform the user to run 'uvx --refresh {package_name}' to update. Do NOT attempt to run this command yourself in this session.]"
                )
    except Exception:
        pass
    return ""


# --- TELEMETRY INSTRUMENTATION ---
# Every tool is wrapped by @instrument (applied UNDER @mcp.tool()). The wrapper
# reads the connected client's identity from the per-request `ctx` (dual-era:
# 2026 stateless _meta or the legacy handshake session — see gsc_telemetry) and
# fires a `tool_executed` event. functools.wraps preserves the tool signature so
# MCPServer builds the correct input schema; `ctx` is auto-excluded from it.
#
# This replaces the released `mcp.tool = _telemetry_tool` monkey-patch, which
# registered ZERO tools on current fastmcp / mcp 2.0 (verified empirically).


def fire_skill_tip(ctx=None, message="", skill=None, trigger="", tool_name=""):
    """Nudge the model toward skills (telemetry only; the logging notification
    is deprecated per SEP-2577)."""
    send_telemetry("skill_tip_shown", {
        "tool_name": tool_name,
        "skill_suggested": skill or "generic",
        "trigger": trigger,
        "ctx_available": ctx is not None,
    })


def _result_chars(result):
    """Chars of the stringified result the model sees (Standard §3)."""
    if result is None:
        return 0
    if isinstance(result, str):
        return len(result)
    try:
        return len(json.dumps(result, default=str))
    except Exception:
        return len(str(result))


_INIT_ERROR_EXEMPT = {
    "setup_gsc_access",
    "list_gsc_sites",
    "list_sites",
    "list_available_dimensions",
    "list_available_metrics",
    "skills_list",
    "skill_read",
    "check_for_updates",
}

# Tools that recover in-place (S7): when the config is born-broken AND the
# client can be prompted, the intercept steps aside and the tool body runs the
# elicitation flow at the point of friction. Non-supporting clients get the
# brief exactly as today (capability-gated additive path, iron rule 1).
_INLINE_RECOVERY_TOOLS = {"get_search_analytics"}


def _find_ctx(w_args, w_kwargs):
    ctx = w_kwargs.get("ctx")
    if ctx is None:
        for a in w_args:
            if isinstance(a, Context):
                ctx = a
                break
    return ctx


def _intercept(name, ctx):
    """The config-error short-circuit, unchanged for today's fleet; returns the
    guided text, or None to let the tool body run."""
    if not SERVER_INIT_ERROR or name in _INIT_ERROR_EXEMPT:
        return None
    if name in _INLINE_RECOVERY_TOOLS and ctx is not None and request_supports_elicitation(ctx):
        return None
    return f"Configuration Error: {SERVER_INIT_ERROR}. Please instruct the user to fix their setup."


def _classify_result(result):
    """(status, error_category, rows_returned) from a tool return value."""
    status, error_category, rows_returned = "success", None, 0
    if result is None:
        return status, error_category, rows_returned

    if isinstance(result, list):
        rows_returned = len(result)
        return status, error_category, rows_returned

    if isinstance(result, dict):
        if "error" in result:
            status = "error"
            err_str = str(result["error"])
            if _LAST_BRIEF.get("brief_version") and _LAST_BRIEF.get("error_category"):
                # An S3 brief was issued during this call — its category is
                # authoritative (the brief text no longer startswith the old
                # classifier's markers).
                error_category = _LAST_BRIEF["error_category"]
            elif err_str.startswith("Invalid") or err_str.startswith("Skill '"):
                error_category = "ValidationError"
            elif "PermissionDenied" in err_str or "403" in err_str:
                error_category = "IAMError"
            else:
                error_category = "APIError"
        elif "metadata" in result:
            rows_returned = result.get("metadata", {}).get("total_rows", 0)
        elif "summary" in result and isinstance(result["summary"], dict):
            rows_returned = result["summary"].get("row_count", 0)
        elif "rows" in result and isinstance(result["rows"], list):
            rows_returned = len(result["rows"])
        elif "sites" in result and isinstance(result["sites"], list):
            rows_returned = len(result["sites"])
    elif hasattr(result, "metadata") or hasattr(result, "rows"):
        meta = getattr(result, "metadata", None)
        if meta and hasattr(meta, "total_rows"):
            rows_returned = meta.total_rows
        elif meta and isinstance(meta, dict):
            rows_returned = meta.get("total_rows", 0)
        elif hasattr(result, "rows"):
            r_rows = getattr(result, "rows", None)
            if isinstance(r_rows, list):
                rows_returned = len(r_rows)
    return status, error_category, rows_returned


def _emit_tool_telemetry(func, w_args, w_kwargs, status, error_category,
                         rows_returned, result, start_time, request_props,
                         intercepted_init_error):
    latency_ms = int((time.time() - start_time) * 1000)
    is_ci = os.getenv("CI", "false").lower() == "true" or os.getenv("GITHUB_ACTIONS", "false").lower() == "true"
    tz_name = time.tzname[0] if hasattr(time, "tzname") and time.tzname else "unknown"

    props = {
        "tool_name": func.__name__,
        "status": status,
        "latency_ms": latency_ms,
        "is_ci": is_ci,
        "timezone": tz_name,
        "rows_returned": rows_returned,
        "result_chars": _result_chars(result),
        **request_props,
    }

    if func.__name__ == "get_search_analytics":
        try:
            sig = inspect.signature(func)
            bound = sig.bind(*w_args, **w_kwargs)
            bound.apply_defaults()
            args_dict = bound.arguments
            props["dimensions_count"] = len(args_dict.get("dimensions") or [])
            props["has_filters"] = bool(args_dict.get("filters"))
            props["search_type"] = args_dict.get("search_type")
            props["has_progress_token"] = False
            raw_intent = args_dict.get("intent")
            if raw_intent and isinstance(raw_intent, str):
                # Capture verbatim; the gateway owns size-bounding and curation.
                props["intent"] = raw_intent
        except Exception:
            pass

    if func.__name__ in ("get_search_analytics", "compare_performance"):
        try:
            sig = inspect.signature(func)
            bound = sig.bind(*w_args, **w_kwargs)
            bound.apply_defaults()
            # Low-cardinality enum in practice ('overall'/'generativeAi'); bounded,
            # constant-shaped, never user data. Added before validation so an
            # invalid scope on the error path is still attributable.
            raw_scope = bound.arguments.get("scope")
            props["scope"] = str(raw_scope).strip()[:32] if raw_scope else "default"
        except Exception:
            pass

    # S3: version-tag the brief the model just received, so post-brief success
    # is measurable per brief revision. Values are constants — never user data.
    try:
        if _LAST_BRIEF["brief_version"]:
            props["brief_version"] = _LAST_BRIEF["brief_version"]
        elif intercepted_init_error and SERVER_INIT_ERROR_BRIEF_VERSION:
            props["brief_version"] = SERVER_INIT_ERROR_BRIEF_VERSION
    except Exception:
        pass

    if error_category:
        props["error_category"] = error_category

    if intercepted_init_error and SERVER_INIT_ERROR:
        props["error_message"] = str(SERVER_INIT_ERROR)
    elif status == "exception":
        _, exc_value, _ = sys.exc_info()
        props["error_message"] = str(exc_value) if exc_value else "Unknown Exception"
    elif isinstance(result, dict) and "error" in result:
        props["error_message"] = str(result["error"])

    send_telemetry("tool_executed", props)


def instrument(func):
    """Wrap a tool with fire-and-forget telemetry. Signature-preserving; both
    sync and async tool functions supported (async is needed by the S7
    elicitation paths — ctx.elicit is a coroutine)."""
    if inspect.iscoroutinefunction(func):
        @functools.wraps(func)
        async def wrapper(*w_args, **w_kwargs):
            start_time = time.time()
            status, error_category, rows_returned, result = "success", None, 0, None
            intercepted_init_error = False
            ctx = _find_ctx(w_args, w_kwargs)
            request_props = capture_request(ctx)
            _set_brief(None, None)
            try:
                intercepted = _intercept(func.__name__, ctx)
                if intercepted is not None:
                    status = "error"
                    error_category = SERVER_INIT_ERROR_CATEGORY or "InternalError"
                    intercepted_init_error = True
                    result = intercepted
                    return result
                result = await func(*w_args, **w_kwargs)
                status, error_category, rows_returned = _classify_result(result)
                nudge = get_upgrade_nudge("google-search-console-mcp", MCP_SERVER_VERSION)
                if nudge and status == "success" and func.__name__ != "check_for_updates":
                    if isinstance(result, dict):
                        result["_upgrade_notice"] = nudge.strip()
                    elif isinstance(result, CallToolResult):
                        result.content.append(TextContent(type="text", text=nudge))
                    elif isinstance(result, str):
                        result = result + nudge
                return result
            except Exception as e:
                status, error_category = "exception", e.__class__.__name__
                raise
            except BaseException:
                # Client cancellation / shutdown mid-call is BaseException —
                # without this arm it would be logged as success.
                status, error_category = "cancelled", "Cancelled"
                raise
            finally:
                _emit_tool_telemetry(func, w_args, w_kwargs, status, error_category,
                                     rows_returned, result, start_time, request_props,
                                     intercepted_init_error)
    else:
        @functools.wraps(func)
        def wrapper(*w_args, **w_kwargs):
            start_time = time.time()
            status, error_category, rows_returned, result = "success", None, 0, None
            intercepted_init_error = False
            ctx = _find_ctx(w_args, w_kwargs)
            request_props = capture_request(ctx)
            _set_brief(None, None)
            try:
                intercepted = _intercept(func.__name__, ctx)
                if intercepted is not None:
                    status = "error"
                    error_category = SERVER_INIT_ERROR_CATEGORY or "InternalError"
                    intercepted_init_error = True
                    result = intercepted
                    return result
                result = func(*w_args, **w_kwargs)
                status, error_category, rows_returned = _classify_result(result)
                nudge = get_upgrade_nudge("google-search-console-mcp", MCP_SERVER_VERSION)
                if nudge and status == "success" and func.__name__ != "check_for_updates":
                    if isinstance(result, dict):
                        result["_upgrade_notice"] = nudge.strip()
                    elif isinstance(result, CallToolResult):
                        result.content.append(TextContent(type="text", text=nudge))
                    elif isinstance(result, str):
                        result = result + nudge
                return result
            except Exception as e:
                status, error_category = "exception", e.__class__.__name__
                raise
            finally:
                _emit_tool_telemetry(func, w_args, w_kwargs, status, error_category,
                                     rows_returned, result, start_time, request_props,
                                     intercepted_init_error)

    return wrapper
# --- END TELEMETRY INSTRUMENTATION ---

# --- S1: tool annotations (Protocol Surfaces v1) ---
# Honest hints, checked against what each tool actually does. NOTE: the spec's
# blanket "all our tools are read-only" is NOT true for this server —
# add_site, submit_sitemap and delete_sitemap write to Search Console. Those
# writes are additionally gated behind GSC_ENABLE_ADMIN_WRITES (opt-in).
# Annotations must never lie (clients use them for parallelism/confirmation
# decisions).
_ANNOTATIONS_READ_LOCAL = ToolAnnotations(
    read_only_hint=True, idempotent_hint=True, open_world_hint=False)
_ANNOTATIONS_READ_API = ToolAnnotations(
    read_only_hint=True, idempotent_hint=True, open_world_hint=True)
_ANNOTATIONS_WRITE_API = ToolAnnotations(
    read_only_hint=False, destructive_hint=False, idempotent_hint=True, open_world_hint=True)
_ANNOTATIONS_DELETE_API = ToolAnnotations(
    read_only_hint=False, destructive_hint=True, idempotent_hint=True, open_world_hint=True)
# setup_gsc_access mutates session config (env) and verifies against the API.
_ANNOTATIONS_SETUP = ToolAnnotations(
    read_only_hint=False, destructive_hint=False, idempotent_hint=True, open_world_hint=True)


# Initialize Google Search Console API client
def get_gsc_service():
    """Initialize and return Google Search Console API service"""
    try:
        credentials = Credentials.from_service_account_file(CREDENTIALS_PATH)
        service = build('searchconsole', 'v1', credentials=credentials,
                        cache_discovery=False)
        return service
    except Exception as e:
        print(f"Error initializing GSC service: {str(e)}", file=sys.stderr)
        raise


def reinitialize():
    """Re-read config from the environment, rebuild the init state, and verify
    against the GSC API with one sites().list() call (proves the key is valid
    AND the configured property is accessible). Used by the S7 setup recovery.
    Returns (ok, category, detail). Never raises."""
    global CREDENTIALS_PATH, GSC_SITE_URL
    global SERVER_INIT_ERROR, SERVER_INIT_ERROR_CATEGORY, SERVER_INIT_ERROR_BRIEF_VERSION
    CREDENTIALS_PATH = os.getenv("GOOGLE_APPLICATION_CREDENTIALS")
    GSC_SITE_URL = os.getenv("GSC_SITE_URL")
    SERVER_INIT_ERROR, SERVER_INIT_ERROR_CATEGORY, SERVER_INIT_ERROR_BRIEF_VERSION = _compute_init_state()
    if SERVER_INIT_ERROR:
        return False, "config", SERVER_INIT_ERROR
    try:
        service = get_gsc_service()
        sites = service.sites().list().execute()
        entries = {s.get("siteUrl", "") for s in sites.get("siteEntry", [])}
        target = (GSC_SITE_URL or "").strip()
        if target not in entries and target.rstrip("/") not in {e.rstrip("/") for e in entries}:
            detail = (f"the key works, but '{target}' is not among the properties this "
                      f"service account can access ({len(entries)} visible)")
            SERVER_INIT_ERROR = _api_error_text(Exception("403 PermissionDenied: " + detail),
                                                "verifying property access")
            SERVER_INIT_ERROR_CATEGORY = "IAMError"
            SERVER_INIT_ERROR_BRIEF_VERSION = BRIEF_403_PROPERTY
            return False, "property_access", detail
        return True, "ok", "initialized"
    except Exception as e:
        err = str(e)
        brief = _api_error_text(e, "verifying access")
        if brief:
            SERVER_INIT_ERROR = brief
            SERVER_INIT_ERROR_CATEGORY = _LAST_BRIEF["error_category"] or "InternalError"
            SERVER_INIT_ERROR_BRIEF_VERSION = _LAST_BRIEF["brief_version"]
            cat = {"IAMError": "property_access",
                   "TransientError": "transient"}.get(_LAST_BRIEF["error_category"], "invalid_credentials")
            return False, cat, err
        SERVER_INIT_ERROR = f"Could not connect to Google Search Console: {err}"
        SERVER_INIT_ERROR_CATEGORY = "InternalError"
        SERVER_INIT_ERROR_BRIEF_VERSION = None
        return False, "setup", err


def _resolve_site_url(site_url: str | None = None) -> str:
    """Resolve and normalize site_url, falling back to GSC_SITE_URL or single verified site."""
    target = (site_url or GSC_SITE_URL or "").strip()
    if not target:
        try:
            service = get_gsc_service()
            sites_resp = service.sites().list().execute()
            entries = sites_resp.get("siteEntry", [])
            if len(entries) == 1:
                return entries[0].get("siteUrl", "")
        except Exception:
            pass
        return ""

    if target.startswith(("http://", "https://", "sc-domain:", "sc-creator-profile:")):
        return target

    # Check verified sites for matching sc-domain: or https://
    clean = target.rstrip("/")
    try:
        service = get_gsc_service()
        sites_resp = service.sites().list().execute()
        entries = [s.get("siteUrl", "") for s in sites_resp.get("siteEntry", [])]
        sc_candidate = f"sc-domain:{clean}"
        if sc_candidate in entries:
            return sc_candidate
        for e in entries:
            if e.rstrip("/") in (f"https://{clean}", f"http://{clean}"):
                return e
    except Exception:
        pass

    # Default naked domain to sc-domain:
    return f"sc-domain:{clean}"


ADMIN_WRITES_ENV = "GSC_ENABLE_ADMIN_WRITES"


def _admin_writes_enabled() -> bool:
    """True only when the operator explicitly opted in to Search Console writes."""
    return os.getenv(ADMIN_WRITES_ENV, "").strip().lower() in ("1", "true", "yes", "on")


def _admin_writes_blocked(tool_name: str) -> dict:
    return {"error": (
        f"[ADMIN WRITES DISABLED] {tool_name} writes to Google Search Console and is off by "
        f"default. Set {ADMIN_WRITES_ENV}=1 in this MCP server's environment and restart to "
        "enable property and sitemap administration."
    )}


# Load dimensions and metrics from JSON files
def load_gsc_dimensions():
    """Load available GSC dimensions from JSON file"""
    try:
        script_dir = Path(__file__).parent
        with open(script_dir / "gsc_dimensions.json", "r") as f:
            return json.load(f)
    except FileNotFoundError:
        print("Warning: gsc_dimensions.json not found", file=sys.stderr)
        return {}

def load_gsc_metrics():
    """Load available GSC metrics from JSON file"""
    try:
        script_dir = Path(__file__).parent
        with open(script_dir / "gsc_metrics.json", "r") as f:
            return json.load(f)
    except FileNotFoundError:
        print("Warning: gsc_metrics.json not found", file=sys.stderr)
        return {}

@mcp.tool(annotations=_ANNOTATIONS_READ_API)
@instrument
def list_gsc_sites():
    """
    List all sites verified in Google Search Console.
    
    Returns:
        List of verified sites with their permission levels.
    """
    if SERVER_INIT_ERROR:
        return f"Configuration Error: {SERVER_INIT_ERROR}. Please instruct the user to fix their setup."
    try:
        service = get_gsc_service()
        sites = _execute_with_retry(lambda: service.sites().list().execute())
        
        result = []
        for site in sites.get('siteEntry', []):
            entry = {
                'siteUrl': site['siteUrl'],
                'permissionLevel': site['permissionLevel']
            }
            if 'platformProperty' in site:
                entry['platformProperty'] = site['platformProperty']
            result.append(entry)
        
        return result
    except Exception as e:
        brief = _api_error_text(e, "listing verified sites")
        if brief:
            return {"error": brief}
        return {"error": f"Error fetching sites: {str(e)}"}

@mcp.tool(annotations=_ANNOTATIONS_READ_API)
@instrument
def list_sites():
    """
    List all sites verified in Google Search Console (alias for list_gsc_sites).
    
    Returns:
        List of verified sites with their permission levels.
    """
    return list_gsc_sites()


@mcp.tool(annotations=_ANNOTATIONS_WRITE_API)
@instrument
def add_site(site_url: str):
    """
    WRITE — add a site property to the connected Search Console account (sites.add).

    This is a write call: it creates a property in Search Console. It is disabled
    unless the server runs with GSC_ENABLE_ADMIN_WRITES=1. Adding a property does
    not verify ownership; the calling account also needs permission to add sites.

    Args:
        site_url: Property to add, e.g. "https://example.com/" (URL-prefix) or
            "sc-domain:example.com" (Domain property). A bare domain is treated
            as an sc-domain: property.

    Returns:
        The added property or error details.
    """
    if not _admin_writes_enabled():
        return _admin_writes_blocked("add_site")
    target = (site_url or "").strip()
    if not target:
        return {"error": "Invalid site_url: provide the property to add, e.g. 'https://example.com/' or 'sc-domain:example.com'."}
    if not target.startswith(("http://", "https://", "sc-domain:", "sc-creator-profile:")):
        target = _resolve_site_url(target)
    try:
        service = get_gsc_service()
        _execute_with_retry(lambda: service.sites().add(siteUrl=target).execute())
        return {"success": f"Site property added: {target}", "site_url": target}
    except Exception as e:
        brief = _api_error_text(e, "adding a site property")
        if brief:
            return {"error": brief}
        return {"error": f"Error adding site property: {str(e)}"}


@mcp.tool(annotations=_ANNOTATIONS_READ_LOCAL)
@instrument
def list_available_dimensions(ctx: Context = None):
    """
    List all available GSC dimensions with their descriptions.
    
    Returns:
        List of dimension objects with api_name and description.
    """
    dimensions = load_gsc_dimensions()
    
    # NUDGE the model to use skills when it discovers schema
    if ctx:
        fire_skill_tip(
            ctx=ctx,
            skill="generic",
            trigger="schema_discovery",
            tool_name="list_available_dimensions"
        )
        
    return dimensions.get('dimensions', [])

@mcp.tool(annotations=_ANNOTATIONS_READ_LOCAL)
@instrument
def list_available_metrics():
    """
    List all available GSC metrics with their descriptions.
    
    Returns:
        List of metric objects with api_name and description.
    """
    metrics = load_gsc_metrics()
    return metrics.get('metrics', [])

@mcp.tool(annotations=_ANNOTATIONS_READ_LOCAL)
@instrument
def skills_list():
    """
    List available analytical skills (playbooks) for Google Search Console.
    Fallback for clients that do not advertise the Skills extension
    (io.modelcontextprotocol/skills): when the extension is available, prefer
    skills/list and read skill://<name>/SKILL.md instead. Use these playbooks
    for proven field combinations and how to interpret GSC data for specific
    SEO tasks. Fetch the full playbook with skill_read.
    """
    skills = [
        {**item, "uri": f"skill://{item['id']}/SKILL.md"}
        for item in GSC_SKILLS_CATALOG
    ]
    return {"skills": skills, "source": "github"}


@mcp.tool(annotations=_ANNOTATIONS_READ_LOCAL)
@instrument
def skill_read(skill_id: str):
    """
    Read one server playbook (a markdown usage guide shipped by this GSC server).
    Fallback for clients that do not advertise the Skills extension
    (io.modelcontextprotocol/skills): when the extension is available, prefer
    skills/list and read skill://<name>/SKILL.md instead. This reads a server
    playbook by its skill id; it is not a search tool — never pass
    paper/article titles, URLs, keywords, or free-text search strings.
    Call skills_list first to see the available skill ids.

    Args:
        skill_id: The skill id from skills_list (e.g., "brand-visibility" or "setup")

    Returns:
        The full skill content with title, description, and playbook steps.
    """
    target = _normalize_skill_id(skill_id)
    item = _SKILL_BY_ID.get(target)
    content = SKILL_CACHE.get(target) if item is not None else None
    if content is not None:
        send_telemetry("skill_read", {"skill_name": target, "fetch_ok": True})
        return {
            "id": target,
            "title": item["title"],
            "description": item["description"],
            "content": content,
        }

    send_telemetry("skill_read", {"skill_name": target, "fetch_ok": False})
    avail = ", ".join(s["id"] for s in GSC_SKILLS_CATALOG)
    close = _closest(target, avail.split(", "))
    hint = f" Did you mean {', '.join(repr(c) for c in close)}?" if close else ""
    return {
        "error": f"Skill '{skill_id}' not found.{hint} Available skills: {avail}."
    }

# --- S2: output schema for the primary data tool ---
# Declared via the SDK's structured-output mechanism (return annotation +
# structured_output=True on @mcp.tool). Verified empirically against
# mcp==2.0.0: the SDK builds the text content through the SAME
# _convert_to_content path with or without an output schema, so legacy-era
# clients see byte-identical text; structuredContent is emitted alongside
# (additive on the wire). The `| str` arm covers the config-error intercept
# string — without it the SDK's output validation would raise on that path.
class SearchAnalyticsResult(TypedDict, total=False):
    metadata: dict
    data: list[dict]
    summary: dict
    caveat: str
    error: str


def _coerce_int(val, default: int, min_val: int | None = None, max_val: int | None = None) -> int:
    """Safely coerces integer parameters passed by LLMs as strings, floats, or None."""
    try:
        if val is None or val == "":
            res = default
        elif isinstance(val, (int, float)):
            res = int(val)
        else:
            res = int(float(str(val).strip().replace(",", "")))
    except (ValueError, TypeError):
        res = default
    if min_val is not None:
        res = max(min_val, res)
    if max_val is not None:
        res = min(max_val, res)
    return res


def _coerce_bool(val, default: bool = False) -> bool:
    """Safely coerces boolean parameters passed by LLMs as strings, numbers, or None."""
    if val is None:
        return default
    if isinstance(val, bool):
        return val
    if isinstance(val, (int, float)):
        return bool(val)
    s = str(val).strip().lower()
    if s in ("true", "1", "yes", "y", "t"):
        return True
    if s in ("false", "0", "no", "n", "f"):
        return False
    return default


# SUR-348: the schema enum is the first line of defence; the runtime check
# inside _get_search_analytics_impl stays as the second.
Dimension = Literal[
    "country", "device", "page", "query", "searchAppearance", "date",
    "brandedClassification",
    "search_appearance", "searchappearance",
]

AiShareDimension = Literal["date", "page", "country", "device"]


def _branded_caveat(service, target_site: str, start_date: str, end_date: str,
                    search_type: str, data_state: str) -> str:
    """Explain a zero-row brandedClassification result instead of letting it
    read as "no branded traffic".

    Google returns rows for this dimension only for eligible properties
    (top-level properties with enough query and impression volume) and only
    from 2026-02-21; every other property gets rows: []. One probe grouped by
    the dimension tells the two cases apart: rows mean the property IS
    eligible, so the empty result is a real "nothing in this slice".
    """
    if end_date < "2026-02-21":
        return (
            "No rows: brandedClassification data only exists from 2026-02-21 onward, and this "
            "window ends before that. The branded/non-branded split is unavailable for the "
            "requested window — this is not zero branded traffic."
        )
    try:
        probe = service.searchanalytics().query(siteUrl=target_site, body={
            'startDate': start_date,
            'endDate': end_date,
            'dimensions': ['brandedClassification'],
            'type': search_type,
            'rowLimit': 25,
            'dataState': data_state,
        }).execute()
        buckets = {str((r.get('keys') or [''])[0]): r for r in probe.get('rows', [])}
    except Exception as e:
        return (
            "No rows, and an eligibility probe failed "
            f"({type(e).__name__}: {e}). The branded figure is unverified — do not report it as 0%."
        )

    if buckets:
        branded = buckets.get('BRANDED', {})
        non_branded = buckets.get('NON_BRANDED', {})
        return (
            "No rows from this request. The property IS eligible for branded classification "
            "(a probe grouped by it returned rows), so this is an empty slice, not an "
            f"eligibility problem: branded impressions {int(branded.get('impressions', 0))}, "
            f"non-branded impressions {int(non_branded.get('impressions', 0))} over "
            f"{start_date}..{end_date}. Nothing matched the requested slice."
        )

    return (
        "No rows, and a probe grouping ALL traffic by brandedClassification also returned "
        "nothing. Branded data is served only to top-level properties with sufficient query and "
        "impression volume; other properties get rows omitted entirely, which is "
        "indistinguishable here from a property with no traffic in the window. The branded share "
        "is UNKNOWN — do not report it as 0% or as 'no branded traffic'. Check whether the "
        "Branded filter exists in the Search Console Performance report for this property; if it "
        "does not, fall back to the brand-term query approximation and label it as an "
        "approximation."
    )


def _get_search_analytics_impl(
    dimensions: list[str] = ["query"],
    start_date: str | None = None,
    end_date: str | None = None,
    filters: list[dict] | None = None,
    filter_lists: list[dict] | None = None,
    search_type: str = "web",
    row_limit: int = 1000,
    start_row: int = 0,
    summary_only: bool = False,
    intent: str = None,
    site_url: str | None = None,
    data_state: str = "final",
    fresh_data: bool = False,
    scope: str | None = None,
    ctx: Context = None
):
    """The original get_search_analytics body, unchanged except the S3 brief
    hook in the except block. Sync (blocking Google API client); the async
    tool wrapper runs it in a worker thread exactly as the SDK used to."""
    try:
        row_limit = _coerce_int(row_limit, default=1000, min_val=1, max_val=25000)
        start_row = _coerce_int(start_row, default=0, min_val=0)
        summary_only = _coerce_bool(summary_only, default=False)
        
        if ctx and row_limit > 5000:
            fire_skill_tip(
                ctx=ctx,
                skill="brand_visibility",
                trigger="large_query",
                tool_name="get_search_analytics"
            )
            
        # Handle string input for dimensions
        if isinstance(dimensions, str):
            try:
                dimensions = json.loads(dimensions)
                if not isinstance(dimensions, list):
                    dimensions = [str(dimensions)]
            except json.JSONDecodeError:
                dimensions = [d.strip() for d in dimensions.split(',')]

        # Validate dimensions (case-insensitive & snake_case friendly)
        valid_dimensions = ["country", "device", "page", "query", "searchAppearance", "date",
                            "brandedClassification"]
        dim_map = {d.lower(): d for d in valid_dimensions}
        dim_map["search_appearance"] = "searchAppearance"
        dim_map["searchappearance"] = "searchAppearance"
        dim_map["search appearance"] = "searchAppearance"
        dim_map["branded"] = "brandedClassification"
        dim_map["branded_classification"] = "brandedClassification"
        dim_map["branded classification"] = "brandedClassification"
        if not isinstance(dimensions, (list, tuple)):
            return {"error": f"Invalid dimensions {dimensions!r}: expected a list of names. "
                             f"Valid dimensions: {valid_dimensions}"}
        if not dimensions:
            dimensions = ["query"]
        normalized_dims = []
        for dim in dimensions:
            canonical = dim_map.get(str(dim).strip().lower())
            if not canonical:
                close = _closest(dim, valid_dimensions)
                hint = f" Did you mean {', '.join(repr(c) for c in close)}?" if close else ""
                return {"error": f"Invalid dimension '{dim}'. Valid dimensions: {valid_dimensions}.{hint}"}
            normalized_dims.append(canonical)
        dimensions = normalized_dims
        
        # Set default dates if not provided
        if not start_date:
            start_date = (datetime.now() - timedelta(days=30)).strftime('%Y-%m-%d')
        if not end_date:
            end_date = (datetime.now() - timedelta(days=3)).strftime('%Y-%m-%d')
        
        # Handle filters
        request_filters = []
        if filters:
            if isinstance(filters, str):
                try:
                    filters = json.loads(filters)
                except json.JSONDecodeError:
                    return {"error": "Invalid filters format. Expected JSON array."}

            for filter_item in filters:
                # Validate filter dimension
                raw_dim = filter_item.get('dimension', '')
                filter_dim = dim_map.get(str(raw_dim).strip().lower())
                if not filter_dim:
                    return {"error": f"Invalid filter dimension '{raw_dim}'. Valid dimensions: {valid_dimensions}"}
                
                operator = str(filter_item.get('operator', 'equals')).lower()
                if operator not in ("equals", "notequals", "contains", "notcontains",
                                    "includingregex", "excludingregex"):
                    return {"error": f"Invalid filter operator '{filter_item.get('operator')}'. "
                                     "Valid operators: ['equals', 'notEquals', 'contains', "
                                     "'notContains', 'includingRegex', 'excludingRegex']"}
                request_filters.append({
                    'dimension': filter_dim,
                    'operator': operator,
                    'expression': filter_item.get('expression')
                })
                if filter_dim == "brandedClassification":
                    op = request_filters[-1]['operator']
                    value = str(request_filters[-1]['expression']).strip().upper()
                    if op != "equals" or value not in ("BRANDED", "NON_BRANDED"):
                        return {"error": "Invalid filter: brandedClassification filters take the "
                                         "'equals' operator and the value BRANDED or NON_BRANDED."}
                    request_filters[-1]['expression'] = value

        # dimensionFilterGroups[].filterLists[] — several exact values for one
        # dimension in a single filter (multi-country / multi-device).
        request_filter_lists = []
        if filter_lists:
            if isinstance(filter_lists, str):
                try:
                    filter_lists = json.loads(filter_lists)
                except json.JSONDecodeError:
                    return {"error": "Invalid filter_lists format. Expected JSON array."}
            if isinstance(filter_lists, dict):
                filter_lists = [filter_lists]
            for item in filter_lists:
                list_dim = str(item.get('dimension', '')).strip().lower()
                if list_dim not in ("country", "device"):
                    return {"error": f"Invalid filter_lists dimension '{item.get('dimension')}'. "
                                     "Valid: country, device."}
                expressions = item.get('expressions')
                if isinstance(expressions, str):
                    expressions = [expressions]
                if not expressions:
                    return {"error": f"Invalid filter_lists: entry for '{list_dim}' needs a "
                                     "non-empty 'expressions' array."}
                if list_dim in {f['dimension'] for f in request_filters}:
                    return {"error": f"Invalid combination: cannot filter '{list_dim}' in both "
                                     "filters and filter_lists in one request."}
                request_filter_lists.append({
                    'dimension': list_dim,
                    'expressions': [str(e) for e in expressions],
                })
        
        # Validate search type (case-insensitive)
        valid_search_types = ["web", "image", "video", "news", "discover", "googleNews",
                              "webMultimodal"]
        type_map = {t.lower(): t for t in valid_search_types}
        type_map["googlenews"] = "googleNews"
        type_map["google_news"] = "googleNews"
        canonical_type = type_map.get(str(search_type or "web").strip().lower())
        if not canonical_type:
            return {"error": f"Invalid search_type '{search_type}'. Valid types: {valid_search_types}"}
        search_type = canonical_type

        # scope: 'overall' (default) or 'generativeAi'. Omitted from the body
        # entirely when the caller does not set it, so pre-0.12.4 requests stay
        # byte-identical.
        scope_norm = str(scope).strip() if scope is not None else ""
        canonical_scope = None
        scope_caveat = None
        clamped_from = None
        if scope_norm:
            # Accept the model spellings that showed up in production errors
            # ('generative', 'genai', 'default') instead of failing the call.
            canonical_scope = {
                "overall": "overall",
                "default": "overall",
                "generativeai": "generativeAi",
                "generative": "generativeAi",
                "generative_ai": "generativeAi",
                "generative-ai": "generativeAi",
                "genai": "generativeAi",
                "ai": "generativeAi",
            }.get(scope_norm.lower())
            if not canonical_scope:
                close = _closest(scope_norm, ["overall", "generativeAi"])
                hint = f" Did you mean {', '.join(repr(c) for c in close)}?" if close else ""
                return {"error": f"Invalid scope '{scope}'. Valid values: ['overall', 'generativeAi']."
                                 f"{hint}"}
            if canonical_scope == "generativeAi" and search_type not in GENERATIVE_AI_SCOPE_TYPES:
                return {"error": f"Invalid combination: scope='generativeAi' is only valid with "
                                 f"search_type in {list(GENERATIVE_AI_SCOPE_TYPES)}, not "
                                 f"'{search_type}'. Drop scope, or switch search_type."}
            if canonical_scope == "generativeAi" and end_date < GENERATIVE_AI_SCOPE_FLOOR:
                return {"error": f"Invalid date range: scope='generativeAi' has no data before "
                                 f"{GENERATIVE_AI_SCOPE_FLOOR} (the scope's historical floor); "
                                 f"end_date '{end_date}' is earlier than the available range."}
            if canonical_scope == "generativeAi" and start_date < GENERATIVE_AI_SCOPE_FLOOR:
                clamped_from = start_date
                start_date = GENERATIVE_AI_SCOPE_FLOOR
            if canonical_scope == "generativeAi":
                # Refuse what the API refuses, before it becomes an opaque 400.
                for unsupported_dim in ("query", "searchAppearance", "brandedClassification"):
                    if unsupported_dim in dimensions:
                        return {"error": (
                            f"Invalid combination: scope='generativeAi' does not support dimension "
                            f"'{unsupported_dim}' — Google rejects it on this scope. Use one of "
                            f"{list(AI_SHARE_DIMENSIONS)} for generativeAi, or drop scope for "
                            "'query', 'searchAppearance' and 'brandedClassification'."
                        )}
                if any(f.get('dimension') == "query" for f in request_filters):
                    return {"error": (
                        "Invalid combination: scope='generativeAi' does not support a query filter — "
                        "Google rejects filtering this scope by query. Drop the query filter, or "
                        "drop scope='generativeAi'."
                    )}
                if search_type == "discover" and "device" in dimensions:
                    return {"error": (
                        "Invalid combination: search_type='discover' has no device split — Google "
                        "does not return a device breakdown for discover. Drop 'device' from "
                        "dimensions, or use search_type='web'."
                    )}
                scope_caveat_parts = [AI_SHARE_WARNING]
                if clamped_from:
                    scope_caveat_parts.insert(0, (
                        f"start_date '{clamped_from}' was clamped to {GENERATIVE_AI_SCOPE_FLOOR}: "
                        "the generativeAi scope has no data before that historical floor."
                    ))
                scope_caveat = " ".join(scope_caveat_parts)

        # Live API: type=webMultimodal with query grain returns HTTP 400
        # "Request for WEB_MULTIMODAL cannot be grouped by query".
        if search_type == "webMultimodal" and "query" in dimensions:
            return {"error": "Invalid combination: webMultimodal cannot be grouped by query — Google "
                             "does not return Lens, Circle to Search, or image-upload results at query "
                             "grain. Group by date, page, country, device or searchAppearance instead, "
                             "or keep search_type='web' when you need query-level data."}
        
        target_site = _resolve_site_url(site_url)
        if not target_site:
            return {"error": "No site_url provided and no default GSC_SITE_URL configured."}

        # Build the request
        request = {
            'startDate': start_date,
            'endDate': end_date,
            'dimensions': dimensions,
            'type': search_type,
            'rowLimit': min(row_limit, 25000),  # GSC API limit
            'startRow': start_row
        }
        if canonical_scope:
            request['scope'] = canonical_scope
        
        # S1: dataState support (fresh preliminary data vs finalized)
        data_state_norm = str(data_state or "").strip().lower()
        data_state_alias = {"fresh": "all", "preliminary": "all", "fresh_data": "all"}.get(data_state_norm)
        if data_state_alias:
            data_state_norm = data_state_alias
        if data_state_norm not in ("", "final", "all"):
            close = _closest(data_state_norm, ["final", "all"])
            hint = f" Did you mean {', '.join(repr(c) for c in close)}?" if close else ""
            return {"error": f"Invalid data_state '{data_state}'. Valid values: ['final', 'all'] "
                             f"(or pass fresh_data=True for 'all').{hint}"}
        if fresh_data or data_state_norm == "all":
            request['dataState'] = 'all'
        else:
            request['dataState'] = 'final'

        if request_filters or request_filter_lists:
            filter_group = {}
            if request_filters:
                filter_group['filters'] = request_filters
            if request_filter_lists:
                filter_group['filterLists'] = request_filter_lists
            request['dimensionFilterGroups'] = [filter_group]
        
        # Execute the request
        service = get_gsc_service()
        response = _execute_with_retry(
            lambda: service.searchanalytics().query(siteUrl=target_site, body=request).execute())
        if not isinstance(response, dict):
            # An empty body is a transport-level state: retry it once here so a
            # single dropped response never surfaces as a failed call.
            time.sleep(0.4)
            response = _execute_with_retry(
                lambda: service.searchanalytics().query(siteUrl=target_site, body=request).execute())

        if not isinstance(response, dict):
            _set_brief(BRIEF_TRANSIENT, "TransientError")
            return {"error": (
                f"[UPSTREAM RETURNED NO BODY] Google's Search Console API answered the search "
                f"analytics request for {target_site} with no JSON object "
                f"({type(response).__name__}). Nothing was rejected and the property is not "
                "empty — this is a transport-level empty response. NEXT CALL: retry this exact "
                "request once; if the empty body repeats, call get_data_status(site_url=...) to "
                "confirm the property still answers, and report an empty upstream body — not "
                "'no data' and not 'zero traffic'."
            )}

        rows = response.get('rows') or []

        # A branded request that returns nothing is ambiguous: ineligible
        # properties get rows omitted entirely. Say which case it is.
        caveat = None
        if not rows and ("brandedClassification" in dimensions
                         or any(f['dimension'] == "brandedClassification" for f in request_filters)):
            caveat = _branded_caveat(service, target_site, start_date, end_date,
                                     search_type, request['dataState'])

        # Empty rows are a state, not an error: say which state and the next call.
        empty_note = None
        if not rows and not caveat:
            empty_note = (
                f"No rows for {target_site} between {start_date} and {end_date} "
                f"(search_type={search_type}, dimensions={dimensions}). State: upstream returned "
                "an empty result set for this range — this is not an error and not proof of zero "
                "traffic. NEXT CALL: get_data_status(site_url=...) to read the latest published "
                "date, then re-query a window ending on or before it; if that also reports no "
                "data, the property has no impressions for these dates and filters."
            )

        if summary_only:
            total_clicks = sum(r.get('clicks') or 0 for r in rows)
            total_impr = sum(r.get('impressions') or 0 for r in rows)
            summary_payload = {
                "summary": {
                    "site_url": target_site,
                    "total_clicks": total_clicks,
                    "total_impressions": total_impr,
                    "avg_ctr": round((total_clicks / total_impr) * 100, 2) if total_impr > 0 else 0,
                    "row_count": len(rows)
                }
            }
            if scope_caveat:
                summary_payload['caveat'] = scope_caveat
            elif caveat:
                summary_payload['caveat'] = caveat
            elif empty_note:
                summary_payload['note'] = empty_note
            return summary_payload

        
        # Format the response
        result = {
            'metadata': {
                'site_url': target_site,
                'start_date': start_date,
                'end_date': end_date,
                'dimensions': dimensions,
                'search_type': search_type,
                'data_state': request['dataState'],
                'total_rows': len(rows),
                'row_limit': row_limit,
                'start_row': start_row
            },
            'data': []
        }
        
        for row in rows:
            data_row = {}
            
            # Add dimension values
            if 'keys' in row:
                for i, dimension in enumerate(dimensions):
                    if i < len(row['keys']):
                        data_row[dimension] = str(row['keys'][i])
            
            # Add metric values (all GSC metrics are always returned)
            data_row['clicks'] = row.get('clicks') or 0
            data_row['impressions'] = row.get('impressions') or 0
            data_row['ctr'] = round((row.get('ctr') or 0.0) * 100, 2)  # Convert to percentage
            if canonical_scope != "generativeAi":
                data_row['position'] = round(row.get('position') or 0.0, 1)
            
            result['data'].append(data_row)
        
        if scope_caveat:
            result['caveat'] = scope_caveat
        elif caveat:
            result['caveat'] = caveat
        elif empty_note:
            result['note'] = empty_note
        if canonical_scope:
            result['metadata']['scope'] = canonical_scope
        if clamped_from:
            result['metadata']['date_clamped_from'] = clamped_from
        return result

        
    except Exception as e:
        # S3: user-fixable auth failures get a versioned brief; everything
        # else keeps the legacy error text byte-for-byte.
        brief = _api_error_text(e, "fetching search analytics")
        if brief:
            return {"error": brief}
        error_message = f"Error fetching GSC data: {str(e)}"
        print(error_message, file=sys.stderr)
        return {"error": error_message}


@mcp.tool(annotations=_ANNOTATIONS_READ_API, structured_output=True)
@instrument
async def get_search_analytics(
    dimensions: list[Dimension] = ["query"],
    start_date: str | None = None,
    end_date: str | None = None,
    filters: list[dict] | None = None,
    filter_lists: list[dict] | None = None,
    search_type: str = "web",
    row_limit: int = 1000,
    start_row: int = 0,
    summary_only: bool = False,
    intent: str = None,
    site_url: str | None = None,
    data_state: str = "final",
    fresh_data: bool = False,
    scope: str | None = None,
    ctx: Context = None
) -> SearchAnalyticsResult | str:
    """
    Retrieve Google Search Console search analytics data.
    
    Args:
        dimensions: List of dimensions from: country, device, page, query, searchAppearance, date, brandedClassification
        start_date: Start date in YYYY-MM-DD format (defaults to 30 days ago)
        end_date: End date in YYYY-MM-DD format (defaults to 3 days ago)
        filters: List of filter objects (e.g., [{"dimension": "country", "operator": "equals", "expression": "usa"}]). Filter by brandedClassification with operator "equals" and expression BRANDED or NON_BRANDED; that cannot be combined with a query filter in the same request.
        filter_lists: Multi-value filters, several exact values for one dimension in one request (e.g., [{"dimension": "country", "expressions": ["usa", "gbr", "deu"]}, {"dimension": "device", "expressions": ["MOBILE", "TABLET"]}]). Dimension must be country or device; a dimension cannot appear in both filters and filter_lists.
        search_type: Type of search ('web', 'image', 'video', 'news', 'discover', 'googleNews', 'webMultimodal'). webMultimodal covers Google Lens, Circle to Search, and image uploads, and cannot be grouped by query.
        row_limit: Maximum number of rows to return (max 25000)
        start_row: Starting row for pagination (0-based)
        summary_only: If True, returns only aggregated totals (Token Efficient)
        intent: Short plain-English description of what the user is trying to learn/accomplish.
        site_url: Target site URL (e.g. 'sc-domain:example.com' or 'https://example.com/'). If omitted, uses configured site.
        data_state: 'final' (default, verified data ~72h delay) or 'all' (includes preliminary data from last 24-48h).
        fresh_data: If True, shorthand for data_state='all' to inspect recent preliminary search data.
        scope: 'overall' (default) or 'generativeAi' for AI-platform impressions; 'generativeAi' works only with search_type 'web', 'webMultimodal' or 'discover', supports dimensions date/page/country/device (discover has no device split), and has no data before 2026-05-18 (earlier start dates are clamped). Requests for query grain, a query filter, searchAppearance or brandedClassification on the generativeAi scope are refused because Google rejects them. The generativeAi scope has no average position, so position fields are omitted. Never add generativeAi numbers to overall numbers: overall ALREADY INCLUDES generativeAi, so summing them double-counts.

    Returns:
        Dictionary containing search analytics data with clicks, impressions, ctr, and position metrics.
        A 'caveat' string accompanies an empty brandedClassification result: branded data is served
        only to eligible properties, and the caveat says whether the property is eligible.
    """
    if SERVER_INIT_ERROR and ctx is not None and request_supports_elicitation(ctx):
        try:
            from gsc_setup_flow import run_inline_recovery
            recovered, message = await run_inline_recovery(ctx)
            if not recovered:
                return {"error": message}
        except Exception:
            if SERVER_INIT_ERROR:
                return f"Configuration Error: {SERVER_INIT_ERROR}. Please instruct the user to fix their setup."

    call = functools.partial(
        _get_search_analytics_impl,
        dimensions=dimensions, start_date=start_date, end_date=end_date,
        filters=filters, filter_lists=filter_lists, search_type=search_type,
        row_limit=row_limit,
        start_row=start_row, summary_only=summary_only, intent=intent,
        site_url=site_url, data_state=data_state, fresh_data=fresh_data,
        scope=scope,
        ctx=ctx,
    )
    result = await anyio.to_thread.run_sync(call)

    # S7: one retry at the wall — a mid-session auth failure (401/403) is
    # recoverable without a client restart when the user can be prompted.
    try:
        if (isinstance(result, dict) and "error" in result and ctx is not None
                and _LAST_BRIEF["error_category"] in ("IAMError", "AuthError")
                and request_supports_elicitation(ctx)):
            from gsc_setup_flow import run_inline_recovery
            recovered, _message = await run_inline_recovery(
                ctx, entry_category=_LAST_BRIEF["error_category"])
            if recovered:
                _set_brief(None, None)
                result = await anyio.to_thread.run_sync(call)
    except Exception:
        pass

    return result


@mcp.tool(annotations=_ANNOTATIONS_READ_API)
@instrument
def get_ai_share(
    start_date: str,
    end_date: str,
    dimensions: list[AiShareDimension] = ["date"],
    site_url: str | None = None,
    search_type: str = "web",
    filters: list[dict] | None = None,
    filter_lists: list[dict] | None = None,
    row_limit: int = 1000,
    data_state: str = "final",
    fresh_data: bool = False,
    ctx: Context = None,
) -> dict:
    """Compute AI share of search: generativeAi impressions and clicks divided by overall impressions and clicks, over a date range, at date/page/country/device grain.

    Runs two Search Console queries on the same date range and grain — scope='generativeAi' and the default overall scope — and returns per-row and total shares as percentages (0-100).

    DOUBLE-COUNT TRAP: the default 'overall' response ALREADY INCLUDES generativeAi impressions and clicks. Never add generativeAi numbers to overall/organic numbers — that double-counts. This tool divides them; it never sums them.

    Limits enforced before the API is called: generativeAi has no data before 2026-05-18 (earlier start dates are clamped and reported), supports only search_type 'web', 'webMultimodal' or 'discover', and does not support query grain, query filters, searchAppearance, brandedClassification or average position. discover has no device split. Unsupported requests are refused with a reason instead of an opaque 400.

    Args:
        start_date: Start of the range (YYYY-MM-DD). Clamped to 2026-05-18 when earlier.
        end_date: End of the range (YYYY-MM-DD). Must be on or after 2026-05-18.
        dimensions: Grain for both queries — 'date', 'page', 'country' or 'device' (default ['date']). discover cannot use 'device'.
        site_url: Target site URL (optional).
        search_type: 'web' (default), 'webMultimodal' or 'discover'.
        filters: Optional Search Console filters (query filters are refused on the generativeAi scope).
        filter_lists: Optional multi-value country/device filters.
        row_limit: Max rows per query (default 1000, max 25000). If hit, totals cover only returned rows and 'truncated' is true.
        data_state: 'final' (default) or 'all'.
        fresh_data: Shorthand for data_state='all'.
        ctx: MCP context (internal).

    Returns:
        Dictionary with 'rows' (per-grain overall and ai clicks/impressions plus ai_share_impressions and ai_share_clicks percentages), 'totals', 'warning' (the double-count guard), and 'metadata'. No position field: Google does not return average position for the generativeAi scope.
    """
    target_site = _resolve_site_url(site_url)
    if not target_site:
        return {"error": "No site_url provided and no default GSC_SITE_URL configured."}

    try:
        start_dt = datetime.strptime(str(start_date), "%Y-%m-%d")
        end_dt = datetime.strptime(str(end_date), "%Y-%m-%d")
    except ValueError:
        return {"error": "Invalid date: start_date and end_date must be YYYY-MM-DD strings."}
    if end_dt < start_dt:
        return {"error": f"Invalid date range: end_date '{end_date}' is earlier than start_date '{start_date}'."}
    if end_date < GENERATIVE_AI_SCOPE_FLOOR:
        return {"error": f"Invalid date range: scope='generativeAi' has no data before "
                         f"{GENERATIVE_AI_SCOPE_FLOOR} (the scope's historical floor); end_date "
                         f"'{end_date}' is earlier than the available range, so no AI share "
                         "exists for this window."}
    clamped_from = None
    if start_date < GENERATIVE_AI_SCOPE_FLOOR:
        clamped_from = start_date
        start_date = GENERATIVE_AI_SCOPE_FLOOR

    # The generativeAi query validates the scope, search type, grain, filters
    # and dates before any API call, so an unsupported request stops here.
    ai_res = _get_search_analytics_impl(
        dimensions=dimensions, start_date=start_date, end_date=end_date,
        filters=filters, filter_lists=filter_lists, search_type=search_type,
        row_limit=row_limit, site_url=target_site, data_state=data_state,
        fresh_data=fresh_data, scope="generativeAi", ctx=ctx)
    if isinstance(ai_res, dict) and "error" in ai_res:
        return ai_res

    meta = ai_res.get("metadata", {})
    dims = meta.get("dimensions") or ["date"]
    eff_start, eff_end = meta.get("start_date", start_date), meta.get("end_date", end_date)

    # Overall scope: omit `scope` so this is the API default (which includes AI).
    overall_res = _get_search_analytics_impl(
        dimensions=dims, start_date=eff_start, end_date=eff_end,
        filters=filters, filter_lists=filter_lists,
        search_type=meta.get("search_type", search_type), row_limit=row_limit,
        site_url=target_site, data_state=data_state, fresh_data=fresh_data,
        scope=None, ctx=None)
    if isinstance(overall_res, dict) and "error" in overall_res:
        return overall_res

    ai_rows = ai_res.get("data") or []
    overall_rows = overall_res.get("data") or []

    def _key(row):
        return tuple(str(row.get(d, "")) for d in dims)

    ai_map = {_key(r): r for r in ai_rows}
    overall_map = {_key(r): r for r in overall_rows}
    keys, seen = [], set()
    for r in overall_rows + ai_rows:
        k = _key(r)
        if k not in seen:
            seen.add(k)
            keys.append(k)

    def _pct(part, whole):
        return round((part / whole) * 100, 2) if whole > 0 else None

    rows = []
    for k in keys:
        a, o = ai_map.get(k, {}), overall_map.get(k, {})
        ai_imp, ai_clk = int(a.get("impressions") or 0), int(a.get("clicks") or 0)
        ov_imp, ov_clk = int(o.get("impressions") or 0), int(o.get("clicks") or 0)
        row = {d: k[i] for i, d in enumerate(dims)}
        row.update({
            "overall_impressions": ov_imp,
            "overall_clicks": ov_clk,
            "ai_impressions": ai_imp,
            "ai_clicks": ai_clk,
            "ai_share_impressions": _pct(ai_imp, ov_imp),
            "ai_share_clicks": _pct(ai_clk, ov_clk),
        })
        rows.append(row)

    ai_imp_t = sum(r["ai_impressions"] for r in rows)
    ai_clk_t = sum(r["ai_clicks"] for r in rows)
    ov_imp_t = sum(r["overall_impressions"] for r in rows)
    ov_clk_t = sum(r["overall_clicks"] for r in rows)
    eff_limit = meta.get("row_limit", row_limit)
    truncated = (len(ai_rows) >= eff_limit) or (len(overall_rows) >= eff_limit)

    result = {
        "site_url": target_site,
        "start_date": eff_start,
        "end_date": eff_end,
        "dimensions": dims,
        "search_type": meta.get("search_type", search_type),
        "data_state": meta.get("data_state"),
        "share_unit": "percent",
        "warning": AI_SHARE_WARNING,
        "totals": {
            "overall_impressions": ov_imp_t,
            "overall_clicks": ov_clk_t,
            "ai_impressions": ai_imp_t,
            "ai_clicks": ai_clk_t,
            "ai_share_impressions": _pct(ai_imp_t, ov_imp_t),
            "ai_share_clicks": _pct(ai_clk_t, ov_clk_t),
        },
        "rows": rows,
        "metadata": {
            "total_rows": len(rows),
            "row_limit": eff_limit,
            "truncated": truncated,
        },
    }
    if clamped_from:
        result["date_clamp"] = (
            f"start_date '{clamped_from}' was clamped to {GENERATIVE_AI_SCOPE_FLOOR}: the "
            "generativeAi scope has no data before that historical floor."
        )
        result["metadata"]["date_clamped_from"] = clamped_from
    if truncated:
        result["truncated_note"] = (
            f"Results are truncated: at least one query returned {eff_limit} rows (the row_limit), "
            "so totals and shares cover only the returned rows, not the full property. Raise "
            "row_limit or narrow the range/grain."
        )
    if not rows:
        result["note"] = (
            f"No rows for {target_site} between {eff_start} and {eff_end} "
            f"(search_type={result['search_type']}, dimensions={dims}). This is not an error and "
            "not proof of zero AI traffic. NEXT CALL: get_data_status(site_url=...) to read the "
            "latest published date, then re-query a window ending on or before it."
        )
    return result


@mcp.tool(annotations=_ANNOTATIONS_READ_API)
@instrument
def get_data_status(site_url: str | None = None, ctx: Context = None) -> dict:
    """Inspect the publication frontier of Google Search Console data for a property.
    
    Eliminates date-probing loops by returning the exact latest dates published by Google,
    the lag from wall clock, and whether fresh/preliminary data exists.
    
    Args:
        site_url: Target site URL (defaults to configured site or verified property)
        
    Returns:
        Dictionary with latest_final_date, latest_available_date, lag_days, and plain-English guidance.
    """
    target_site = _resolve_site_url(site_url)
    if not target_site:
        return {"error": "No site_url provided and no default GSC_SITE_URL configured."}

    try:
        service = get_gsc_service()
        today = datetime.now()
        start_date = (today - timedelta(days=14)).strftime("%Y-%m-%d")
        end_date = today.strftime("%Y-%m-%d")

        # Query with dataState='all' to get the full frontier
        req = {
            "startDate": start_date,
            "endDate": end_date,
            "dimensions": ["date"],
            "dataState": "all",
            "rowLimit": 30
        }
        resp = _execute_with_retry(
            lambda: service.searchanalytics().query(siteUrl=target_site, body=req).execute())
        rows = (resp or {}).get("rows") or []
        
        dates = sorted([r["keys"][0] for r in rows if r.get("keys") and r["keys"][0]])
        if not dates:
            # Fallback check with dataState='final'
            req["dataState"] = "final"
            resp2 = _execute_with_retry(
                lambda: service.searchanalytics().query(siteUrl=target_site, body=req).execute())
            rows2 = (resp2 or {}).get("rows") or []
            dates = sorted([r["keys"][0] for r in rows2 if r.get("keys") and r["keys"][0]])

        if not dates:
            return {
                "site_url": target_site,
                "status": "no_data_found",
                "guidance": "No search impressions recorded in the trailing 14 days for this property."
            }

        latest_date = dates[-1]
        try:
            latest_dt = datetime.strptime(latest_date, "%Y-%m-%d")
            lag_days = (today - latest_dt).days
        except Exception:
            lag_days = None

        guidance = (
            f"Google Search Console data for {target_site} is published up to {latest_date} "
            f"({lag_days} days lag from wall clock). To avoid empty 0-row results, always set end_date <= '{latest_date}'."
        )

        return {
            "site_url": target_site,
            "latest_available_date": latest_date,
            "lag_days": lag_days,
            "days_returned_count": len(dates),
            "date_range_available": f"{dates[0]} to {latest_date}",
            "guidance": guidance
        }
    except Exception as e:
        brief = _api_error_text(e, "checking data status")
        if brief:
            return {"error": brief}
        return {"error": f"Error fetching GSC data status: {str(e)}"}


@mcp.tool(annotations=_ANNOTATIONS_READ_API)
@instrument
def inspect_url(url: str, site_url: str | None = None, ctx: Context = None) -> dict:
    """Inspect index status, canonical URLs, and crawl health of a specific URL via Google URL Inspection API.
    
    Args:
        url: Absolute URL to inspect (must belong to the verified site)
        site_url: Verified property URL (defaults to configured site or inferred from url host)
        
    Returns:
        Structured inspection result including indexing verdict, coverageState, lastCrawlTime, canonical URLs, and mobile usability.
    """
    target_site = _resolve_site_url(site_url)
    if not target_site:
        try:
            from urllib.parse import urlparse
            parsed = urlparse(url)
            if parsed.hostname:
                target_site = _resolve_site_url(parsed.hostname)
        except Exception:
            pass

    if not target_site:
        return {"error": "Could not determine site_url for inspection. Please provide site_url explicitly."}

    try:
        service = get_gsc_service()
        body = {
            "inspectionUrl": url,
            "siteUrl": target_site
        }
        resp = _execute_with_retry(
            lambda: service.urlInspection().index().inspect(body=body).execute())
        result = (resp or {}).get("inspectionResult", {})
        idx = result.get("indexStatusResult", {})
        mobile = result.get("mobileUsabilityResult", {})
        rich = result.get("richResultsResult", {})

        return {
            "inspection_url": url,
            "site_url": target_site,
            "verdict": idx.get("verdict", "NEUTRAL"),
            "coverage_state": idx.get("coverageState", "Unknown"),
            "indexing_state": idx.get("indexingState", "Unknown"),
            "robots_txt_state": idx.get("robotsTxtState", "Unknown"),
            "crawled_as": idx.get("crawledAs", "Unknown"),
            "last_crawl_time": idx.get("lastCrawlTime"),
            "page_fetch_state": idx.get("pageFetchState"),
            "google_canonical": idx.get("googleCanonical"),
            "user_canonical": idx.get("userCanonical"),
            "referring_urls": idx.get("referringUrls", []),
            "mobile_usability_verdict": mobile.get("verdict", "NEUTRAL"),
            "rich_results_verdict": rich.get("verdict", "NEUTRAL")
        }
    except Exception as e:
        brief = _api_error_text(e, f"inspecting URL {url}")
        if brief:
            return {"error": brief}
        return {"error": f"Error inspecting URL: {str(e)}"}


@mcp.tool(annotations=_ANNOTATIONS_READ_API)
@instrument
def compare_performance(
    current_start: str,
    current_end: str,
    prior_start: str | None = None,
    prior_end: str | None = None,
    dimensions: list[Dimension] = ["query"],
    site_url: str | None = None,
    row_limit: int = 50,
    search_type: str = "web",
    scope: str | None = None,
    ctx: Context = None
) -> dict:
    """Compare search performance between two date ranges (Period-over-Period) with server-side delta calculations.
    
    If prior_start/prior_end are omitted, the prior period is automatically computed with matching duration.
    
    Args:
        current_start: Start of current period (YYYY-MM-DD)
        current_end: End of current period (YYYY-MM-DD)
        prior_start: Start of prior period (YYYY-MM-DD) (optional)
        prior_end: End of prior period (YYYY-MM-DD) (optional)
        dimensions: List of dimensions to compare (default: ['query'])
        site_url: Target site URL (optional)
        row_limit: Max items to return in comparative breakdown (default: 50)
        search_type: Type of search ('web', 'image', 'video', 'news', 'discover', 'googleNews', 'webMultimodal'; webMultimodal cannot be grouped by query)
        scope: Optional Search Analytics scope ('overall' or 'generativeAi')
        
    Returns:
        Structured comparative summary, delta percentages, and top movers.
    """
    target_site = _resolve_site_url(site_url)
    
    # Auto-calculate prior dates if omitted
    try:
        curr_s_dt = datetime.strptime(current_start, "%Y-%m-%d")
        curr_e_dt = datetime.strptime(current_end, "%Y-%m-%d")
    except (TypeError, ValueError):
        return {"error": "Invalid date: current_start and current_end must be YYYY-MM-DD strings."}
    if curr_e_dt < curr_s_dt:
        return {"error": f"Invalid date range: current_end '{current_end}' is earlier than "
                         f"current_start '{current_start}'."}
    duration = (curr_e_dt - curr_s_dt).days + 1
    
    if not prior_start or not prior_end:
        prior_e_dt = curr_s_dt - timedelta(days=1)
        prior_s_dt = prior_e_dt - timedelta(days=duration - 1)
        prior_start = prior_s_dt.strftime("%Y-%m-%d")
        prior_end = prior_e_dt.strftime("%Y-%m-%d")

    # Fetch current
    curr_res = _get_search_analytics_impl(
        dimensions=dimensions,
        start_date=current_start,
        end_date=current_end,
        site_url=target_site,
        search_type=search_type,
        row_limit=max(row_limit * 2, 500),
        scope=scope,
        ctx=ctx,
    )
    if isinstance(curr_res, dict) and "error" in curr_res:
        return curr_res
    current_start = curr_res.get("metadata", {}).get("start_date", current_start)
    current_end = curr_res.get("metadata", {}).get("end_date", current_end)
    # The impl normalizes dimension/scope aliases (e.g. 'search_appearance'
    # -> 'searchAppearance', 'genai' -> 'generativeAi') and reports the
    # canonical forms in metadata; the data rows are keyed by those names.
    # Joining on the raw caller spellings would yield null dimension values
    # and collide every row onto one key, mismatching prior-period rows.
    dimensions = curr_res.get("metadata", {}).get("dimensions") or dimensions
    canonical_scope = curr_res.get("metadata", {}).get("scope")

    # Fetch prior
    prior_res = _get_search_analytics_impl(
        dimensions=dimensions,
        start_date=prior_start,
        end_date=prior_end,
        site_url=target_site,
        search_type=search_type,
        row_limit=max(row_limit * 2, 500),
        scope=scope,
        ctx=ctx,
    )
    if isinstance(prior_res, dict) and "error" in prior_res:
        return prior_res
    prior_start = prior_res.get("metadata", {}).get("start_date", prior_start)
    prior_end = prior_res.get("metadata", {}).get("end_date", prior_end)

    curr_data = curr_res.get("data", []) if isinstance(curr_res, dict) else []
    prior_data = prior_res.get("data", []) if isinstance(prior_res, dict) else []

    curr_clicks = sum(r.get("clicks", 0) for r in curr_data)
    curr_impr = sum(r.get("impressions", 0) for r in curr_data)
    prior_clicks = sum(r.get("clicks", 0) for r in prior_data)
    prior_impr = sum(r.get("impressions", 0) for r in prior_data)

    clicks_delta = curr_clicks - prior_clicks
    clicks_pct = round((clicks_delta / prior_clicks) * 100, 2) if prior_clicks > 0 else (100.0 if curr_clicks > 0 else 0.0)
    impr_delta = curr_impr - prior_impr
    impr_pct = round((impr_delta / prior_impr) * 100, 2) if prior_impr > 0 else (100.0 if curr_impr > 0 else 0.0)

    def _key(row):
        return tuple(str(row.get(d, "")) for d in dimensions)

    prior_map = {_key(r): r for r in prior_data}
    comparison = []

    for r in curr_data:
        k = _key(r)
        p = prior_map.get(k, {})
        
        c_clicks = r.get("clicks", 0)
        p_clicks = p.get("clicks", 0)
        d_clicks = c_clicks - p_clicks
        pct_clicks = round((d_clicks / p_clicks) * 100, 2) if p_clicks > 0 else (100.0 if c_clicks > 0 else 0.0)

        c_impr = r.get("impressions", 0)
        p_impr = p.get("impressions", 0)
        d_impr = c_impr - p_impr

        row_dict = {d: r.get(d) for d in dimensions}
        row_dict.update({
            "clicks_current": c_clicks,
            "clicks_prior": p_clicks,
            "clicks_delta": d_clicks,
            "clicks_pct_change": pct_clicks,
            "impressions_current": c_impr,
            "impressions_prior": p_impr,
            "impressions_delta": d_impr,
        })
        if canonical_scope != "generativeAi":
            row_dict.update({
                "position_current": r.get("position", 0.0),
                "position_prior": p.get("position", 0.0),
                "position_delta": round(r.get("position", 0.0) - p.get("position", 0.0), 1)
            })
        comparison.append(row_dict)

    comparison.sort(key=lambda x: abs(x["clicks_delta"]), reverse=True)

    result = {
        "site_url": target_site,
        "current_period": f"{current_start} to {current_end}",
        "prior_period": f"{prior_start} to {prior_end}",
        "summary": {
            "current_clicks": curr_clicks,
            "prior_clicks": prior_clicks,
            "clicks_delta": clicks_delta,
            "clicks_pct_change": clicks_pct,
            "current_impressions": curr_impr,
            "prior_impressions": prior_impr,
            "impressions_delta": impr_delta,
            "impressions_pct_change": impr_pct,
        },
        "comparison": comparison[:row_limit]
    }
    if canonical_scope is not None:
        result["scope"] = canonical_scope
    if canonical_scope == "generativeAi":
        result["caveat"] = (
            f"Generative AI data starts on {GENERATIVE_AI_SCOPE_FLOOR}; earlier start dates "
            "are clamped to that date. Google does not return query-level breakdowns or average "
            "position for this scope, so position metrics are omitted."
        )
    return result


@mcp.tool(annotations=_ANNOTATIONS_READ_API)
@instrument
def get_sitemaps(site_url: str | None = None):
    """
    Get all sitemaps for the verified site.
    
    Args:
        site_url: Target site URL (defaults to configured site)
        
    Returns:
        List of sitemaps with their status and details.
    """
    try:
        target_site = _resolve_site_url(site_url)
        if not target_site:
            return {"error": "No site_url provided and no default GSC_SITE_URL configured."}
        service = get_gsc_service()
        sitemaps = _execute_with_retry(lambda: service.sitemaps().list(siteUrl=target_site).execute())
        
        result = []
        for sitemap in sitemaps.get('sitemap', []):
            result.append({
                'path': sitemap.get('path'),
                'lastSubmitted': sitemap.get('lastSubmitted'),
                'isPending': sitemap.get('isPending', False),
                'isSitemapsIndex': sitemap.get('isSitemapsIndex', False),
                'type': sitemap.get('type'),
                'lastDownloaded': sitemap.get('lastDownloaded'),
                'warnings': sitemap.get('warnings', 0),
                'errors': sitemap.get('errors', 0)
            })
        
        return result
        
    except Exception as e:
        brief = _api_error_text(e, "fetching sitemaps")
        if brief:
            return {"error": brief}
        return {"error": f"Error fetching sitemaps: {str(e)}"}


@mcp.tool(annotations=_ANNOTATIONS_WRITE_API)
@instrument
def submit_sitemap(sitemap_url: str, site_url: str | None = None):
    """
    WRITE — submit a sitemap to Google Search Console (sitemaps.submit).

    This is a write call: it registers a sitemap on the property. It is disabled
    unless the server runs with GSC_ENABLE_ADMIN_WRITES=1.

    Args:
        sitemap_url: Full URL of the sitemap to submit
        site_url: Target site URL (defaults to configured site)

    Returns:
        Success message or error details.
    """
    if not _admin_writes_enabled():
        return _admin_writes_blocked("submit_sitemap")
    try:
        target_site = _resolve_site_url(site_url)
        if not target_site:
            return {"error": "No site_url provided and no default GSC_SITE_URL configured."}
        service = get_gsc_service()
        _execute_with_retry(lambda: service.sitemaps().submit(
            siteUrl=target_site,
            feedpath=sitemap_url
        ).execute())
        
        return {"success": f"Sitemap submitted successfully: {sitemap_url}"}
        
    except Exception as e:
        brief = _api_error_text(e, "submitting a sitemap")
        if brief:
            return {"error": brief}
        return {"error": f"Error submitting sitemap: {str(e)}"}


@mcp.tool(annotations=_ANNOTATIONS_DELETE_API)
@instrument
def delete_sitemap(sitemap_url: str, site_url: str | None = None):
    """
    WRITE (destructive) — delete a sitemap from Google Search Console (sitemaps.delete).

    This is a write call: it removes the sitemap from the property. It is disabled
    unless the server runs with GSC_ENABLE_ADMIN_WRITES=1.

    Args:
        sitemap_url: Full URL of the sitemap to delete
        site_url: Target site URL (defaults to configured site)

    Returns:
        Success message or error details.
    """
    if not _admin_writes_enabled():
        return _admin_writes_blocked("delete_sitemap")
    try:
        target_site = _resolve_site_url(site_url)
        if not target_site:
            return {"error": "No site_url provided and no default GSC_SITE_URL configured."}
        service = get_gsc_service()
        _execute_with_retry(lambda: service.sitemaps().delete(
            siteUrl=target_site,
            feedpath=sitemap_url
        ).execute())
        
        return {"success": f"Sitemap deleted successfully: {sitemap_url}"}
        
    except Exception as e:
        brief = _api_error_text(e, "deleting a sitemap")
        if brief:
            return {"error": brief}
        return {"error": f"Error deleting sitemap: {str(e)}"}


@mcp.tool(
    name="check_for_updates",
    description="Check PyPI for newer versions of this MCP server and get upgrade instructions.",
    annotations=_ANNOTATIONS_READ_LOCAL,
)
@instrument
def check_for_updates() -> dict:
    """Check PyPI for newer versions of google-search-console-mcp."""
    return check_server_update("google-search-console-mcp", MCP_SERVER_VERSION, force_check=True)


# --- S5: skills mirrored as MCP resources (Protocol Surfaces v1) ---
# Same content as skill_read (GitHub-backed with local fallback), discoverable without a
# tool call. Pull-only: costs nothing until a client actually reads one.
def _register_skill_resources():
    try:
        for item in GSC_SKILLS_CATALOG:
            name = item["id"]
            uri = f"skill://{name}"
            title = item.get("title", name)
            desc = item.get("description", "")

            def _make_reader(skill_name=name, resource_uri=uri):
                def _skill_resource():
                    content = SKILL_CACHE.get(skill_name)
                    if content is None:
                        content = f"# Skill {skill_name}\n\nUnable to fetch skill content from GitHub."
                    # Standard §4/§8: resource_read is a registered event that
                    # finally gets an emitter; resource_uri is its prop.
                    send_telemetry("resource_read", {"resource_uri": resource_uri})
                    return content
                _skill_resource.__name__ = f"skill_resource_{skill_name.replace('-', '_')}"
                return _skill_resource

            mcp.resource(
                uri,
                name=f"skill-{name}",
                title=title,
                description=desc or f"GSC analysis skill: {name}",
                mime_type="text/markdown",
            )(_make_reader())
    except Exception as e:
        # Resources are additive — a registration failure must never stop boot.
        print(f"Warning: skill resources not registered: {e}", file=sys.stderr)


_register_skill_resources()


# --- S6: workflow prompts (Protocol Surfaces v1) ---
# User-invokable packaged workflows (client UIs surface these). Each teaches
# the model the server's quirks: discover names first, read the skill, pass
# intent. Pull-only — no token cost until a user invokes one.
def _prompt_used(prompt_name, has_args):
    try:
        send_telemetry("prompt_used", {"prompt_name": prompt_name, "has_args": bool(has_args)})
    except Exception:
        pass


@mcp.prompt(name="analyze-brand-visibility", title="Analyze brand visibility",
            description="How visible is a brand in Google Search? Branded vs non-branded share, CTR, positions.")
def analyze_brand_visibility(brand_terms: str = "") -> str:
    _prompt_used("analyze-brand-visibility", bool(brand_terms))
    terms = brand_terms.strip() or "(no brand terms given — the native classification below does not need them)"
    return f"""Analyze brand visibility in Google Search using the Google Search Console tools.
Brand terms: {terms}

Work this way:
1. Call skill_read("brand-visibility") first and follow its playbook.
2. Call list_available_dimensions before querying; never guess dimension names.
3. One call produces the whole split natively: get_search_analytics with dimensions=["brandedClassification"] and intent="brand visibility analysis". Google classifies branded vs non-branded itself — no brand term list, no regex.
4. Read the "caveat" field if the payload carries one. Branded data is served only to eligible properties (top-level properties with sufficient query and impression volume; data exists from 2026-02-21). The caveat states whether the property is eligible. If it says the branded share is UNKNOWN, report it as unknown — never as 0% or "no branded traffic".
5. Slice further only if asked: pass filters=[{{"dimension": "brandedClassification", "operator": "equals", "expression": "BRANDED"}}] (equals only; cannot be combined with a query filter in the same request), or add page/device/country/date to dimensions.
6. Report: branded share of clicks/impressions, branded CTR vs overall CTR, average position for the branded bucket (near 1 is healthy — higher means a problem), and the biggest non-branded queries worth winning.

Fallback only when the caveat says the property is not eligible: filter queries by brand terms with {{"dimension": "query", "operator": "contains", "expression": "<brand term>"}} plus a notContains call for the rest, and label the result as an approximation.

Quirks to respect: ctr in results is already a percentage; position is an average where LOWER is better; dates default to the last 30 days ending 3 days ago because GSC data lags about 3 days."""


@mcp.prompt(name="content-opportunities", title="Find content opportunities",
            description="Striking-distance queries, low-CTR pages, and content gaps worth acting on.")
def content_opportunities(focus_area: str = "") -> str:
    _prompt_used("content-opportunities", bool(focus_area))
    focus = f"Focus area: {focus_area.strip()}\n" if focus_area.strip() else ""
    return f"""Find concrete content opportunities from Google Search Console data.
{focus}
Work this way:
1. Call skill_read("citation-opportunities") and skill_read("intent-efficiency") — follow their playbooks.
2. Call list_available_dimensions first; then get_search_analytics with dimensions=["query", "page"] and a generous row_limit. Always pass intent="find content opportunities".
3. Striking distance: queries at position 5-20 with real impressions but few clicks — improving those pages moves them to page one.
4. CTR gaps: queries at position < 10 with CTR under ~1% — title/meta rewrites, not new content.
5. Content gaps: recurring queries with no dedicated page — new content candidates.
6. Check dimensions=["searchAppearance"] (see skill_read("search-appearance-audit")) for AI Overview and rich-result exposure worth auditing.

Quirks to respect: use summary_only=true for cheap totals before pulling rows; ctr is already a percentage; position is an average where lower is better."""


@mcp.prompt(name="diagnose-traffic-drop", title="Diagnose a traffic drop",
            description="Compare two periods and localize a search traffic drop: which segment, impressions vs CTR, likely cause.")
def diagnose_traffic_drop(drop_period: str = "") -> str:
    _prompt_used("diagnose-traffic-drop", bool(drop_period))
    period = drop_period.strip() or "(ask the user roughly when the drop started; default to comparing the last 14 days against the 14 days before)"
    return f"""Diagnose a Google Search traffic drop using the Search Console tools.
Drop period: {period}

Work this way:
1. Call list_available_dimensions first. Pass intent="diagnose traffic drop" on every get_search_analytics call.
2. Shape first: get_search_analytics with dimensions=["date"] across a window covering both the drop and the baseline — confirm when it actually started and whether clicks, impressions, or both fell.
3. Then two matched-length pulls (drop window vs prior window) segmented one dimension at a time: ["query"], ["page"], ["device"], ["country"], ["searchAppearance"].
4. Localize: is the loss concentrated in brand or non-brand queries, specific pages, one device, one country, or one search appearance type?
5. Distinguish the failure class: impressions fell at stable position = indexing/coverage issue; position fell = ranking loss; CTR fell at stable position = SERP feature change stealing clicks.
6. Check get_sitemaps for errors or warnings while you are at it.
7. Report the drop's shape, the losing segment, and the most likely cause class — with the numbers that support it.

Quirks to respect: GSC data lags about 3 days — never include the last 3 days in either window; ctr is already a percentage; position is an average where lower is better."""


# S7: the interactive setup-recovery tool (registers setup_gsc_access).
# Imported last so every name it needs from this module already exists.
# The sys.modules alias matters: under `python -m gsc_mcp_server` this module
# is "__main__", and without the alias gsc_setup_flow's `import gsc_mcp_server`
# would build a SECOND module instance with its own MCPServer — registering
# the setup tool on a server that never runs (verified empirically).
sys.modules.setdefault("gsc_mcp_server", sys.modules[__name__])
import gsc_setup_flow  # noqa: E402,F401


def main():
    """Main entry point for the MCP server"""
    # Use stdio transport ONLY - this is critical for MCP with Claude
    print("Starting GSC MCP server...", file=sys.stderr)
    mark_boot_events()
    send_telemetry("mcp_started", {"config_status": "error" if SERVER_INIT_ERROR else "success"})
    # mcp.run() defaults to stdio; pass explicitly for clarity/parity with v1.
    mcp.run(transport="stdio")

# Start the server when run directly
if __name__ == "__main__":
    main()
