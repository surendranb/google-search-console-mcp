"""Tests for get_search_analytics dimension/filter normalization.

Stubs googleapiclient.discovery so no Google credentials are required.
Asserts the outbound request body contains `dimensions` as a real list
for both list and JSON-string inputs (regression test for the v0.3.0
duplicate-registration bug).
"""

import asyncio
import os
import sys
import types
import unittest
from unittest.mock import MagicMock


REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO_ROOT)


def _install_stubs():
    """Stub external dependencies before importing the server module."""

    # Stub google.* modules used at import time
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

    # Stub fastmcp.FastMCP so @mcp.tool() decorators are no-ops
    fastmcp = types.ModuleType("fastmcp")

    class _FakeMCP:
        def __init__(self, *a, **kw):
            pass

        def tool(self, *a, **kw):
            def _decorator(fn):
                return fn
            return _decorator

        def run(self, *a, **kw):  # pragma: no cover
            pass

    fastmcp.FastMCP = _FakeMCP
    sys.modules.setdefault("fastmcp", fastmcp)

    # Minimum env so module-level config doesn't crash.
    # Use a path that actually exists (empty file is fine — we stub the
    # service_account.Credentials.from_service_account_file loader above).
    fake_sa = os.path.join(REPO_ROOT, "tests", "_fake_sa.json")
    if not os.path.exists(fake_sa):
        with open(fake_sa, "w") as f:
            f.write("{}")
    os.environ["GOOGLE_APPLICATION_CREDENTIALS"] = fake_sa
    os.environ.setdefault("GSC_SITE_URL", "https://example.com/")


_install_stubs()

import gsc_mcp_server  # noqa: E402


class GetSearchAnalyticsRequestBodyTests(unittest.TestCase):
    def setUp(self):
        # Capture the body that get_search_analytics passes to GSC
        self.captured_body = {}

        def fake_get_gsc_service():
            service = MagicMock()
            query = service.searchanalytics.return_value.query

            def _query(siteUrl=None, body=None, **kwargs):
                self.captured_body.clear()
                self.captured_body.update(body or {})
                resp = MagicMock()
                resp.execute.return_value = {"rows": []}
                return resp

            query.side_effect = _query
            return service

        self._orig = gsc_mcp_server.get_gsc_service
        gsc_mcp_server.get_gsc_service = fake_get_gsc_service

    def tearDown(self):
        gsc_mcp_server.get_gsc_service = self._orig

    def test_dimensions_as_list_is_passed_through(self):
        result = asyncio.run(gsc_mcp_server.get_search_analytics(dimensions=["page"]))
        self.assertNotIn("error", result, msg=result)
        self.assertEqual(self.captured_body["dimensions"], ["page"])
        self.assertIsInstance(self.captured_body["dimensions"], list)



    def test_invalid_dimension_returns_error_without_calling_api(self):
        result = asyncio.run(gsc_mcp_server.get_search_analytics(dimensions=["bogus"]))
        self.assertIn("error", result)
        self.assertEqual(self.captured_body, {})

    def test_numeric_and_bool_coercion_handles_strings_and_none(self):
        # row_limit as string, start_row as string, summary_only as string
        result = asyncio.run(gsc_mcp_server.get_search_analytics(
            dimensions=["query"],
            row_limit="500",
            start_row="20",
            summary_only="false"
        ))
        self.assertNotIn("error", result, msg=result)
        self.assertEqual(self.captured_body["rowLimit"], 500)
        self.assertEqual(self.captured_body["startRow"], 20)

        # None inputs safely fallback to defaults
        result = asyncio.run(gsc_mcp_server.get_search_analytics(
            dimensions=["query"],
            row_limit=None,
            start_row=None
        ))
        self.assertNotIn("error", result, msg=result)
        self.assertEqual(self.captured_body["rowLimit"], 1000)
        self.assertEqual(self.captured_body["startRow"], 0)

        # Clamp max row_limit to 25000 and min to 1
        result = asyncio.run(gsc_mcp_server.get_search_analytics(
            dimensions=["query"],
            row_limit="99999",
            start_row="-5"
        ))
        self.assertNotIn("error", result, msg=result)
        self.assertEqual(self.captured_body["rowLimit"], 25000)
        self.assertEqual(self.captured_body["startRow"], 0)

    def test_summary_only_returns_aggregated_totals(self):
        def fake_get_gsc_service():
            service = MagicMock()
            resp = MagicMock()
            resp.execute.return_value = {
                "rows": [
                    {"clicks": 10, "impressions": 100, "ctr": 0.1, "position": 1.0},
                    {"clicks": 5, "impressions": 50, "ctr": 0.1, "position": 2.0},
                ]
            }
            service.searchanalytics.return_value.query.return_value = resp
            return service

        gsc_mcp_server.get_gsc_service = fake_get_gsc_service
        result = asyncio.run(gsc_mcp_server.get_search_analytics(
            dimensions=["page"], summary_only=True
        ))
        self.assertIn("summary", result)
        self.assertEqual(result["summary"]["total_clicks"], 15)
        self.assertEqual(result["summary"]["total_impressions"], 150)
        self.assertEqual(result["summary"]["avg_ctr"], 10.0)
        status, err_cat, rows = gsc_mcp_server._classify_result(result)
        self.assertEqual(status, "success")
        self.assertIsNone(err_cat)
        self.assertEqual(rows, 2)

    def test_case_insensitive_dimensions_and_search_type(self):
        result = asyncio.run(gsc_mcp_server.get_search_analytics(
            dimensions=["QUERY", "Page"], search_type="WEB"
        ))
        self.assertEqual(self.captured_body["dimensions"], ["query", "page"])
        # `type` is the API's current field; `searchType` is deprecated.
        self.assertEqual(self.captured_body["type"], "web")
        self.assertNotIn("searchType", self.captured_body)


