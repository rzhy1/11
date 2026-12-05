import json
import os
import tempfile
import unittest
from unittest.mock import Mock, patch

from utils.sub_merge import merge


class SubscriptionIndexExpansionTests(unittest.TestCase):
    def make_item(self, **overrides):
        item = {
            "id": 51,
            "remarks": "test index",
            "url": "https://raw.githubusercontent.com/Re0XIAOPA/AutoScrapeFreeNodes/main/data/clashnode.json",
            "allowed_domains": ["clashnode.github.io"],
        }
        item.update(overrides)
        return item

    def make_response(self, payload):
        response = Mock()
        response.content = json.dumps(payload).encode("utf-8")
        response.raise_for_status = Mock()
        response.close = Mock()
        return response

    def test_expands_only_online_supported_formats_and_deduplicates_urls(self):
        payload = {
            "articles": [
                {"title": "today", "subscriptions": [
                    {"url": "https://clashnode.github.io/a.yaml", "type": "Clash", "online": True},
                    {"url": "https://clashnode.github.io/a.yaml", "type": "Clash", "online": True},
                    {"url": "https://clashnode.github.io/b.txt", "type": "V2ray", "online": True},
                    {"url": "https://clashnode.github.io/offline.yaml", "type": "Clash", "online": False},
                    {"url": "https://clashnode.github.io/singbox.json", "type": "Sing-Box", "online": True},
                ]}
            ]
        }
        with patch("utils.sub_merge.requests.get", return_value=self.make_response(payload)):
            result = merge._expand_subscription_index_json(self.make_item())
        self.assertEqual([x["url"] for x in result], [
            "https://clashnode.github.io/a.yaml",
            "https://clashnode.github.io/b.txt",
        ])
        self.assertTrue(all(x["type"] == "subscription" for x in result))

    def test_rejects_non_https_index(self):
        with self.assertRaises(ValueError):
            merge._expand_subscription_index_json(self.make_item(url="http://raw.githubusercontent.com/index.json"))

    def test_rejects_untrusted_index_host(self):
        with self.assertRaises(ValueError):
            merge._expand_subscription_index_json(self.make_item(
                url="https://evil.example/index.json"
            ))

    def test_rejects_untrusted_subscription_host(self):
        payload = {"articles": [{"subscriptions": [
            {"url": "https://evil.example/proxies.yaml", "type": "Clash", "online": True}
        ]}]}
        with patch("utils.sub_merge.requests.get", return_value=self.make_response(payload)):
            self.assertEqual(merge._expand_subscription_index_json(self.make_item()), [])

    def test_rejects_invalid_index_schema(self):
        with patch("utils.sub_merge.requests.get", return_value=self.make_response({"nodes": []})):
            with self.assertRaises(ValueError):
                merge._expand_subscription_index_json(self.make_item())

    def test_rejects_oversized_index(self):
        response = Mock()
        response.content = b"x" * (2 * 1024 * 1024 + 1)
        response.raise_for_status = Mock()
        response.close = Mock()
        with patch("utils.sub_merge.requests.get", return_value=response):
            with self.assertRaises(ValueError):
                merge._expand_subscription_index_json(self.make_item())

    def test_read_list_expands_dynamic_index_without_changing_other_sources(self):
        with tempfile.TemporaryDirectory() as directory:
            list_path = os.path.join(directory, "list.json")
            with open(list_path, "w", encoding="utf-8") as file:
                json.dump([
                    self.make_item(type="subscription_index_json", enabled=True),
                    {"id": 1, "url": "https://example.com/nodes.txt",
                     "type": "subscription", "enabled": True},
                ], file)
            merger = merge.__new__(merge)
            merger.list_file = list_path
            payload = {"articles": [{"subscriptions": [
                {"url": "https://clashnode.github.io/a.yaml", "type": "Clash", "online": True}
            ]}]}
            with patch("utils.sub_merge.requests.get", return_value=self.make_response(payload)):
                result = merger.read_list()
        self.assertEqual([x["url"] for x in result], [
            "https://raw.githubusercontent.com/Re0XIAOPA/AutoScrapeFreeNodes/main/data/clashnode.json",
            "https://example.com/nodes.txt",
            "https://clashnode.github.io/a.yaml",
        ])


if __name__ == "__main__":
    unittest.main()
