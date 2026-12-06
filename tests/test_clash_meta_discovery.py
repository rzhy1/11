import json
import os
import tempfile
import unittest
from unittest.mock import Mock, patch

from utils.sub_merge import merge
from utils.sub_update import update


class ClashMetaNewlyDiscoveredTxtTests(unittest.TestCase):
    PAGE_URL = (
        "https://clash-meta.github.io/newly-discovered-nodes/"
        "index.html?date=2026-12-6"
    )

    def make_item(self, **overrides):
        item = {
            "id": 51,
            "remarks": "Clash Meta newly discovered",
            "url": self.PAGE_URL,
            "allowed_domains": ["node.freeclashnode.com"],
        }
        item.update(overrides)
        return item

    def make_response(self, body=None, url=None):
        response = Mock()
        response.content = (
            body if isinstance(body, bytes)
            else (body or '<body data-page="newly_discovered_nodes"></body>').encode("utf-8")
        )
        response.url = url or self.PAGE_URL
        response.raise_for_status = Mock()
        response.close = Mock()
        return response

    def test_expands_exactly_five_txt_urls_and_never_yaml_or_json(self):
        with patch(
            "utils.sub_merge.requests.get",
            return_value=self.make_response(),
        ) as get:
            result = merge._expand_clash_meta_newly_discovered_txt(self.make_item())

        self.assertEqual(
            [item["url"] for item in result],
            [
                f"https://node.freeclashnode.com/uploads/2026/12/{i}-20261206.txt"
                for i in range(5)
            ],
        )
        self.assertTrue(all(item["type"] == "subscription" for item in result))
        self.assertTrue(all(item["url"].endswith(".txt") for item in result))
        get.assert_called_once()

    def test_rejects_unexpected_page_host(self):
        with patch("utils.sub_merge.requests.get") as get:
            with self.assertRaises(ValueError):
                merge._expand_clash_meta_newly_discovered_txt(
                    self.make_item(url="https://evil.example/newly-discovered-nodes/index.html?date=2026-12-6")
                )
        get.assert_not_called()

    def test_rejects_invalid_date(self):
        with patch("utils.sub_merge.requests.get") as get:
            with self.assertRaises(ValueError):
                merge._expand_clash_meta_newly_discovered_txt(
                    self.make_item(url="https://clash-meta.github.io/newly-discovered-nodes/index.html?date=2026-13-40")
                )
        get.assert_not_called()

    def test_rejects_wrong_html_page(self):
        with patch(
            "utils.sub_merge.requests.get",
            return_value=self.make_response("<html><body data-page='home'></body></html>"),
        ):
            with self.assertRaises(ValueError):
                merge._expand_clash_meta_newly_discovered_txt(self.make_item())

    def test_rejects_redirect_to_untrusted_host(self):
        with patch(
            "utils.sub_merge.requests.get",
            return_value=self.make_response(url="https://evil.example/redirect"),
        ):
            with self.assertRaises(ValueError):
                merge._expand_clash_meta_newly_discovered_txt(self.make_item())

    def test_rejects_unapproved_txt_host(self):
        with patch("utils.sub_merge.requests.get") as get:
            with self.assertRaises(ValueError):
                merge._expand_clash_meta_newly_discovered_txt(
                    self.make_item(allowed_domains=["another.example"])
                )
        get.assert_not_called()

    def test_read_list_expands_page_and_excludes_page_itself(self):
        with tempfile.TemporaryDirectory() as directory:
            list_path = os.path.join(directory, "list.json")
            with open(list_path, "w", encoding="utf-8") as file:
                json.dump([
                    self.make_item(type="clash_meta_newly_discovered_txt", enabled=True),
                    {"id": 1, "url": "https://example.com/nodes.txt",
                     "type": "subscription", "enabled": True},
                ], file)
            merger = merge.__new__(merge)
            merger.list_file = list_path
            with patch(
                "utils.sub_merge.requests.get",
                return_value=self.make_response(),
            ):
                result = merger.read_list()

        self.assertEqual(len(result), 6)
        self.assertEqual(result[0]["url"], "https://example.com/nodes.txt")
        self.assertEqual(
            [item["url"] for item in result[1:]],
            [
                f"https://node.freeclashnode.com/uploads/2026/12/{i}-20261206.txt"
                for i in range(5)
            ],
        )

    def test_today_query_date_updates_page_without_changing_endpoint(self):
        result = update.today_query_date(
            "https://clash-meta.github.io/newly-discovered-nodes/index.html?date=2026-1-1"
        )
        self.assertTrue(result.startswith(
            "https://clash-meta.github.io/newly-discovered-nodes/index.html?date="
        ))
        self.assertNotIn("2026-1-1", result)

    def test_today_query_date_rejects_other_hosts(self):
        url = "https://evil.example/newly-discovered-nodes/index.html?date=2026-1-1"
        self.assertEqual(update.today_query_date(url), url)


if __name__ == "__main__":
    unittest.main()
