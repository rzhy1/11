import json
import os
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "utils"))
from sub_merge import merge


class SingboxJsonAdapterTests(unittest.TestCase):
    def setUp(self):
        self.merger = merge.__new__(merge)

    def sample_payload(self):
        return {
            "outbounds": [
                {"type": "shadowsocks", "tag": "ss-1", "server": "ss.example.com",
                 "server_port": 8388, "method": "aes-128-gcm", "password": "secret"},
                {"type": "vless", "tag": "vless-reality", "server": "vless.example.com",
                 "server_port": 443, "uuid": "11111111-1111-1111-1111-111111111111",
                 "flow": "xtls-rprx-vision",
                 "tls": {"enabled": True, "server_name": "sni.example.com",
                         "utls": {"enabled": True, "fingerprint": "chrome"},
                         "reality": {"enabled": True, "public_key": "public-key", "short_id": "abcd"}},
                 "transport": {"type": "ws", "path": "/ws", "headers": {"Host": "host.example.com"}}},
                {"type": "vmess", "tag": "vmess-1", "server": "vmess.example.com",
                 "server_port": 80, "uuid": "22222222-2222-2222-2222-222222222222",
                 "alter_id": 0, "security": "auto",
                 "tls": {"enabled": True, "server_name": "vmess.example.com"},
                 "transport": {"type": "ws", "path": "/vm", "headers": {"Host": "vm.example.com"}}},
                {"type": "trojan", "tag": "trojan-1", "server": "trojan.example.com",
                 "server_port": 443, "password": "secret",
                 "tls": {"enabled": True, "insecure": True, "server_name": "trojan.example.com"},
                 "transport": {"type": "ws", "path": "/tr", "headers": {"Host": "trojan.example.com"}}},
                {"type": "hysteria2", "tag": "hy2-1", "server": "hy2.example.com",
                 "server_port": 443, "password": "secret",
                 "tls": {"enabled": True, "server_name": "hy2.example.com", "alpn": ["h3"]}},
                {"type": "urltest", "tag": "auto", "outbounds": ["ss-1"]},
                {"type": "selector", "tag": "select", "outbounds": ["ss-1"]},
                {"type": "direct", "tag": "direct"},
            ],
            "endpoints": [
                {"type": "wireguard", "tag": "wg-1", "private_key": "private",
                 "address": ["10.0.0.2/32"],
                 "peers": [{"address": "wg.example.com", "port": 51820,
                            "public_key": "wg-public", "allowed_ips": ["0.0.0.0/0", "::/0"]}]}
            ],
            "route": {}
        }

    def test_maps_all_six_supported_protocols_and_ignores_outbound_groups(self):
        proxies, ignored, supported_count, discovered_count = self.merger._singbox_json_to_clash_proxies(self.sample_payload())
        self.assertEqual(supported_count, 6)
        self.assertEqual(discovered_count, 6)
        self.assertEqual([proxy["type"] for proxy in proxies],
                         ["ss", "vless", "vmess", "trojan", "hysteria2", "wireguard"])
        self.assertEqual(ignored, {})
        links = [self.merger.clash_to_share_link(proxy) for proxy in proxies]
        self.assertTrue(all(links))
        self.assertEqual([link.split("://", 1)[0] for link in links],
                         ["ss", "vless", "vmess", "trojan", "hysteria2", "wireguard"])

    def test_preserves_reality_ws_tls_and_wireguard_fields(self):
        proxies, _, _, _ = self.merger._singbox_json_to_clash_proxies(self.sample_payload())
        vless = proxies[1]
        self.assertEqual(vless["flow"], "xtls-rprx-vision")
        self.assertEqual(vless["reality-opts"]["public-key"], "public-key")
        self.assertEqual(vless["reality-opts"]["short-id"], "abcd")
        self.assertEqual(vless["client-fingerprint"], "chrome")
        self.assertEqual(vless["ws-opts"]["path"], "/ws")
        wg = proxies[-1]
        self.assertEqual(wg["ip"], ["10.0.0.2/32"])
        self.assertEqual(wg["peers"][0]["server"], "wg.example.com")
        self.assertEqual(wg["peers"][0]["allowed-ips"], ["0.0.0.0/0", "::/0"])
        wg_link = self.merger.clash_to_share_link(wg)
        self.assertIn("allowed-ips=0.0.0.0%2F0%2C%3A%3A%2F0", wg_link)

    def test_rejects_invalid_root_and_empty_supported_nodes(self):
        with self.assertRaisesRegex(ValueError, "root must be an object"):
            self.merger._singbox_json_to_clash_proxies([])
        with self.assertRaisesRegex(ValueError, "no proxy outbounds or endpoints"):
            self.merger._singbox_json_to_clash_proxies(
                {"outbounds": [{"type": "direct"}], "endpoints": []}
            )


    def test_counts_unsupported_protocols_as_discovered_nodes(self):
        payload = {
            "outbounds": [
                {"type": "tuic", "tag": "tuic-1", "server": "tuic.example.com", "server_port": 443},
                {"type": "direct", "tag": "direct"},
                {"type": "urltest", "tag": "auto"},
                {"type": "selector", "tag": "select"},
            ],
            "endpoints": [
                {"type": "future-endpoint", "tag": "future-1"},
            ],
        }
        proxies, ignored, supported_count, discovered_count = (
            self.merger._singbox_json_to_clash_proxies(payload)
        )
        self.assertEqual(proxies, [])
        self.assertEqual(supported_count, 0)
        self.assertEqual(discovered_count, 2)
        self.assertEqual(ignored["tuic"], 1)
        self.assertEqual(ignored["future-endpoint"], 1)

    def test_rejects_payload_with_only_non_proxy_outbound_groups(self):
        with self.assertRaisesRegex(ValueError, "no proxy outbounds or endpoints"):
            self.merger._singbox_json_to_clash_proxies({
                "outbounds": [
                    {"type": "direct"},
                    {"type": "block"},
                    {"type": "selector"},
                    {"type": "urltest"},
                ],
                "endpoints": [],
            })

    def test_reports_unknown_protocols_instead_of_silently_dropping_them(self):
        payload = self.sample_payload()
        payload["outbounds"].append({"type": "new-protocol", "tag": "new"})
        proxies, ignored, supported_count, discovered_count = self.merger._singbox_json_to_clash_proxies(payload)
        self.assertEqual(supported_count, 6)
        self.assertEqual(discovered_count, 7)
        self.assertEqual(ignored["new-protocol"], 1)


