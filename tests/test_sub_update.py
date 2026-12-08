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

    def test_safe_get_bytes_fallback_enforces_size_limit(self):
        response = Mock()
        response.status_code = 200
        response.headers = {}
        response.raise_for_status = Mock()
        response.iter_content.side_effect = TypeError("stream adapter unsupported")
        response.content = b"x" * 11
        response.close = Mock()
        session = Mock()
        session.get.return_value = response
        self.updater._session = session

        with self.assertRaisesRegex(ValueError, "exceeds 10 bytes"):
            self.updater._safe_get_bytes(
                "https://example.com/sub.txt", max_bytes=10
            )
        response.close.assert_called_once()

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

    def test_url_updated_rejects_empty_response(self):
        self.updater._safe_get_bytes = Mock(return_value=(200, 'https://example.com/a', b''))
        self.assertFalse(self.updater.url_updated('https://example.com/a'))

    def test_url_updated_rejects_html_page(self):
        self.updater._safe_get_bytes = Mock(return_value=(200, 'https://example.com/a', b'<!doctype html><html></html>'))
        self.assertFalse(self.updater.url_updated('https://example.com/a'))

    def test_url_updated_accepts_subscription_text(self):
        self.updater._safe_get_bytes = Mock(return_value=(200, 'https://example.com/a', b'vless://uuid@example.com:443'))
        self.assertTrue(self.updater.url_updated('https://example.com/a'))

    def test_url_updated_catches_safe_fetch_failure(self):
        self.updater._safe_get_bytes = Mock(side_effect=ValueError('unsafe URL'))
        self.assertFalse(self.updater.url_updated('https://example.com/a'))


class CfmemSubscriptionUpdateTests(unittest.TestCase):
    def setUp(self):
        self.updater = update.__new__(update)
        self.updater.url_updated = Mock(return_value=True)

    @staticmethod
    def response(text):
        result = Mock()
        result.text = text
        result.raise_for_status = Mock()
        return result

    def test_change_date_selects_latest_cfmem_node_page_and_v2ray_link(self):
        homepage = """
        <a href="/nodes/2026-12-07-2000/">旧节点</a>
        <a href="/nodes/2026-12-08-0800/">早间节点</a>
        <a href="/nodes/2026-12-08-2000/">晚间节点</a>
        """
        subscription_url = (
            "https://nodebuf.com/node-sub/"
            "bb28a19f1aeef219e87ef3ffc69e91ad46f356ca9ba93d567e4a84f0fbffdaa6/v2ray"
        )
        latest_page = f'<a href="{subscription_url}">V2Ray 订阅链接</a>'
        session = Mock()
        session.get.side_effect = [
            self.response(homepage),
            self.response(latest_page),
        ]
        self.updater._get_session = Mock(return_value=session)

        result = self.updater.change_date(
            28, "https://nodebuf.com/node-sub/old-code/v2ray"
        )

        self.assertEqual(result, subscription_url)
        self.assertEqual(session.get.call_count, 2)
        self.updater.url_updated.assert_called_once_with(subscription_url)
        self.assertIn("/nodes/2026-12-08-2000/", session.get.call_args_list[1].args[0])

    def test_change_date_keeps_current_url_when_v2ray_link_is_missing(self):
        homepage = '<a href="/nodes/2026-12-08-2000/">最新节点</a>'
        latest_page = '<a href="https://nodebuf.com/node-sub/abcdef1234567890/mihomo">Clash 订阅链接</a>'
        session = Mock()
        session.get.side_effect = [
            self.response(homepage),
            self.response(latest_page),
        ]
        self.updater._get_session = Mock(return_value=session)
        current_url = "https://nodebuf.com/node-sub/old-code/v2ray"

        result = self.updater.change_date(28, current_url)

        self.assertEqual(result, current_url)
        self.updater.url_updated.assert_not_called()

    def test_change_date_rejects_untrusted_subscription_host(self):
        homepage = '<a href="https://evil.example/node-sub/abcdef1234567890/v2ray">V2Ray 订阅链接</a>'
        session = Mock()
        session.get.return_value = self.response(homepage)
        self.updater._get_session = Mock(return_value=session)
        current_url = "https://nodebuf.com/node-sub/old-code/v2ray"

        result = self.updater.change_date(28, current_url)

        self.assertEqual(result, current_url)
        self.updater.url_updated.assert_not_called()

    def test_change_date_uses_v2ray_link_embedded_on_homepage(self):
        subscription_url = (
            "https://nodebuf.com/node-sub/"
            "bb28a19f1aeef219e87ef3ffc69e91ad46f356ca9ba93d567e4a84f0fbffdaa6/v2ray"
        )
        homepage = f'<a href="{subscription_url}">V2Ray 订阅链接</a>'
        session = Mock()
        session.get.return_value = self.response(homepage)
        self.updater._get_session = Mock(return_value=session)

        result = self.updater.change_date(28, "https://nodebuf.com/node-sub/old/v2ray")

        self.assertEqual(result, subscription_url)
        self.assertEqual(session.get.call_count, 1)


if __name__ == "__main__":
    unittest.main()
