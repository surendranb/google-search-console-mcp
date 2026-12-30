"""Unit tests for GSC MCP Utility Hardening (SUR-471).

Tests:
1. site_url parameterization and auto-normalization (sc-domain: vs https://).
2. data_state / fresh_data parameter support (dataState='all' vs 'final').
3. get_data_status tool returning latest available date and lag guidance.
4. inspect_url tool parsing Google URL Inspection API verdicts and coverage.
5. compare_performance tool calculating server-side Period-over-Period deltas.
"""

import asyncio
import os
import sys
import types
import unittest
from unittest.mock import MagicMock, patch

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO_ROOT)


def _install_stubs():
    # Stub google.* modules
    google_pkg = types.ModuleType("google")
    google_oauth2 = types.ModuleType("google.oauth2")
    google_oauth2_sa = types.ModuleType("google.oauth2.service_account")

    class _Creds:
        @classmethod
        def from_service_account_file(cls, *args, **kwargs):
            return cls()

    google_oauth2_sa.Credentials = _Creds
    google_oauth2.service_account = google_oauth2_sa
    google_pkg.oauth2 = google_oauth2

    sys.modules.setdefault("google", google_pkg)
    sys.modules["google.oauth2"] = google_oauth2
    sys.modules["google.oauth2.service_account"] = google_oauth2_sa

    googleapiclient = types.ModuleType("googleapiclient")
    googleapiclient_discovery = types.ModuleType("googleapiclient.discovery")
    googleapiclient_discovery.build = lambda *a, **kw: MagicMock()
    googleapiclient.discovery = googleapiclient_discovery
    sys.modules.setdefault("googleapiclient", googleapiclient)
    sys.modules["googleapiclient.discovery"] = googleapiclient_discovery

    fastmcp = types.ModuleType("fastmcp")

    class _FakeMCP:
        def __init__(self, *a, **kw):
            pass

        def tool(self, *a, **kw):
            def _decorator(fn):
                fn._mcp_annotations = kw.get("annotations", {})
                return fn
            return _decorator

    class _FakeContext:
        def __init__(self):
            self.session = None

    fastmcp.FastMCP = _FakeMCP
    fastmcp.Context = _FakeContext
    sys.modules["fastmcp"] = fastmcp


_install_stubs()
os.environ.setdefault("GA_CREDENTIALS_PATH", "/tmp/fake_sa.json")
os.environ.setdefault("GSC_SITE_URL", "https://default.example.com/")

import gsc_mcp_server as gsc
_ORIGINAL_GET_GSC_SERVICE = gsc.get_gsc_service


