# SPDX-License-Identifier: MIT

"""0.15.0: admin write tools (sites.add + sitemap writes) behind GSC_ENABLE_ADMIN_WRITES."""

import asyncio
import os
import sys
import types
import unittest
from unittest.mock import MagicMock, patch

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


class TestAdminWriteGate(unittest.TestCase):
    def setUp(self):
        self.mock_service = MagicMock()
        self._orig_get_service = gsc.get_gsc_service
        gsc.get_gsc_service = lambda: self.mock_service
        self._env = os.environ.pop(gsc.ADMIN_WRITES_ENV, None)

    def tearDown(self):
        gsc.get_gsc_service = self._orig_get_service
        os.environ.pop(gsc.ADMIN_WRITES_ENV, None)
        if self._env is not None:
            os.environ[gsc.ADMIN_WRITES_ENV] = self._env

    def _enable(self, value="1"):
        os.environ[gsc.ADMIN_WRITES_ENV] = value

    def test_gate_defaults_off_for_every_write(self):
        for call in (
            lambda: gsc.add_site("https://example.com/"),
            lambda: gsc.submit_sitemap("https://example.com/sitemap.xml"),
            lambda: gsc.delete_sitemap("https://example.com/sitemap.xml"),
        ):
            out = call()
            self.assertIn("ADMIN WRITES DISABLED", out["error"])
            self.assertIn(gsc.ADMIN_WRITES_ENV, out["error"])
        self.mock_service.sites().add.assert_not_called()
        self.mock_service.sitemaps().submit.assert_not_called()
        self.mock_service.sitemaps().delete.assert_not_called()

    def test_gate_treats_falsy_values_as_off(self):
        for value in ("", "0", "false", "no", "off"):
            self.assertTrue(not gsc._admin_writes_enabled(), value)
            if value:
                self._enable(value)
                self.assertNotIn("success", gsc.add_site("https://example.com/"))
        for value in ("1", "true", "TRUE", "yes", "on"):
            self._enable(value)
            self.assertTrue(gsc._admin_writes_enabled(), value)

    def test_add_site_calls_sites_add(self):
        self._enable()
        out = gsc.add_site("https://new.example.com/")
        self.mock_service.sites().add.assert_called_once_with(siteUrl="https://new.example.com/")
        self.mock_service.sites().add().execute.assert_called_once()
        self.assertIn("https://new.example.com/", out["success"])
        self.assertEqual(out["site_url"], "https://new.example.com/")

    def test_add_site_normalizes_naked_domain_to_sc_domain(self):
        self._enable()
        self.mock_service.sites().list().execute.return_value = {"siteEntry": []}
        out = gsc.add_site("naked.example.com")
        self.mock_service.sites().add.assert_called_once_with(siteUrl="sc-domain:naked.example.com")
        self.assertEqual(out["site_url"], "sc-domain:naked.example.com")

    def test_add_site_rejects_empty_site_url(self):
        self._enable()
        out = gsc.add_site("   ")
        self.assertIn("Invalid site_url", out["error"])
        self.mock_service.sites().add.assert_not_called()

    def test_add_site_maps_permission_error(self):
        self._enable()
        exc = Exception(
            "<HttpError 403: \"The caller does not have permission\"> "
            "reason: 'forbidden'"
        )
        self.mock_service.sites().add().execute.side_effect = exc
        out = gsc.add_site("https://new.example.com/")
        self.assertIn("error", out)
        self.assertIn("caller does not have permission", out["error"])

    def test_add_site_retries_transient_once(self):
        self._enable()
        calls = {"n": 0}

        def _execute():
            calls["n"] += 1
            if calls["n"] == 1:
                raise Exception("503 Service Unavailable")
            return {}

        self.mock_service.sites().add().execute.side_effect = _execute
        out = gsc.add_site("https://new.example.com/")
        self.assertIn("success", out)
        self.assertEqual(calls["n"], 2)

    def test_sitemap_writes_pass_when_enabled(self):
        self._enable("true")
        self.assertIn("success", gsc.submit_sitemap("https://example.com/sitemap.xml", site_url="https://example.com/"))
        self.mock_service.sitemaps().submit.assert_called_once_with(
            siteUrl="https://example.com/", feedpath="https://example.com/sitemap.xml")
        self.assertIn("success", gsc.delete_sitemap("https://example.com/sitemap.xml", site_url="https://example.com/"))
        self.mock_service.sitemaps().delete.assert_called_once_with(
            siteUrl="https://example.com/", feedpath="https://example.com/sitemap.xml")


class TestAdminWriteAnnotations(unittest.TestCase):
    def test_add_site_is_registered_as_a_write(self):
        tools = asyncio.run(gsc.mcp.list_tools())
        by_name = {t.name: t for t in tools}
        self.assertIn("add_site", by_name)
        add = by_name["add_site"]
        self.assertIs(add.annotations.read_only_hint, False)
        self.assertIs(add.annotations.destructive_hint, False)
        self.assertIs(add.annotations.idempotent_hint, True)
        self.assertIs(add.annotations.open_world_hint, True)
        for name in ("submit_sitemap", "delete_sitemap", "add_site"):
            self.assertIn("WRITE", by_name[name].description)
        self.assertIn("GSC_ENABLE_ADMIN_WRITES", add.description)
        self.assertIs(by_name["delete_sitemap"].annotations.destructive_hint, True)


if __name__ == "__main__":
    unittest.main()