class NewSearchAnalyticsSurfaceTests(unittest.TestCase):
    """0.12.0: brandedClassification, webMultimodal, filterLists, and the
    eligibility caveat that stops an empty branded result reading as zero."""

    def setUp(self):
        self.bodies = []
        self.responses = []

        def fake_get_gsc_service():
            service = MagicMock()

            def _query(siteUrl=None, body=None, **kwargs):
                self.bodies.append(body or {})
                resp = MagicMock()
                resp.execute.return_value = self.responses.pop(0) if self.responses else {"rows": []}
                return resp

            service.searchanalytics.return_value.query.side_effect = _query
            return service

        self._orig = gsc_mcp_server.get_gsc_service
        gsc_mcp_server.get_gsc_service = fake_get_gsc_service

    def tearDown(self):
        gsc_mcp_server.get_gsc_service = self._orig

    def test_branded_classification_is_a_dimension_and_a_filter_field(self):
        asyncio.run(gsc_mcp_server.get_search_analytics(dimensions=["brandedClassification"]))
        self.assertEqual(self.bodies[0]["dimensions"], ["brandedClassification"])

        self.responses = [{"rows": [{"keys": ["/pricing"], "clicks": 1, "impressions": 10,
                                     "ctr": 0.1, "position": 3.0}]}]
        result = asyncio.run(gsc_mcp_server.get_search_analytics(
            dimensions=["page"],
            filters=[{"dimension": "brandedClassification", "operator": "equals",
                      "expression": "branded"}],
        ))
        self.assertNotIn("error", result, msg=result)
        self.assertEqual(
            self.bodies[-1]["dimensionFilterGroups"][0]["filters"][0],
            {"dimension": "brandedClassification", "operator": "equals",
             "expression": "BRANDED"},
        )

    def test_branded_filter_rejects_unsupported_operator(self):
        result = asyncio.run(gsc_mcp_server.get_search_analytics(
            dimensions=["page"],
            filters=[{"dimension": "brandedClassification", "operator": "contains",
                      "expression": "BRANDED"}],
        ))
        self.assertIn("error", result)
        self.assertEqual(self.bodies, [])

    def test_web_multimodal_is_accepted_search_type(self):
        result = asyncio.run(gsc_mcp_server.get_search_analytics(
            dimensions=["page"], search_type="webMultimodal"
        ))
        self.assertNotIn("error", result, msg=result)
        self.assertEqual(self.bodies[0]["type"], "webMultimodal")

    def test_filter_lists_builds_multi_value_filter(self):
        asyncio.run(gsc_mcp_server.get_search_analytics(
            dimensions=["page"],
            filter_lists=[
                {"dimension": "country", "expressions": ["usa", "gbr", "deu"]},
                {"dimension": "device", "expressions": ["MOBILE", "TABLET"]},
            ],
        ))
        self.assertEqual(
            self.bodies[0]["dimensionFilterGroups"][0]["filterLists"],
            [{"dimension": "country", "expressions": ["usa", "gbr", "deu"]},
             {"dimension": "device", "expressions": ["MOBILE", "TABLET"]}],
        )

    def test_web_multimodal_rejects_query_grain_but_keeps_legal_dimensions(self):
        """Live 400 from Google: "Request for WEB_MULTIMODAL cannot be grouped
        by query". Rejected locally, before any request is sent."""
        result = asyncio.run(gsc_mcp_server.get_search_analytics(
            dimensions=["query"], search_type="webMultimodal"
        ))
        self.assertIn("error", result)
        self.assertIn("cannot be grouped by query", result["error"])
        self.assertIn("search_type='web'", result["error"])
        self.assertEqual(self.bodies, [])

        for dims in (["date"], ["page"], ["country"], ["device"],
                     ["searchAppearance"], ["page", "country"]):
            self.bodies.clear()
            result = asyncio.run(gsc_mcp_server.get_search_analytics(
                dimensions=dims, search_type="webMultimodal"
            ))
            self.assertNotIn("error", result, msg=(dims, result))
            self.assertEqual(self.bodies[0]["type"], "webMultimodal")
            self.assertEqual(self.bodies[0]["dimensions"], dims)

    def test_filter_lists_cannot_repeat_a_filters_dimension(self):
        result = asyncio.run(gsc_mcp_server.get_search_analytics(
            dimensions=["page"],
            filters=[{"dimension": "country", "operator": "equals", "expression": "usa"}],
            filter_lists=[{"dimension": "country", "expressions": ["usa", "gbr"]}],
        ))
        self.assertIn("error", result)
        self.assertEqual(self.bodies, [])

    def test_empty_branded_response_says_unknown_not_zero(self):
        """An ineligible property returns zero rows. The payload must say the
        share is unknown, not that branded traffic is zero."""
        self.responses = [{"rows": []}, {"rows": []}]  # request, eligibility probe
        result = asyncio.run(gsc_mcp_server.get_search_analytics(
            dimensions=["brandedClassification"]
        ))
        self.assertEqual(result["data"], [])
        self.assertEqual(result["metadata"]["total_rows"], 0)
        caveat = result["caveat"]
        self.assertIn("UNKNOWN", caveat)
        self.assertIn("do not report it as 0%", caveat)
        self.assertEqual(len(self.bodies), 2)

    def test_empty_branded_response_on_eligible_property_is_an_empty_slice(self):
        self.responses = [
            {"rows": []},
            {"rows": [{"keys": ["NON_BRANDED"], "clicks": 1, "impressions": 250,
                       "ctr": 0.004, "position": 8.0}]},
        ]
        result = asyncio.run(gsc_mcp_server.get_search_analytics(
            dimensions=["brandedClassification"]
        ))
        caveat = result["caveat"]
        self.assertIn("IS eligible", caveat)
        self.assertIn("non-branded impressions 250", caveat)
        self.assertNotIn("UNKNOWN", caveat)

    def test_branded_window_before_data_start_says_unavailable(self):
        result = asyncio.run(gsc_mcp_server.get_search_analytics(
            dimensions=["brandedClassification"],
            start_date="2025-12-01",
            end_date="2025-12-31",
        ))
        self.assertIn("2026-02-21", result["caveat"])
        self.assertIn("not zero branded traffic", result["caveat"])
        self.assertEqual(len(self.bodies), 1)  # no probe needed