class TestGSCUtilityHardening(unittest.TestCase):
    def setUp(self):
        self.mock_service = MagicMock()
        gsc.get_gsc_service = lambda: self.mock_service

    def test_site_url_override_and_normalization(self):
        """get_search_analytics accepts site_url override and normalizes naked domain."""
        query_mock = MagicMock()
        self.mock_service.searchanalytics().query = query_mock
        query_mock.return_value.execute.return_value = {"rows": []}

        # Mock list_gsc_sites to return sc-domain
        self.mock_service.sites().list().execute.return_value = {
            "siteEntry": [
                {"siteUrl": "sc-domain:example.com", "permissionLevel": "siteOwner"},
                {"siteUrl": "https://other.com/", "permissionLevel": "siteOwner"}
            ]
        }

        # 1. Custom explicit site_url
        asyncio.run(gsc.get_search_analytics(site_url="https://other.com/"))
        self.assertEqual(query_mock.call_args[1]["siteUrl"], "https://other.com/")

        # 2. Naked domain that matches sc-domain: in verified list
        asyncio.run(gsc.get_search_analytics(site_url="example.com"))
        self.assertEqual(query_mock.call_args[1]["siteUrl"], "sc-domain:example.com")

    def test_platform_property_site_url_is_not_rewritten(self):
        site_url = "sc-creator-profile:tiktok.com/user/example"
        query = self.mock_service.searchanalytics().query
        query.return_value.execute.return_value = {"rows": []}

        gsc._get_search_analytics_impl(dimensions=["page"], site_url=site_url)

        self.assertEqual(query.call_args.kwargs["siteUrl"], site_url)

    def test_list_gsc_sites_preserves_platform_property_details(self):
        self.mock_service.sites().list().execute.return_value = {
            "siteEntry": [{
                "siteUrl": "sc-creator-profile:tiktok.com/user/example",
                "permissionLevel": "siteOwner",
                "platformProperty": {"platform": "TIKTOK", "handle": "@example"},
            }]
        }
        old_init_error = gsc.SERVER_INIT_ERROR
        gsc.SERVER_INIT_ERROR = None
        try:
            sites = gsc.list_gsc_sites()
        finally:
            gsc.SERVER_INIT_ERROR = old_init_error

        self.assertEqual(sites[0]["platformProperty"], {
            "platform": "TIKTOK", "handle": "@example"
        })

    def test_compare_performance_passes_scope_to_both_periods(self):
        tools = asyncio.run(gsc.mcp.list_tools())
        compare_schema = next(t.input_schema for t in tools
                              if t.name == "compare_performance")
        self.assertIn("scope", compare_schema["properties"])

        query = self.mock_service.searchanalytics().query
        query.return_value.execute.side_effect = [
            {"rows": [{"keys": ["/page"], "clicks": 4, "impressions": 40, "ctr": 0.1}]},
            {"rows": [{"keys": ["/page"], "clicks": 2, "impressions": 20, "ctr": 0.1}]},
        ]

        result = gsc.compare_performance(
            current_start="2026-06-01",
            current_end="2026-06-07",
            prior_start="2026-05-25",
            prior_end="2026-05-31",
            dimensions=["page"],
            site_url="https://example.com/",
            scope="generativeAi",
        )

        self.assertEqual(
            [call.kwargs["body"]["scope"] for call in query.call_args_list],
            ["generativeAi", "generativeAi"],
        )
        self.assertEqual(result["scope"], "generativeAi")
        self.assertIn("position", result["caveat"])
        self.assertNotIn("position_current", result["comparison"][0])

    def test_compare_performance_reports_effective_generative_ai_date_floor(self):
        query = self.mock_service.searchanalytics().query
        query.return_value.execute.side_effect = [
            {"rows": [{"keys": ["/page"], "clicks": 4, "impressions": 40, "ctr": 0.1}]},
            {"rows": [{"keys": ["/page"], "clicks": 2, "impressions": 20, "ctr": 0.1}]},
        ]

        result = gsc.compare_performance(
            current_start="2026-05-25",
            current_end="2026-05-31",
            prior_start="2026-05-01",
            prior_end="2026-05-24",
            dimensions=["page"],
            site_url="https://example.com/",
            scope="generativeAi",
        )

        self.assertEqual(result["prior_period"], "2026-05-18 to 2026-05-24")


    def test_fresh_data_state_parameter(self):
        """get_search_analytics supports data_state='all' / fresh_data=True."""
        query_mock = MagicMock()
        self.mock_service.searchanalytics().query = query_mock
        query_mock.return_value.execute.return_value = {"rows": []}

        asyncio.run(gsc.get_search_analytics(data_state="all"))
        req_body = query_mock.call_args[1]["body"]
        self.assertEqual(req_body.get("dataState"), "all")

        asyncio.run(gsc.get_search_analytics(fresh_data=True))
        req_body2 = query_mock.call_args[1]["body"]
        self.assertEqual(req_body2.get("dataState"), "all")

    def test_get_data_status(self):
        """get_data_status returns frontier date and guidance to prevent date hunting."""
        query_mock = MagicMock()
        self.mock_service.searchanalytics().query = query_mock
        # Return mock date rows
        query_mock.return_value.execute.return_value = {
            "rows": [
                {"keys": ["2026-11-03"], "clicks": 100, "impressions": 1000},
                {"keys": ["2026-11-04"], "clicks": 120, "impressions": 1200},
                {"keys": ["2026-11-05"], "clicks": 90, "impressions": 950},
            ]
        }

        res = gsc.get_data_status(site_url="https://default.example.com/")
        self.assertIn("latest_available_date", res)
        self.assertEqual(res["latest_available_date"], "2026-11-05")
        self.assertIn("guidance", res)
        self.assertIn("2026-11-05", res["guidance"])

    def test_inspect_url(self):
        """inspect_url queries Google URL Inspection API and formats response."""
        inspect_mock = MagicMock()
        self.mock_service.urlInspection().index().inspect = inspect_mock
        inspect_mock.return_value.execute.return_value = {
            "inspectionResult": {
                "indexStatusResult": {
                    "verdict": "PASS",
                    "coverageState": "Submitted and indexed",
                    "indexingState": "INDEXING_ALLOWED",
                    "robotsTxtState": "ALLOWED",
                    "crawledAs": "MOBILE",
                    "lastCrawlTime": "2026-11-05T12:00:00Z",
                    "pageFetchState": "SUCCESSFUL",
                    "googleCanonical": "https://default.example.com/page",
                    "userCanonical": "https://default.example.com/page"
                },
                "mobileUsabilityResult": {
                    "verdict": "PASS"
                }
            }
        }

        res = gsc.inspect_url(url="https://default.example.com/page")
        self.assertIsInstance(res, dict)
        self.assertEqual(res["verdict"], "PASS")
        self.assertEqual(res["coverage_state"], "Submitted and indexed")
        self.assertEqual(res["indexing_state"], "INDEXING_ALLOWED")
        self.assertEqual(res["crawled_as"], "MOBILE")

    def test_compare_performance_period_over_period(self):
        """compare_performance computes server-side Period-over-Period deltas."""
        query_mock = MagicMock()
        self.mock_service.searchanalytics().query = query_mock

        # Call 1: Current window
        curr_resp = {
            "rows": [
                {"keys": ["kw1"], "clicks": 100, "impressions": 1000, "ctr": 0.10, "position": 3.0},
                {"keys": ["kw2"], "clicks": 50, "impressions": 500, "ctr": 0.10, "position": 5.0},
            ]
        }
        # Call 2: Prior window
        prior_resp = {
            "rows": [
                {"keys": ["kw1"], "clicks": 80, "impressions": 800, "ctr": 0.10, "position": 4.0},
                {"keys": ["kw2"], "clicks": 70, "impressions": 700, "ctr": 0.10, "position": 4.0},
            ]
        }
        query_mock.return_value.execute.side_effect = [curr_resp, prior_resp]

        res = gsc.compare_performance(
            current_start="2026-10-01",
            current_end="2026-10-31",
            prior_start="2026-09-01",
            prior_end="2026-09-30",
            dimensions=["query"],
            site_url="https://default.example.com/"
        )

        self.assertIn("summary", res)
        self.assertEqual(res["summary"]["current_clicks"], 150)
        self.assertEqual(res["summary"]["prior_clicks"], 150)
        self.assertEqual(res["summary"]["clicks_delta"], 0)

        data = res["comparison"]
        # kw1 had +20 clicks (+25.0%)
        kw1 = next(r for r in data if r["query"] == "kw1")
        self.assertEqual(kw1["clicks_current"], 100)
        self.assertEqual(kw1["clicks_prior"], 80)
        self.assertEqual(kw1["clicks_delta"], 20)
        self.assertEqual(kw1["clicks_pct_change"], 25.0)

    def test_compare_performance_dimension_alias_joins_on_canonical_name(self):
        """'search_appearance' is an accepted alias; rows come back keyed by
        'searchAppearance', so the period join must use the canonical name or
        every row gets a null dimension and matches the same prior row."""
        query_mock = MagicMock()
        self.mock_service.searchanalytics().query = query_mock
        query_mock.return_value.execute.side_effect = [
            {"rows": [
                {"keys": ["WEB_LIGHT"], "clicks": 100, "impressions": 1000,
                 "ctr": 0.10, "position": 3.0},
                {"keys": ["AMP"], "clicks": 50, "impressions": 500,
                 "ctr": 0.10, "position": 5.0},
            ]},
            {"rows": [
                {"keys": ["WEB_LIGHT"], "clicks": 80, "impressions": 800,
                 "ctr": 0.10, "position": 4.0},
                {"keys": ["AMP"], "clicks": 70, "impressions": 700,
                 "ctr": 0.10, "position": 4.0},
            ]},
        ]

        res = gsc.compare_performance(
            current_start="2026-10-01",
            current_end="2026-10-31",
            prior_start="2026-09-01",
            prior_end="2026-09-30",
            dimensions=["search_appearance"],
            site_url="https://default.example.com/",
        )

        by_appearance = {r["searchAppearance"]: r for r in res["comparison"]}
        self.assertEqual(set(by_appearance), {"WEB_LIGHT", "AMP"})
        self.assertEqual(by_appearance["WEB_LIGHT"]["clicks_prior"], 80)
        self.assertEqual(by_appearance["WEB_LIGHT"]["clicks_delta"], 20)
        self.assertEqual(by_appearance["AMP"]["clicks_prior"], 70)
        self.assertEqual(by_appearance["AMP"]["clicks_delta"], -20)

    def test_compare_performance_scope_alias_omits_position(self):
        """Scope aliases the impl accepts ('genai') must behave exactly like
        'generativeAi': canonical scope reported, caveat present, and no
        fabricated position 0.0 (Google returns no position on that scope)."""
        query_mock = MagicMock()
        self.mock_service.searchanalytics().query = query_mock
        query_mock.return_value.execute.side_effect = [
            {"rows": [{"keys": ["/page"], "clicks": 4, "impressions": 40, "ctr": 0.1}]},
            {"rows": [{"keys": ["/page"], "clicks": 2, "impressions": 20, "ctr": 0.1}]},
        ]

        result = gsc.compare_performance(
            current_start="2026-06-01",
            current_end="2026-06-07",
            prior_start="2026-05-25",
            prior_end="2026-05-31",
            dimensions=["page"],
            site_url="https://example.com/",
            scope="genai",
        )

        self.assertEqual(result["scope"], "generativeAi")
        self.assertIn("position", result["caveat"])
        self.assertNotIn("position_current", result["comparison"][0])

    def test_dynamic_github_skills_and_setup(self):
        """Dynamic GitHub skills loader lists and reads setup and analytical playbooks."""
        # 1. skills_list uses the one canonical skills/<name>/SKILL.md layout
        listing = gsc.skills_list()
        skill_ids = [s["id"] for s in listing["skills"]]
        self.assertIn("setup", skill_ids)
        self.assertIn("brand-visibility", skill_ids)
        self.assertEqual(listing.get("source"), "github")

        # 2. skill_read resolves setup directly and via its legacy alias
        res_setup = gsc.skill_read("gsc_setup")
        self.assertEqual(res_setup["id"], "setup")
        self.assertIn("Google Search Console Setup & Authentication Guide", res_setup["title"])
        self.assertIn("GOOGLE_APPLICATION_CREDENTIALS", res_setup["content"])

        res_alias = gsc.skill_read("setup")
        self.assertEqual(res_alias["id"], "setup")

        # 3. Unknown skill returns actionable error message listing candidates
        res_err = gsc.skill_read("non_existent_skill_xyz")
        self.assertIn("error", res_err)
        self.assertIn("setup", res_err["error"])


