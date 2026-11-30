import os
import sys
import unittest
from unittest.mock import Mock, patch

import yaml

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "utils"))
from sub_update import update


class ClashProviderDiscoveryTests(unittest.TestCase):
    def setUp(self):
        self.updater = update.__new__(update)

    def response(self, url, content):
        result = Mock()
        result.url = url
        result.content = content.encode("utf-8")
        result.raise_for_status = Mock()
        return result

    def test_nested_provider_urls_and_override_metadata_are_collected(self):
        profile_url = "https://example.com/profile.yaml"
        root_provider_url = "https://example.com/providers/root.yaml"
        nested_provider_url = "https://example.com/nested.txt"

        profile = {
            "proxy-providers": {
                "root": {
                    "type": "http",
                    "url": "./providers/root.yaml",
                    "path": "./root.yaml",
                    "interval": 3600,
                    "exclude-filter": "(?i)expired",
                    "filter": "HK",
                    "exclude-type": ["ss"],
                    "header": {"Authorization": "Bearer test"},
                    "override": {
                        "additional-prefix": "A-",
                        "additional-suffix": "-Z",
                        "proxy-name": [
                            {"pattern": "^HK-(.*)$", "target": "$1"}
                        ]
                    }
                }
            }
        }
        child = {
            "proxy-providers": {
                "nested": {
                    "type": "http",
                    "url": "../nested.txt",
                    "override": {"additional-prefix": "N-"}
                }
            }
        }
        responses = {
            profile_url: self.response(profile_url, yaml.safe_dump(profile)),
            root_provider_url: self.response(root_provider_url, yaml.safe_dump(child)),
            nested_provider_url: self.response(nested_provider_url, "vless://example.com:443")
        }

        with patch("sub_update.requests.get", side_effect=lambda url, **kwargs: responses[url]) as get:
            providers = self.updater._collect_clash_providers(profile_url)

        self.assertEqual(len(providers), 2)
        self.assertEqual([item["name"] for item in providers], ["root", "nested"])
        self.assertEqual([item["depth"] for item in providers], [0, 1])
        self.assertEqual(providers[0]["exclude_filter"], "(?i)expired")
        self.assertEqual(providers[0]["filter"], "HK")
        self.assertEqual(providers[0]["exclude_type"], ["ss"])
        self.assertEqual(providers[0]["header"], {"Authorization": "Bearer test"})
        self.assertEqual(providers[0]["additional_prefix"], "A-")
        self.assertEqual(providers[0]["additional_suffix"], "-Z")
        self.assertEqual(providers[0]["proxy_name"][0]["target"], "$1")
        self.assertEqual(providers[1]["additional_prefix"], "N-")
        self.assertEqual(get.call_count, 3)

    def test_max_depth_stops_nested_provider_discovery(self):
        profile_url = "https://example.com/profile.yaml"
        root_provider_url = "https://example.com/providers/root.yaml"
        profile = {"proxy-providers": {
            "root": {"type": "http", "url": "./providers/root.yaml"}
        }}
        child = {"proxy-providers": {
            "nested": {"type": "http", "url": "../nested.txt"}
        }}
        responses = {
            profile_url: self.response(profile_url, yaml.safe_dump(profile)),
            root_provider_url: self.response(root_provider_url, yaml.safe_dump(child))
        }
        with patch("sub_update.requests.get", side_effect=lambda url, **kwargs: responses[url]) as get:
            providers = self.updater._collect_clash_providers(profile_url, max_depth=0)

        self.assertEqual(len(providers), 1)
        self.assertEqual(providers[0]["depth"], 0)
        self.assertEqual(get.call_count, 1)


if __name__ == "__main__":
    unittest.main()


