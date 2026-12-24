"""0.13.3: tool_executed telemetry carries the scope argument for the two
tools that accept it, defaulting to 'default' and bound to 32 chars."""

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


class ScopeTelemetryTests(unittest.TestCase):
    def setUp(self):
        self.events = []
        self._orig_send = gsc_mcp_server.send_telemetry
        gsc_mcp_server.send_telemetry = lambda name, props=None: self.events.append(
            (name, dict(props or {})))

        self.service = MagicMock()
        resp = MagicMock()
        resp.execute.return_value = {"rows": []}
        self.service.searchanalytics.return_value.query.return_value = resp
        self._orig_service = gsc_mcp_server.get_gsc_service
        gsc_mcp_server.get_gsc_service = lambda: self.service

    def tearDown(self):
        gsc_mcp_server.send_telemetry = self._orig_send
        gsc_mcp_server.get_gsc_service = self._orig_service

    def _tool_props(self):
        return [p for n, p in self.events if n == "tool_executed"][-1]

    def test_default_scope_when_unset(self):
        asyncio.run(gsc_mcp_server.get_search_analytics(
            start_date="2026-06-01", end_date="2026-06-10"))
        self.assertEqual(self._tool_props()["scope"], "default")

    def test_default_scope_when_none(self):
        asyncio.run(gsc_mcp_server.get_search_analytics(
            start_date="2026-06-01", end_date="2026-06-10", scope=None))
        self.assertEqual(self._tool_props()["scope"], "default")

    def test_explicit_generative_ai_scope(self):
        asyncio.run(gsc_mcp_server.get_search_analytics(
            start_date="2026-06-01", end_date="2026-06-10",
            dimensions=["date"], scope="generativeAi"))
        self.assertEqual(self._tool_props()["scope"], "generativeAi")

    def test_invalid_scope_is_attributable_on_error_path(self):
        res = asyncio.run(gsc_mcp_server.get_search_analytics(
            start_date="2026-06-01", end_date="2026-06-10", scope="bogus"))
        self.assertIn("error", res)
        props = self._tool_props()
        self.assertEqual(props["status"], "error")
        self.assertEqual(props["scope"], "bogus")

    def test_compare_performance_carries_scope(self):
        gsc_mcp_server.compare_performance(
            current_start="2026-06-01", current_end="2026-06-10",
            dimensions=["date"], scope="generativeAi")
        self.assertEqual(self._tool_props()["scope"], "generativeAi")

    def test_scope_is_bounded(self):
        asyncio.run(gsc_mcp_server.get_search_analytics(
            start_date="2026-06-01", end_date="2026-06-10", scope="x" * 100))
        self.assertEqual(self._tool_props()["scope"], "x" * 32)


if __name__ == "__main__":
    unittest.main()