class SingboxManifestDiscoveryTests(unittest.TestCase):
    class Response:
        def __init__(self, payload):
            self.content = json.dumps(payload).encode("utf-8")
        def raise_for_status(self):
            return None
        def close(self):
            return None

    def test_reads_manifest_and_discovers_every_singbox_shard(self):
        manifest = {"generated_at": "2026-12-11T00:00:00Z",
                    "collections": {"all-verified": 448}, "file_count": 3}
        listing = [
            {"name": "clash-0001.yaml", "download_url": "https://raw.githubusercontent.com/Au1rxx/free-vpn-subscriptions/main/output/all-verified/clash-0001.yaml"},
            {"name": "singbox-0002.json", "download_url": "https://raw.githubusercontent.com/Au1rxx/free-vpn-subscriptions/main/output/all-verified/singbox-0002.json"},
            {"name": "singbox-0001.json", "download_url": "https://raw.githubusercontent.com/Au1rxx/free-vpn-subscriptions/main/output/all-verified/singbox-0001.json"},
            {"name": "v2ray-base64-0001.txt", "download_url": "https://raw.githubusercontent.com/Au1rxx/free-vpn-subscriptions/main/output/all-verified/v2ray-base64-0001.txt"},
        ]
        with patch("sub_merge.requests.get", side_effect=[
            self.Response(manifest), self.Response(listing)
        ]) as get:
            shards = merge._expand_singbox_json_source({
                "id": 49, "remarks": "Au1rxx", "url":
                "https://raw.githubusercontent.com/Au1rxx/free-vpn-subscriptions/main/output/manifest.json"
            })
        self.assertEqual(len(shards), 2)
        self.assertTrue(shards[0]["url"].endswith("singbox-0001.json"))
        self.assertTrue(shards[1]["url"].endswith("singbox-0002.json"))
        self.assertTrue(all(item["_singbox_expected_count"] == 448 for item in shards))
        self.assertEqual(get.call_count, 2)

    def test_rejects_manifest_without_all_verified_count(self):
        with patch("sub_merge.requests.get", return_value=self.Response({"collections": {}})):
            with self.assertRaisesRegex(ValueError, "all-verified count"):
                merge._expand_singbox_json_source({
                    "id": 49, "url":
                    "https://raw.githubusercontent.com/Au1rxx/free-vpn-subscriptions/main/output/manifest.json"
                })


if __name__ == "__main__":
    unittest.main()