class UrlAvailabilitySafetyTests(unittest.TestCase):
    def setUp(self):
        self.updater = update.__new__(update)
        self.updater.allow_private_provider_urls = False

    def mock_response(self, status=200, headers=None):
        response = Mock()
        response.status_code = status
        response.headers = headers or {}
        response.close = Mock()
        return response

    def test_url_updated_rejects_empty_and_non_http_urls(self):
        with patch.object(self.updater, "_is_safe_http_url", return_value=(False, "invalid")):
            self.assertFalse(self.updater.url_updated(""))
            self.assertFalse(self.updater.url_updated("file:///etc/passwd"))

    def test_url_updated_closes_stream_and_accepts_200_non_html(self):
        response = self.mock_response(headers={"Content-Length":"12", "Content-Type":"text/plain"})
        with patch.object(self.updater, "_is_safe_http_url", return_value=(True,None)), \
             patch("sub_update.requests.get", return_value=response) as request:
            self.assertTrue(self.updater.url_updated("https://example.test/sub.txt"))
            request.assert_called_once()
            self.assertFalse(request.call_args.kwargs["allow_redirects"])
            response.close.assert_called_once()

    def test_url_updated_rejects_html_and_empty_response(self):
        for headers in ({"Content-Type":"text/html"}, {"Content-Length":"0"}):
            response = self.mock_response(headers=headers)
            with patch.object(self.updater, "_is_safe_http_url", return_value=(True,None)), \
                 patch("sub_update.requests.get", return_value=response):
                self.assertFalse(self.updater.url_updated("https://example.test/"))
                response.close.assert_called_once()

    def test_url_updated_checks_redirect_destination(self):
        redirect = self.mock_response(302, {"Location":"http://127.0.0.1/"})
        with patch.object(self.updater, "_is_safe_http_url", side_effect=[(True,None),(False,"private")]) as safety, \
             patch("sub_update.requests.get", return_value=redirect):
            self.assertFalse(self.updater.url_updated("https://example.test/"))
            self.assertEqual(safety.call_count, 2)
            redirect.close.assert_called_once()


class ProviderCacheRefreshTests(unittest.TestCase):
    def setUp(self):
        self.updater = update.__new__(update)
        self.updater.raw_list = [{
            "id": "profile-1", "enabled": True, "type": "clash_profile",
            "url": "https://example.test/profile.yaml",
            "providers": [{"name": "old", "url": "https://old.test/list"}],
        }]
        self.saved = Mock()
        self.updater._save_list = self.saved

    def test_successful_refresh_replaces_cache_and_records_diagnostics(self):
        fresh = [{"name": "new", "url": "https://new.test/list"}]
        with patch.object(self.updater, "_collect_clash_providers", return_value=fresh):
            self.updater.update_clash_profiles()
        profile = self.updater.raw_list[0]
        self.assertEqual(profile["providers"], fresh)
        self.assertEqual(profile["_provider_refresh"]["status"], "success")
        self.assertEqual(profile["_provider_refresh"]["provider_count"], 1)
        self.assertIsNone(profile["_provider_refresh"]["last_error"])
        self.assertTrue(profile["_provider_refresh"]["last_success_utc"].endswith("Z"))
        self.saved.assert_called_once()

    def test_successful_empty_refresh_clears_stale_cache(self):
        with patch.object(self.updater, "_collect_clash_providers", return_value=[]):
            self.updater.update_clash_profiles()
        profile = self.updater.raw_list[0]
        self.assertEqual(profile["providers"], [])
        self.assertEqual(profile["_provider_refresh"]["status"], "success")
        self.assertEqual(profile["_provider_refresh"]["provider_count"], 0)
        self.saved.assert_called_once()

    def test_failed_refresh_preserves_cache_and_records_error(self):
        cached = self.updater.raw_list[0]["providers"].copy()
        with patch.object(self.updater, "_collect_clash_providers", side_effect=RuntimeError("fetch failed")):
            self.updater.update_clash_profiles()
        profile = self.updater.raw_list[0]
        self.assertEqual(profile["providers"], cached)
        self.assertEqual(profile["_provider_refresh"]["status"], "error")
        self.assertEqual(profile["_provider_refresh"]["last_error"], "fetch failed")
        self.assertTrue(profile["_provider_refresh"]["last_attempt_utc"].endswith("Z"))
        self.saved.assert_called_once()

    def test_unchanged_successful_refresh_does_not_rewrite_file(self):
        cached = self.updater.raw_list[0]["providers"]
        self.updater.raw_list[0]["_provider_refresh"] = {
            "status": "success", "provider_count": 1, "last_error": None,
            "last_success_utc": "2026-01-01T00:00:00Z"
        }
        with patch.object(self.updater, "_collect_clash_providers", return_value=cached):
            self.updater.update_clash_profiles()
        self.saved.assert_not_called()
