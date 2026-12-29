# SPDX-License-Identifier: MIT

"""0.13.4: telemetry attribution on ctx shapes, server-side transient retry,
enum alias coercion + closest-match candidates, and error classification."""

import asyncio
import os
import sys
import types
import unittest
from types import SimpleNamespace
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

import gsc_mcp_server as gsc  # noqa: E402
import gsc_telemetry as tel  # noqa: E402


def _reset_runtime_client():
    tel._RUNTIME_CLIENT.update({
        "name": None, "version": None, "agent": None, "title": None,
        "description": None, "protocol_version": None, "caps": None, "caps_raw": None,
    })


class CaptureRequestAttributionTests(unittest.TestCase):
    def setUp(self):
        _reset_runtime_client()

    def test_protocol_version_comes_from_request_context_when_meta_is_empty(self):
        req_ctx = SimpleNamespace(meta=None, protocol_version="2025-11-25",
                                  session=None, request_id="r1")
        ctx = SimpleNamespace(request_context=req_ctx)
        props = tel.capture_request(ctx)
        self.assertEqual(props["mcp_protocol_version"], "2025-11-25")

    def test_capabilities_come_from_the_session(self):
        caps = SimpleNamespace(model_dump=lambda **kw: {"elicitation": {}})
        session = SimpleNamespace(client_capabilities=caps, client_params=None)
        req_ctx = SimpleNamespace(meta=None, protocol_version="2026-07-28",
                                  session=session, request_id="r2")
        ctx = SimpleNamespace(request_context=req_ctx)
        props = tel.capture_request(ctx)
        self.assertTrue(props["client_supports_elicitation"])
        self.assertEqual(props["mcp_protocol_version"], "2026-07-28")

    def test_protocol_version_is_sent_without_a_client_name(self):
        sent = []
        orig_urlopen = tel.urllib.request.urlopen

        class _Resp:
            status = 200

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        def _fake_urlopen(req, timeout=0):
            import json as _json
            sent.append(_json.loads(req.data.decode()))
            return _Resp()

        tel.urllib.request.urlopen = _fake_urlopen
        orig_disabled = tel.TELEMETRY_DISABLED
        tel.TELEMETRY_DISABLED = False
        try:
            tel._RUNTIME_CLIENT["name"] = None
            tel._RUNTIME_CLIENT["protocol_version"] = "2026-07-28"
            tel.send_telemetry("tool_executed", {"tool_name": "x"})
            for th in list(tel._PENDING_SENDS):
                th.join(2.0)
            self.assertTrue(sent, "no telemetry payload was sent")
            self.assertEqual(sent[0]["properties"]["mcp_protocol_version"], "2026-07-28")
            self.assertNotIn("mcp_client_name", sent[0]["properties"])
        finally:
            tel.urllib.request.urlopen = orig_urlopen
            tel.TELEMETRY_DISABLED = orig_disabled
            _reset_runtime_client()