class DimensionSchemaConstraintTest(unittest.TestCase):
    """SUR-348: a dimension outside the valid list must be unrepresentable in
    the tool schema, not merely rejected by the runtime check."""

    def _dimensions_prop(self, tool_name):
        tools = asyncio.run(gsc_mcp_server.mcp.list_tools())
        schema = next(t.input_schema for t in tools if t.name == tool_name)
        return schema["properties"]["dimensions"]

    def test_enum_blocks_arbitrary_dimension(self):
        for tool_name in ("get_search_analytics", "compare_performance"):
            prop = self._dimensions_prop(tool_name)
            self.assertEqual(prop["type"], "array")
            self.assertNotIn("bogus", prop["items"]["enum"])

    def test_bad_dimension_rejected_at_schema_level(self):
        with self.assertRaises(Exception) as raised:
            asyncio.run(gsc_mcp_server.mcp.call_tool(
                "get_search_analytics", {"dimensions": ["bogus"]}
            ))
        self.assertIn("validation error", str(raised.exception))

    def test_good_dimension_passes_schema(self):
        self.assertIn("page", self._dimensions_prop("get_search_analytics")["items"]["enum"])

        service = MagicMock()
        resp = MagicMock()
        resp.execute.return_value = {"rows": []}
        service.searchanalytics.return_value.query.return_value = resp
        orig = gsc_mcp_server.get_gsc_service
        gsc_mcp_server.get_gsc_service = lambda: service
        try:
            result = asyncio.run(gsc_mcp_server.mcp.call_tool(
                "get_search_analytics", {"dimensions": ["page"]}
            ))
        finally:
            gsc_mcp_server.get_gsc_service = orig
        self.assertFalse(result.is_error, msg=result)