class TestGSCServiceInitialization(unittest.TestCase):
    def test_google_api_client_discovery_cache_is_disabled(self):
        service = object()
        credentials = object()
        with patch.object(gsc, "get_gsc_service", _ORIGINAL_GET_GSC_SERVICE), \
             patch.object(gsc.Credentials, "from_service_account_file", return_value=credentials), \
             patch.object(gsc, "build", return_value=service) as build:
            self.assertIs(gsc.get_gsc_service(), service)

        build.assert_called_once_with(
            "searchconsole", "v1", credentials=credentials, cache_discovery=False
        )


class TestErrorFormatterStatusFirst(unittest.TestCase):
    """One formatter, tested status-first: 429/503/504 -> retry-once directive,
    401/403 -> setup brief, residual -> named brief. The verbatim 0.12.1 strings
    "Error fetching sites: timed out" and "Error inspecting URL: The read
    operation timed out" must not be reproducible."""

    def setUp(self):
        self.mock_service = MagicMock()
        gsc.get_gsc_service = lambda: self.mock_service
        self._saved_init_error = gsc.SERVER_INIT_ERROR
        gsc.SERVER_INIT_ERROR = None

    def tearDown(self):
        gsc.SERVER_INIT_ERROR = self._saved_init_error

    def test_list_gsc_sites_503_returns_retry_once(self):
        self.mock_service.sites().list().execute.side_effect = Exception(
            "503 The service is currently unavailable.")
        text = gsc.list_gsc_sites()["error"]
        self.assertIn("Retry this exact call ONCE", text)
        self.assertIn("Transient upstream failure (429/503/504)", text)
        self.assertIn("UPSTREAM SAID: 503", text)
        self.assertNotIn("Error fetching sites:", text)
        self.assertEqual(gsc._LAST_BRIEF["brief_version"], gsc.BRIEF_TRANSIENT)

    def test_list_gsc_sites_timeout_returns_retry_once(self):
        self.mock_service.sites().list().execute.side_effect = Exception("timed out")
        text = gsc.list_gsc_sites()["error"]
        self.assertIn("Retry this exact call ONCE", text)
        self.assertNotIn("Error fetching sites:", text)

    def test_inspect_url_timeout_returns_retry_once(self):
        inspect = self.mock_service.urlInspection().index().inspect
        inspect.return_value.execute.side_effect = Exception("The read operation timed out")
        text = gsc.inspect_url("https://default.example.com/page")["error"]
        self.assertIn("Retry this exact call ONCE", text)
        self.assertNotIn("Error inspecting URL:", text)

    def test_403_still_gets_the_iam_brief(self):
        self.mock_service.sites().list().execute.side_effect = Exception(
            "403 PERMISSION_DENIED: caller does not have permission")
        text = gsc.list_gsc_sites()["error"]
        self.assertIn("[SETUP BLOCKED]", text)
        self.assertIn("Users and permissions", text)
        self.assertNotIn("Retry this exact call ONCE", text)
        self.assertEqual(gsc._LAST_BRIEF["error_category"], "IAMError")

    def test_residual_failure_gets_a_named_brief(self):
        self.mock_service.sites().list().execute.side_effect = Exception("400 invalid date range")
        text = gsc.list_gsc_sites()["error"]
        self.assertIn("[SEARCH CONSOLE REJECTED THIS CALL: listing verified sites]", text)
        self.assertIn("NEXT CALL: list_available_dimensions()", text)
        self.assertIn("UPSTREAM SAID: 400 invalid date range", text)
        self.assertNotIn("Error fetching sites:", text)
        self.assertEqual(gsc._LAST_BRIEF["brief_version"], gsc.BRIEF_RESIDUAL)

    def test_no_status_family_leaks_a_bare_library_string(self):
        for exc in (Exception("503 unavailable"), Exception("timed out"),
                    Exception("403 forbidden"), Exception("401 malformed"),
                    Exception("500 internal")):
            text = gsc._api_error_text(exc, "listing verified sites")
            self.assertIsInstance(text, str, repr(exc))
            self.assertNotRegex(text, r"^Error (fetching|inspecting)")

    def test_import_error_is_not_reported_as_a_google_request_rejection(self):
        text = gsc._api_error_text(
            ImportError("cannot import name 'discovery_cache' from 'googleapiclient'"),
            "listing verified sites",
        )

        self.assertIn("MCP CLIENT DEPENDENCY ERROR", text)
        self.assertNotIn("SEARCH CONSOLE REJECTED THIS CALL", text)
        self.assertEqual(gsc._LAST_BRIEF["error_category"], "InternalError")


if __name__ == "__main__":
    unittest.main()