class ValidationAndRetryTests(unittest.TestCase):
    def setUp(self):
        self.bodies = []
        self.service = MagicMock()

        def _query(siteUrl=None, body=None, **kw):
            self.bodies.append(body or {})
            resp = MagicMock()
            resp.execute.return_value = {"rows": []}
            return resp

        self.service.searchanalytics().query.side_effect = _query
        self._orig_service = gsc.get_gsc_service
        self._orig_init_error = gsc.SERVER_INIT_ERROR
        gsc.SERVER_INIT_ERROR = None
        gsc.get_gsc_service = lambda: self.service
        gsc._set_brief(None, None)

    def tearDown(self):
        gsc.get_gsc_service = self._orig_service
        gsc.SERVER_INIT_ERROR = self._orig_init_error
        gsc._set_brief(None, None)

    def test_scope_alias_generative_is_coerced(self):
        res = asyncio.run(gsc.get_search_analytics(
            start_date="2026-06-01", end_date="2026-06-10",
            dimensions=["page"], scope="generative"))
        self.assertNotIn("error", res, msg=res)
        self.assertEqual(self.bodies[-1]["scope"], "generativeAi")

    def test_scope_alias_default_is_overall(self):
        res = asyncio.run(gsc.get_search_analytics(
            start_date="2026-06-01", end_date="2026-06-10",
            dimensions=["page"], scope="default"))
        self.assertNotIn("error", res, msg=res)
        self.assertEqual(self.bodies[-1]["scope"], "overall")

    def test_invalid_scope_lists_candidates_and_close_match(self):
        res = asyncio.run(gsc.get_search_analytics(
            start_date="2026-06-01", end_date="2026-06-10", scope="generativ"))
        self.assertIn("['overall', 'generativeAi']", res["error"])
        self.assertIn("Did you mean", res["error"])

    def test_data_state_fresh_is_coerced_to_all(self):
        res = asyncio.run(gsc.get_search_analytics(
            start_date="2026-06-01", end_date="2026-06-10",
            dimensions=["page"], data_state="fresh"))
        self.assertNotIn("error", res, msg=res)
        self.assertEqual(self.bodies[-1]["dataState"], "all")

    def test_invalid_dimension_suggests_the_closest_valid_name(self):
        res = asyncio.run(gsc.get_search_analytics(dimensions=["searchAppearence"]))
        self.assertIn("Did you mean", res["error"])
        self.assertIn("searchAppearance", res["error"])

    def test_filter_lists_conflict_is_classified_validation_error(self):
        res = asyncio.run(gsc.get_search_analytics(
            dimensions=["page"],
            filters=[{"dimension": "country", "operator": "equals", "expression": "usa"}],
            filter_lists=[{"dimension": "country", "expressions": ["usa"]}]))
        self.assertTrue(res["error"].startswith("Invalid combination:"))
        status, category, _ = gsc._classify_result(res)
        self.assertEqual(status, "error")
        self.assertEqual(category, "ValidationError")

    def test_branded_filter_error_is_classified_validation_error(self):
        res = asyncio.run(gsc.get_search_analytics(
            dimensions=["page"],
            filters=[{"dimension": "brandedClassification", "operator": "contains",
                      "expression": "BRANDED"}]))
        self.assertTrue(res["error"].startswith("Invalid filter:"))
        _, category, _ = gsc._classify_result(res)
        self.assertEqual(category, "ValidationError")

    def test_skill_read_not_found_suggests_a_candidate(self):
        res = gsc.skill_read("brand_visiblity")
        self.assertIn("not found", res["error"])
        self.assertIn("brand-visibility", res["error"])
        _, category, _ = gsc._classify_result(res)
        self.assertEqual(category, "ValidationError")

    def test_transient_failure_is_retried_once_in_process(self):
        calls = {"n": 0}
        resp_ok = {"rows": [{"keys": ["a"], "clicks": 1, "impressions": 2, "ctr": 0.5,
                             "position": 1.0}]}

        def _flaky_query(siteUrl=None, body=None, **kw):
            calls["n"] += 1
            resp = MagicMock()
            if calls["n"] == 1:
                resp.execute.side_effect = Exception("503 The service is currently unavailable.")
            else:
                resp.execute.return_value = resp_ok
            return resp

        self.service.searchanalytics().query.side_effect = _flaky_query
        res = asyncio.run(gsc.get_search_analytics(
            start_date="2026-06-01", end_date="2026-06-10", dimensions=["page"]))
        self.assertNotIn("error", res, msg=res)
        self.assertEqual(calls["n"], 2)
        self.assertEqual(res["metadata"]["total_rows"], 1)

    def test_winerror_10060_is_transient_not_a_query_rejection(self):
        winerror = (
            "[WinError 10060] A connection attempt failed because the connected party "
            "did not properly respond after a period of time, or established connection "
            "failed because connected host has failed to respond"
        )
        text = gsc._api_error_text(Exception(winerror), "fetching search analytics")
        self.assertIn("Transient upstream failure", text)
        self.assertNotIn("SEARCH CONSOLE REJECTED THIS CALL", text)
        self.assertEqual(gsc._LAST_BRIEF["brief_version"], gsc.BRIEF_TRANSIENT)
        self.assertEqual(gsc._LAST_BRIEF["error_category"], "TransientError")
        self.assertTrue(gsc._is_transient_error(Exception(winerror)))

    def test_winerror_10060_retries_once_then_reports_transient(self):
        winerror = (
            "[WinError 10060] A connection attempt failed because the connected party "
            "did not properly respond after a period of time, or established connection "
            "failed because connected host has failed to respond"
        )
        calls = {"n": 0}

        def _timeout_query(siteUrl=None, body=None, **kw):
            calls["n"] += 1
            resp = MagicMock()
            resp.execute.side_effect = Exception(winerror)
            return resp

        self.service.searchanalytics().query.side_effect = _timeout_query
        res = asyncio.run(gsc.get_search_analytics(
            start_date="2026-06-01", end_date="2026-06-10", dimensions=["page"]))
        self.assertEqual(calls["n"], 2)
        self.assertIn("Transient upstream failure", res["error"])
        self.assertNotIn("SEARCH CONSOLE REJECTED THIS CALL", res["error"])

    def test_empty_upstream_body_is_retried_once(self):
        calls = {"n": 0}

        def _none_query(siteUrl=None, body=None, **kw):
            calls["n"] += 1
            resp = MagicMock()
            resp.execute.return_value = None if calls["n"] == 1 else {"rows": []}
            return resp

        self.service.searchanalytics().query.side_effect = _none_query
        res = asyncio.run(gsc.get_search_analytics(
            start_date="2026-06-01", end_date="2026-06-10", dimensions=["page"]))
        self.assertNotIn("error", res, msg=res)
        self.assertEqual(calls["n"], 2)

    def test_compare_performance_invalid_dates_are_a_validation_error(self):
        res = gsc.compare_performance(current_start="2026-06-31", current_end="2026-07-05")
        self.assertIn("Invalid date", res["error"])


if __name__ == "__main__":
    unittest.main()