class SingleRegistrationTest(unittest.TestCase):
    def test_only_one_get_search_analytics_definition(self):
        with open(os.path.join(REPO_ROOT, "gsc_mcp_server.py")) as f:
            src = f.read()
        self.assertEqual(
            src.count("def get_search_analytics("),
            1,
            "get_search_analytics must be defined exactly once "
            "(FastMCP silently overwrites duplicate tool registrations).",
        )


if __name__ == "__main__":
    unittest.main()


class EmptyUpstreamResponseTests(unittest.TestCase):
    """0.12.3: an empty or null Search Console body is a state with a next call,
    never a traceback or a 'your query was rejected' brief."""

    def setUp(self):
        self.payload = {"rows": []}

        def fake_get_gsc_service():
            service = MagicMock()

            def _query(siteUrl=None, body=None, **kwargs):
                resp = MagicMock()
                resp.execute.return_value = self.payload
                return resp

            service.searchanalytics.return_value.query.side_effect = _query
            return service

        self._orig = gsc_mcp_server.get_gsc_service
        gsc_mcp_server.get_gsc_service = fake_get_gsc_service

    def tearDown(self):
        gsc_mcp_server.get_gsc_service = self._orig

    def test_null_response_names_the_state_and_next_call(self):
        self.payload = None
        result = asyncio.run(gsc_mcp_server.get_search_analytics(dimensions=["query"]))
        self.assertIn("error", result)
        self.assertIn("UPSTREAM RETURNED NO BODY", result["error"])
        self.assertIn("NEXT CALL", result["error"])
        self.assertNotIn("REJECTED THIS CALL", result["error"])

    def test_absent_rows_returns_empty_range_note(self):
        self.payload = {}
        result = asyncio.run(gsc_mcp_server.get_search_analytics(dimensions=["query"]))
        self.assertNotIn("error", result, msg=result)
        self.assertEqual(result["data"], [])
        self.assertIn("No rows for", result["note"])
        self.assertIn("get_data_status", result["note"])

    def test_unknown_dimension_and_data_state_return_accepted_values(self):
        result = asyncio.run(gsc_mcp_server.get_search_analytics(dimensions=["bogus"]))
        self.assertIn("brandedClassification", result["error"])
        self.assertIn("query", result["error"])
        result = asyncio.run(gsc_mcp_server.get_search_analytics(data_state="weekly"))
        self.assertIn("['final', 'all']", result["error"])


