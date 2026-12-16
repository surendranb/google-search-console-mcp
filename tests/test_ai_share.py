"""SUR-521 / 0.13.2: get_ai_share divides generativeAi by overall and guards
the double-count trap; generativeAi-scope calls the API refuses are refused
before the request leaves the server."""

import asyncio
import os
import sys
import types
import unittest
from unittest.mock import MagicMock

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO_ROOT)


def _install_stubs():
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

    fake_sa = os.path.join(REPO_ROOT, "tests", "_fake_sa.json")
    if not os.path.exists(fake_sa):
        with open(fake_sa, "w") as f:
            f.write("{}")
    os.environ["GOOGLE_APPLICATION_CREDENTIALS"] = fake_sa
    os.environ.setdefault("GSC_SITE_URL", "https://example.com/")


_install_stubs()

import gsc_mcp_server  # noqa: E402


class GetAiShareTests(unittest.TestCase):
    def setUp(self):
        self.bodies = []
        self.ai_payload = {"rows": []}
        self.overall_payload = {"rows": []}
        self.service = MagicMock()

        def _query(siteUrl=None, body=None, **kwargs):
            self.bodies.append(dict(body or {}))
            resp = MagicMock()
            if (body or {}).get("scope") == "generativeAi":
                resp.execute.return_value = self.ai_payload
            else:
                resp.execute.return_value = self.overall_payload
            return resp

        self.service.searchanalytics.return_value.query.side_effect = _query
        self._orig = gsc_mcp_server.get_gsc_service
        gsc_mcp_server.get_gsc_service = lambda: self.service

    def tearDown(self):
        gsc_mcp_server.get_gsc_service = self._orig

    def test_shares_at_page_grain_and_double_count_warning(self):
        self.ai_payload = {"rows": [
            {"keys": ["/a"], "clicks": 5, "impressions": 20, "ctr": 0.25},
            {"keys": ["/b"], "clicks": 1, "impressions": 10, "ctr": 0.1},
        ]}
        self.overall_payload = {"rows": [
            {"keys": ["/a"], "clicks": 50, "impressions": 200, "ctr": 0.25, "position": 4.2},
            {"keys": ["/b"], "clicks": 99, "impressions": 190, "ctr": 0.52, "position": 8.1},
        ]}

        result = gsc_mcp_server.get_ai_share(
            start_date="2026-06-01", end_date="2026-06-10",
            dimensions=["page"], site_url="https://example.com/")

        self.assertNotIn("error", result, msg=result)
        self.assertEqual([b.get("scope") for b in self.bodies], ["generativeAi", None])
        self.assertEqual([b["startDate"] for b in self.bodies], ["2026-06-01", "2026-06-01"])
        self.assertEqual([b["dimensions"] for b in self.bodies], [["page"], ["page"]])

        rows = {r["page"]: r for r in result["rows"]}
        self.assertEqual(rows["/a"]["ai_share_impressions"], 10.0)
        self.assertEqual(rows["/a"]["ai_share_clicks"], 10.0)
        self.assertEqual(rows["/b"]["ai_share_impressions"], 5.26)
        self.assertIsNone(next(iter(result["rows"])) .get("position"))

        self.assertEqual(result["totals"]["overall_impressions"], 390)
        self.assertEqual(result["totals"]["ai_impressions"], 30)
        self.assertEqual(result["totals"]["ai_share_impressions"], 7.69)
        self.assertEqual(result["totals"]["ai_share_clicks"], round(6 / 149 * 100, 2))

        self.assertIn("DO NOT ADD", result["warning"])
        self.assertIn("ALREADY INCLUDES", result["warning"])
        self.assertEqual(result["share_unit"], "percent")
        self.assertFalse(result["metadata"]["truncated"])

    def test_no_ai_rows_means_zero_share_not_an_error(self):
        self.ai_payload = {"rows": []}
        self.overall_payload = {"rows": [
            {"keys": ["2026-06-01"], "clicks": 4, "impressions": 40, "ctr": 0.1, "position": 3.0},
        ]}

        result = gsc_mcp_server.get_ai_share(
            start_date="2026-06-01", end_date="2026-06-01", dimensions=["date"])

        self.assertNotIn("error", result, msg=result)
        self.assertEqual(result["rows"][0]["ai_share_impressions"], 0.0)
        self.assertEqual(result["totals"]["ai_share_clicks"], 0.0)

    def test_overall_zero_yields_null_share(self):
        self.overall_payload = {"rows": []}
        self.ai_payload = {"rows": []}
        result = gsc_mcp_server.get_ai_share(
            start_date="2026-06-01", end_date="2026-06-01", dimensions=["date"])
        self.assertIsNone(result["totals"]["ai_share_impressions"])
        self.assertIn("No rows", result["note"])

    def test_early_start_clamps_both_queries_to_the_floor(self):
        result = gsc_mcp_server.get_ai_share(
            start_date="2026-01-01", end_date="2026-06-10", dimensions=["date"])
        self.assertEqual([b["startDate"] for b in self.bodies], ["2026-05-18", "2026-05-18"])
        self.assertEqual(result["start_date"], "2026-05-18")
        self.assertIn("2026-05-18", result["date_clamp"])
        self.assertIn("no data before", result["date_clamp"])

    def test_end_before_floor_is_refused_without_api_call(self):
        result = gsc_mcp_server.get_ai_share(
            start_date="2026-05-01", end_date="2026-05-17", dimensions=["date"])
        self.assertIn("error", result)
        self.assertIn("2026-05-18", result["error"])
        self.assertEqual(self.bodies, [])

    def test_swapped_dates_refused(self):
        result = gsc_mcp_server.get_ai_share(
            start_date="2026-06-10", end_date="2026-06-01", dimensions=["date"])
        self.assertIn("error", result)
        self.assertEqual(self.bodies, [])

    def test_query_grain_refused_before_any_api_call(self):
        result = gsc_mcp_server.get_ai_share(
            start_date="2026-06-01", end_date="2026-06-10", dimensions=["query"])
        self.assertIn("error", result)
        self.assertIn("query", result["error"])
        self.assertEqual(self.bodies, [])

    def test_image_search_type_refused_before_any_api_call(self):
        result = gsc_mcp_server.get_ai_share(
            start_date="2026-06-01", end_date="2026-06-10",
            dimensions=["date"], search_type="image")
        self.assertIn("error", result)
        for allowed in ("web", "webMultimodal", "discover"):
            self.assertIn(allowed, result["error"])
        self.assertEqual(self.bodies, [])

    def test_query_filter_refused_before_any_api_call(self):
        result = gsc_mcp_server.get_ai_share(
            start_date="2026-06-01", end_date="2026-06-10", dimensions=["date"],
            filters=[{"dimension": "query", "operator": "equals", "expression": "ai"}])
        self.assertIn("error", result)
        self.assertEqual(self.bodies, [])

    def test_discover_has_no_device_split(self):
        result = gsc_mcp_server.get_ai_share(
            start_date="2026-06-01", end_date="2026-06-10",
            dimensions=["device"], search_type="discover")
        self.assertIn("error", result)
        self.assertIn("device", result["error"])
        self.assertEqual(self.bodies, [])

    def test_truncated_queries_are_flagged(self):
        self.ai_payload = {"rows": [{"keys": ["2026-06-01"], "clicks": 1, "impressions": 5}]}
        self.overall_payload = {"rows": [{"keys": ["2026-06-01"], "clicks": 2, "impressions": 10}]}
        result = gsc_mcp_server.get_ai_share(
            start_date="2026-06-01", end_date="2026-06-01",
            dimensions=["date"], row_limit=1)
        self.assertTrue(result["metadata"]["truncated"])
        self.assertIn("truncated", result["truncated_note"].lower())

    def test_tool_schema_exposes_only_ai_share_grains_and_the_guard(self):
        tools = asyncio.run(gsc_mcp_server.mcp.list_tools())
        tool = next(t for t in tools if t.name == "get_ai_share")
        prop = tool.input_schema["properties"]["dimensions"]
        self.assertEqual(set(prop["items"]["enum"]),
                         {"date", "page", "country", "device"})
        self.assertIn("double-count", tool.description.lower())
        self.assertIn("ALREADY INCLUDES", tool.description)
        self.assertNotIn("query", prop["items"]["enum"])

    def test_generative_ai_scope_omits_position_from_rows(self):
        self.ai_payload = {"rows": [
            {"keys": ["2026-06-01"], "clicks": 3, "impressions": 30, "ctr": 0.1},
        ]}
        result = asyncio.run(gsc_mcp_server.get_search_analytics(
            start_date="2026-06-01", end_date="2026-06-01",
            dimensions=["date"], scope="generativeAi"))
        self.assertNotIn("error", result, msg=result)
        self.assertNotIn("position", result["data"][0])
        self.assertIn("double-count", result["caveat"])


if __name__ == "__main__":
    unittest.main()
