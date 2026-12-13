import os
import sys
import unittest
from unittest.mock import Mock, patch


sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "utils"))
from sub_update import update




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


    def test_id18_rejects_empty_subscription_content(self):
        url = "https://example.com/empty"
        self.updater._safe_get_bytes = Mock(return_value=(200, url, b""))
        self.assertFalse(self.updater._subscription_url_has_nodes(url))

    def test_id18_rejects_invalid_subscription_content(self):
        url = "https://example.com/invalid"
        self.updater._safe_get_bytes = Mock(
            return_value=(200, url, b"<html>not a subscription</html>")
        )
        self.assertFalse(self.updater._subscription_url_has_nodes(url))

    def test_id18_accepts_base64_subscription_with_share_links(self):
        import base64

        url = "https://example.com/sub"
        payload = base64.b64encode(
            b"vless://12345678-1234-1234-1234-123456789abc@example.com:443#node"
        )
        self.updater._safe_get_bytes = Mock(return_value=(200, url, payload))
        self.assertTrue(self.updater._subscription_url_has_nodes(url))

    @staticmethod
    def id18_api_session(latest_url):
        response = Mock()
        response.raise_for_status = Mock()
        response.json.return_value = [{
            "type": "file",
            "name": "v20261213",
            "download_url": latest_url,
        }]
        session = Mock()
        session.get.return_value = response
        return session

    def test_id18_uses_permanent_fallback_when_latest_daily_file_is_invalid(self):
        daily_url = "https://raw.githubusercontent.com/free-nodes/v2rayfree/main/v20261213"
        fallback_url = "https://raw.githubusercontent.com/free-nodes/v2rayfree/refs/heads/main/sub"
        self.updater._get_session = Mock(return_value=self.id18_api_session(daily_url))
        self.updater._subscription_url_has_nodes = Mock(side_effect=[False, True])

        result = self.updater.find_link(18, "https://old.example/daily", fallback_url)

        self.assertEqual(result, fallback_url)
        self.assertEqual(
            self.updater._subscription_url_has_nodes.call_args_list,
            [unittest.mock.call(daily_url), unittest.mock.call(fallback_url)],
        )

    def test_id18_recovers_to_daily_source_when_latest_file_becomes_valid(self):
        daily_url = "https://raw.githubusercontent.com/free-nodes/v2rayfree/main/v20261213"
        fallback_url = "https://raw.githubusercontent.com/free-nodes/v2rayfree/refs/heads/main/sub"
        self.updater._get_session = Mock(return_value=self.id18_api_session(daily_url))
        self.updater._subscription_url_has_nodes = Mock(side_effect=[False, True, True])

        first_result = self.updater.find_link(18, "https://old.example/daily", fallback_url)
        second_result = self.updater.find_link(18, first_result, fallback_url)

        self.assertEqual(first_result, fallback_url)
        self.assertEqual(second_result, daily_url)
        self.assertEqual(self.updater._subscription_url_has_nodes.call_count, 3)


if __name__ == "__main__":
    unittest.main()