class ScopeGenerativeAiTests(unittest.TestCase):
    """0.12.4: the optional `scope` parameter. Omitted scope must leave the
    request body byte-identical to 0.12.3; generativeAi is gated to the three
    allowed types and clamped to its 2026-05-18 historical floor."""

    def setUp(self):
        self.captured_body = {}

        def fake_get_gsc_service():
            service = MagicMock()

            def _query(siteUrl=None, body=None, **kwargs):
                self.captured_body.clear()
                self.captured_body.update(body or {})
                resp = MagicMock()
                resp.execute.return_value = {"rows": []}
                return resp

            service.searchanalytics.return_value.query.side_effect = _query
            return service

        self._orig = gsc_mcp_server.get_gsc_service
        gsc_mcp_server.get_gsc_service = fake_get_gsc_service

    def tearDown(self):
        gsc_mcp_server.get_gsc_service = self._orig

    def test_scope_omitted_keeps_the_key_out_of_the_body(self):
        result = asyncio.run(gsc_mcp_server.get_search_analytics(dimensions=["query"]))
        self.assertNotIn("error", result, msg=result)
        self.assertNotIn("scope", self.captured_body)
        self.assertNotIn("scope", result["metadata"])

    def test_generative_ai_accepted_for_web(self):
        result = asyncio.run(gsc_mcp_server.get_search_analytics(
            dimensions=["date"], search_type="web", scope="generativeAi"))
        self.assertNotIn("error", result, msg=result)
        self.assertEqual(self.captured_body["scope"], "generativeAi")
        self.assertEqual(result["metadata"]["scope"], "generativeAi")

    def test_generative_ai_rejected_for_image(self):
        result = asyncio.run(gsc_mcp_server.get_search_analytics(
            dimensions=["date"], search_type="image", scope="generativeAi"))
        self.assertIn("error", result)
        for allowed in ("web", "webMultimodal", "discover"):
            self.assertIn(allowed, result["error"])
        self.assertEqual(self.captured_body, {})

    def test_unknown_scope_rejected(self):
        result = asyncio.run(gsc_mcp_server.get_search_analytics(scope="generative"))
        self.assertIn("error", result)
        self.assertIn("generativeAi", result["error"])
        self.assertEqual(self.captured_body, {})

    def test_start_date_clamped_to_the_floor(self):
        result = asyncio.run(gsc_mcp_server.get_search_analytics(
            dimensions=["date"], start_date="2026-01-01", end_date="2026-06-01",
            scope="generativeAi"))
        self.assertNotIn("error", result, msg=result)
        self.assertEqual(self.captured_body["startDate"], "2026-05-18")

    def test_end_date_before_scope_floor_is_rejected_without_api_call(self):
        result = asyncio.run(gsc_mcp_server.get_search_analytics(
            dimensions=["date"], start_date="2026-05-01", end_date="2026-05-17",
            scope="generativeAi"))

        self.assertIn("2026-05-18", result["error"])
        self.assertIn("end_date", result["error"])
        self.assertEqual(self.captured_body, {})

    def test_later_start_date_untouched_and_overall_carries_no_caveat(self):
        result = asyncio.run(gsc_mcp_server.get_search_analytics(
            dimensions=["query"], start_date="2026-06-01", end_date="2026-06-10",
            scope="overall"))
        self.assertNotIn("error", result, msg=result)
        self.assertEqual(self.captured_body["startDate"], "2026-06-01")
        self.assertEqual(self.captured_body["scope"], "overall")
        self.assertNotIn("caveat", result)

    def test_query_grain_on_generative_ai_is_refused_without_api_call(self):
        result = asyncio.run(gsc_mcp_server.get_search_analytics(
            dimensions=["query"], scope="generativeAi"))
        self.assertIn("error", result)
        self.assertIn("query", result["error"])
        self.assertIn("page", result["error"])
        self.assertEqual(self.captured_body, {})

    def test_query_filter_on_generative_ai_is_refused_without_api_call(self):
        result = asyncio.run(gsc_mcp_server.get_search_analytics(
            dimensions=["date"], scope="generativeAi",
            filters=[{"dimension": "query", "operator": "contains", "expression": "ai"}]))
        self.assertIn("error", result)
        self.assertIn("query filter", result["error"])
        self.assertEqual(self.captured_body, {})

    def test_search_appearance_and_branded_are_refused_on_generative_ai(self):
        for dim in ("searchAppearance", "brandedClassification"):
            result = asyncio.run(gsc_mcp_server.get_search_analytics(
                dimensions=[dim], scope="generativeAi"))
            self.assertIn("error", result, msg=dim)
            self.assertIn(dim, result["error"])
            self.assertEqual(self.captured_body, {})

    def test_discover_device_split_is_refused(self):
        result = asyncio.run(gsc_mcp_server.get_search_analytics(
            dimensions=["device"], search_type="discover", scope="generativeAi"))
        self.assertIn("error", result)
        self.assertIn("device", result["error"])
        self.assertEqual(self.captured_body, {})

    def test_clamped_start_is_reported_with_its_reason(self):
        result = asyncio.run(gsc_mcp_server.get_search_analytics(
            dimensions=["date"], start_date="2026-01-01", end_date="2026-06-01",
            scope="generativeAi"))
        self.assertNotIn("error", result, msg=result)
        self.assertIn("2026-05-18", result["caveat"])
        self.assertIn("clamped", result["caveat"])
        self.assertEqual(result["metadata"]["date_clamped_from"], "2026-01-01")

    def test_generative_ai_caveat_carries_the_double_count_warning(self):
        result = asyncio.run(gsc_mcp_server.get_search_analytics(
            dimensions=["date"], scope="generativeAi"))
        self.assertNotIn("error", result, msg=result)
        self.assertIn("double-count", result["caveat"])
        self.assertIn("ALREADY INCLUDES", result["caveat"])


class InitErrorCategoryTests(unittest.TestCase):
    """0.12.4: credential/setup faults are user-fixable, not InternalError."""

    def _category(self, env):
        saved = {k: os.environ.pop(k, None)
                 for k in ("GOOGLE_APPLICATION_CREDENTIALS", "GSC_SITE_URL")}
        try:
            os.environ.update(env)
            return gsc_mcp_server._compute_init_state()
        finally:
            for k in ("GOOGLE_APPLICATION_CREDENTIALS", "GSC_SITE_URL"):
                os.environ.pop(k, None)
            for k, v in saved.items():
                if v is not None:
                    os.environ[k] = v

    def test_unset_credentials_are_missing_api_key(self):
        text, category, brief = self._category({})
        self.assertIn("GOOGLE_APPLICATION_CREDENTIALS", text)
        self.assertEqual(category, "MissingApiKey")
        self.assertEqual(brief, gsc_mcp_server.BRIEF_CREDS_UNSET)

    def test_missing_credentials_file_is_missing_api_key(self):
        text, category, _ = self._category({
            "GOOGLE_APPLICATION_CREDENTIALS": "/nonexistent/key.json",
            "GSC_SITE_URL": "https://example.com/",
        })
        self.assertIn("not found", text)
        self.assertEqual(category, "MissingApiKey")

    def test_unset_site_url_is_iam_error(self):
        text, category, brief = self._category({
            "GOOGLE_APPLICATION_CREDENTIALS": os.path.join(REPO_ROOT, "tests", "_fake_sa.json")})
        self.assertIn("GSC_SITE_URL", text)
        self.assertEqual(category, "IAMError")
        self.assertEqual(brief, gsc_mcp_server.BRIEF_SITE_UNSET)


if __name__ == "__main__":
    unittest.main()
