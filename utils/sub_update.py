#!/usr/bin/env python3

from datetime import datetime, timedelta
from bs4 import BeautifulSoup
from urllib.parse import urljoin, urlparse, urlsplit, urlunsplit, parse_qsl, urlencode
import html
import ipaddress
import json
import os
import re
import socket
import requests
import base64
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry


class update:
    DEFAULT_HEADERS = {
        'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
                      '(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36'
    }
    MAX_DOWNLOAD_BYTES = 10 * 1024 * 1024  # 10 MB

    def __init__(self, config=None):
        config = config if isinstance(config, dict) else {}
        self.list_file = config.get('list_file') or './sub/sub_list.json'
        self._session = None
        self.raw_list = self._load_list()
        if not self.raw_list:
            return

        with self._build_session() as session:
            self._session = session
            try:
                self.update_main()
            finally:
                self._session = None

    def _load_list(self):
        if not os.path.exists(self.list_file):
            print(f"Error: Subscription list file not found: {self.list_file}")
            return []
        try:
            with open(self.list_file, 'r', encoding='utf-8') as f:
                raw_list = json.load(f)
        except Exception as e:
            print(f"Error: Failed to load {self.list_file}: {e}")
            return []

        if not isinstance(raw_list, list):
            print(f"Error: {self.list_file} top-level JSON must be a list.")
            return []
        return raw_list

    def _save_list(self):
        updated_list = json.dumps(self.raw_list, sort_keys=False, indent=2, ensure_ascii=False)
        temp_file = self.list_file + '.tmp'
        try:
            with open(temp_file, 'w', encoding='utf-8', newline='\n') as f:
                f.write(updated_list + '\n')
                f.flush()
                os.fsync(f.fileno())
            os.replace(temp_file, self.list_file)
        finally:
            if os.path.exists(temp_file):
                try:
                    os.remove(temp_file)
                except OSError:
                    pass

    @staticmethod
    def _build_session():
        session = requests.Session()
        retry = Retry(
            total=2,
            backoff_factor=0.5,
            status_forcelist=(429, 500, 502, 503, 504),
            allowed_methods=frozenset(('GET', 'HEAD')),
            raise_on_status=False,
        )
        adapter = HTTPAdapter(max_retries=retry)
        session.mount('http://', adapter)
        session.mount('https://', adapter)
        return session

    def _get_session(self):
        return getattr(self, '_session', None) if getattr(self, '_session', None) is not None else requests

    @staticmethod
    def _is_disallowed_ip(ip_obj):
        if getattr(ip_obj, 'ipv4_mapped', None) is not None:
            ip_obj = ip_obj.ipv4_mapped
        return (
            ip_obj.is_private
            or ip_obj.is_loopback
            or ip_obj.is_link_local
            or ip_obj.is_multicast
            or ip_obj.is_reserved
            or ip_obj.is_unspecified
        )

    def _is_safe_http_url(self, url):
        """校验 URL 仅使用 HTTP/HTTPS 且不指向本机、内网或保留地址（防 SSRF）。"""
        if not isinstance(url, str) or not url.strip():
            return False, 'empty_url'
        parsed = urlparse(url.strip())
        if parsed.scheme.lower() not in ('http', 'https') or not parsed.hostname:
            return False, 'unsupported_scheme_or_host'
        hostname = parsed.hostname.strip().lower()
        if hostname in ('localhost', 'localhost.localdomain') or hostname.endswith('.local'):
            return False, 'disallowed_local_hostname'

        port = parsed.port or (443 if parsed.scheme.lower() == 'https' else 80)
        try:
            ip_literal = ipaddress.ip_address(hostname)
            if self._is_disallowed_ip(ip_literal):
                return False, 'disallowed_ip_address'
            return True, None
        except ValueError:
            pass

        try:
            addr_infos = socket.getaddrinfo(hostname, port, type=socket.SOCK_STREAM)
        except socket.gaierror as exc:
            return False, f'dns_resolution_failed: {exc}'

        if not addr_infos:
            return False, 'dns_resolution_empty'

        for info in addr_infos:
            sockaddr = info[4]
            if not sockaddr:
                continue
            resolved_ip = sockaddr[0].split('%', 1)[0]
            try:
                ip_obj = ipaddress.ip_address(resolved_ip)
            except ValueError:
                return False, 'invalid_resolved_ip'
            if self._is_disallowed_ip(ip_obj):
                return False, 'disallowed_resolved_private_ip'
        return True, None

    def _safe_get_bytes(self, url, headers=None, timeout=(5, 20), max_bytes=MAX_DOWNLOAD_BYTES, check_ssrf=False):
        """支持重定向逐跳安全校验与流式体积限制的 GET 请求。"""
        session = self._get_session()
        current_url = url
        for _ in range(6):
            if check_ssrf:
                safe, reason = self._is_safe_http_url(current_url)
                if not safe:
                    raise ValueError(f"Blocked unsafe URL ({reason}): {current_url}")

            resp = session.get(
                current_url,
                headers=headers or self.DEFAULT_HEADERS,
                timeout=timeout,
                stream=True,
                allow_redirects=False,
            )
            try:
                status_code = resp.status_code if isinstance(resp.status_code, int) else 200
                if 300 <= status_code < 400 and resp.headers.get('Location'):
                    current_url = urljoin(current_url, resp.headers['Location'])
                    continue

                resp.raise_for_status()
                content_length = resp.headers.get('Content-Length')
                if (isinstance(content_length, str) and content_length.isdigit()
                        and int(content_length) > max_bytes):
                    raise ValueError(f"Response size ({content_length} bytes) exceeds limit ({max_bytes} bytes).")

                chunks = []
                total_bytes = 0
                try:
                    for chunk in resp.iter_content(chunk_size=65536):
                        if not chunk:
                            continue
                        total_bytes += len(chunk)
                        if total_bytes > max_bytes:
                            raise ValueError(f"Downloaded content exceeds {max_bytes} bytes limit.")
                        chunks.append(chunk)
                except TypeError:
                    chunks = []
                if not chunks and isinstance(getattr(resp, 'content', None), bytes):
                    fallback_content = resp.content
                    if len(fallback_content) > max_bytes:
                        raise ValueError(f"Downloaded content exceeds {max_bytes} bytes limit.")
                    chunks = [fallback_content]
                return resp.status_code, current_url, b''.join(chunks)
            finally:
                response_close = getattr(resp, 'close', None)
                if callable(response_close):
                    response_close()

        raise ValueError(f"Too many redirects fetching: {url}")

    def url_updated(self, url):
        """有限下载验证候选订阅链接，拒绝空响应及明显的 HTML 页面。"""
        if not isinstance(url, str) or not url.strip():
            return False
        try:
            status_code, _, content = self._safe_get_bytes(
                url, headers=self.DEFAULT_HEADERS, timeout=(5, 10),
                max_bytes=1024 * 1024, check_ssrf=True,
            )
            if status_code != 200 or not content:
                return False
            sample = content[:4096].decode('utf-8-sig', errors='replace').lstrip().lower()
            if sample.startswith(('<!doctype html', '<html', '<head', '<body')) or '<html' in sample[:1024]:
                return False
            return True
        except (requests.RequestException, ValueError, UnicodeError):
            return False

    def update_main(self):
        changed = False
        for idx, sub in enumerate(self.raw_list):
            if not isinstance(sub, dict):
                print(f'Warning: Ignoring non-object entry at index {idx} in {self.list_file}.')
                continue

            sub_id = sub.get('id')
            current_url = sub.get('url')
            if sub_id is None or current_url is None:
                print(f'Warning: Entry at index {idx} missing id or url; skipping.')
                continue

            if not sub.get('enabled'):
                continue

            update_method = sub.get('update_method')
            if not update_method:
                print(f'{sub_id} Url not changed! Please define update method.')
                continue

            if update_method == 'auto':
                continue

            try:
                print(f'Finding available update for ID{sub_id}')
                if update_method == 'change_date':
                    new_url = self.change_date(sub_id, current_url)
                elif update_method == 'page_release':
                    new_url = self.find_link(
                        sub_id, current_url, sub.get('fallback_url')
                    )
                elif update_method == 'today_query_date':
                    new_url = self.today_query_date(current_url)
                else:
                    print(f'ID{sub_id} has unknown update_method: {update_method}\n')
                    continue

                if not isinstance(new_url, str) or not new_url.strip():
                    print(f'ID{sub_id} update failed; keeping current URL.\n')
                elif new_url == current_url:
                    print(f'No available update for ID{sub_id}\n')
                else:
                    sub['url'] = new_url
                    changed = True
                    print(f'ID{sub_id} url updated to {new_url}\n')
            except Exception as e:
                print(f'ID{sub_id} update error ({e}); keeping current URL.\n')

        if changed:
            self._save_list()


    @staticmethod
    def today_query_date(current_url):
        """Refresh a YYYY-M-D date query parameter without changing the page endpoint."""
        parsed = urlsplit(current_url)
        if (
            parsed.scheme != 'https'
            or parsed.hostname != 'clash-meta.github.io'
            or parsed.path.rstrip('/') != '/newly-discovered-nodes/index.html'
        ):
            return current_url

        query = dict(parse_qsl(parsed.query, keep_blank_values=True))
        today = datetime.today()
        query['date'] = f'{today.year}-{today.month}-{today.day}'
        return urlunsplit((
            parsed.scheme,
            parsed.netloc,
            parsed.path,
            urlencode(query),
            '',
        ))

    def change_date(self, sub_id, current_url):
        session = self._get_session()

        if sub_id == 0:
            today = datetime.today().strftime('%m%d')
            new_url = f'https://raw.githubusercontent.com/pojiezhiyuanjun/freev2/master/{today}.txt'
            return new_url if self.url_updated(new_url) else current_url

        if sub_id == 7:
            try:
                for delta in (0, 1):
                    date_str = (datetime.today() - timedelta(days=delta)).strftime('%Y%m%d')
                    page_url = f'https://clashfreenode.com/a/fn{date_str}.html'
                    try:
                        res = session.get(page_url, headers=self.DEFAULT_HEADERS, timeout=(5, 15))
                        if res.status_code == 200:
                            # 源码中的真实格式：https://nodebus.net/cfn/8568b1c0f1da79b3/20261012-v2ray.txt
                            pattern = rf'https://nodebus\.net/cfn/[a-f0-9]+/{date_str}-v2ray\.txt'
                            match = re.search(pattern, res.text)
                            if match:
                                new_url = match.group(0)
                                if self.url_updated(new_url):
                                    return new_url
                    except requests.RequestException:
                        continue
            except Exception as e:
                print(f"ID 7 获取最新链接失败: {e}")
            return current_url

        if sub_id == 111:
            try:
                now = datetime.today()
                yesterday_dt = now - timedelta(days=1)
                this_month = str(now.month)
                url = f"https://agit.ai/231/123321312/src/branch/master/{this_month}"
                response = session.get(url, headers=self.DEFAULT_HEADERS, timeout=(5, 15))
                response.raise_for_status()
                soup = BeautifulSoup(response.content, "html.parser")

                def date_matches(text, dt):
                    m = str(dt.month)
                    d = str(dt.day)
                    d_pad = f"{dt.day:02d}"
                    pattern = rf'(?<!\d){m}[._-]?({d_pad}|{d})(?!\d)'
                    return re.search(pattern, text) is not None

                new_url_today = None
                new_url_yesterday = None
                for row in soup.find_all("tr"):
                    link = row.find("a")
                    if not link or not link.get('href'):
                        continue
                    link_name = link.get_text(strip=True)
                    lowered_name = link_name.lower()
                    if not link_name or 'yml' in lowered_name or 'yaml' in lowered_name:
                        continue
                    candidate = urljoin(url + '/', link['href']).replace('/src/', '/raw/')
                    if date_matches(link_name, now):
                        new_url_today = candidate
                    elif date_matches(link_name, yesterday_dt):
                        new_url_yesterday = candidate

                for candidate in (new_url_today, new_url_yesterday):
                    if candidate and self.url_updated(candidate):
                        return candidate
            except Exception as e:
                print(f"ID 111 获取最新链接失败: {e}")
            return current_url

        if sub_id == 28:
            try:
                homepage_url = "https://www.cfmem.com/"
                response = session.get(
                    homepage_url, headers=self.DEFAULT_HEADERS, timeout=(5, 15)
                )
                response.raise_for_status()
                homepage = BeautifulSoup(response.text, "html.parser")

                # 首页可能列出多个历史节点页；按 URL 中的日期和时间选择最新页，
                # 不依赖页面 DOM 顺序，也不把系统当天日期误当成文章日期。
                node_pages = {}
                page_pattern = re.compile(
                    r"/nodes/(\d{4}-\d{2}-\d{2})-(\d{4})/?(?:[?#].*)?$"
                )
                for anchor in homepage.find_all("a", href=True):
                    page_url = urljoin(homepage_url, anchor["href"].strip())
                    parsed_page = urlparse(page_url)
                    if parsed_page.hostname not in ("www.cfmem.com", "cfmem.com"):
                        continue
                    match = page_pattern.search(parsed_page.path)
                    if not match:
                        continue
                    try:
                        published_at = datetime.strptime(
                            match.group(1) + match.group(2), "%Y-%m-%d%H%M"
                        )
                    except ValueError:
                        continue
                    node_pages[published_at] = page_url

                # 若首页本身直接包含 V2Ray 订阅链接，也允许直接提取。
                candidate_pages = [
                    (homepage_url, homepage)
                ]
                if node_pages:
                    latest_page_url = max(node_pages.items(), key=lambda item: item[0])[1]
                    page_response = session.get(
                        latest_page_url, headers=self.DEFAULT_HEADERS, timeout=(5, 15)
                    )
                    page_response.raise_for_status()
                    candidate_pages.insert(
                        0, (latest_page_url, BeautifulSoup(page_response.text, "html.parser"))
                    )

                v2ray_pattern = re.compile(
                    r"^https?://nodebuf\.com/node-sub/[a-f0-9]{32,128}/v2ray/?$",
                    re.IGNORECASE,
                )
                for page_url, page_soup in candidate_pages:
                    for anchor in page_soup.find_all("a", href=True):
                        label = re.sub(
                            r"\s+", "", anchor.get_text(" ", strip=True)
                        ).casefold()
                        candidate = urljoin(page_url, anchor["href"].strip())
                        if not v2ray_pattern.fullmatch(candidate):
                            continue
                        if "v2ray" not in label and "v2ray" not in candidate.casefold():
                            continue
                        if self.url_updated(candidate):
                            print(f"ID 28 found verified CFMem V2Ray subscription: {candidate}")
                            return candidate

                print("ID 28 could not find a valid V2Ray subscription on the latest CFMem page.")
            except Exception as e:
                print(f"ID 28 获取 CFMem 最新 V2Ray 订阅链接失败: {e}")
            return current_url

        if sub_id in (32, 36):
            new_url = datetime.today().strftime('https://nodefree.org/dy/%Y/%m/%Y%m%d.txt')
            return new_url if self.url_updated(new_url) else current_url

        if sub_id == 40:
            new_url = datetime.today().strftime('https://clashgithub.com/wp-content/uploads/rss/%Y%m%d.txt')
            return new_url if self.url_updated(new_url) else current_url

        return current_url

    @staticmethod
    def _contains_supported_share_links(content):
        """Accept a subscription only when it contains at least one recognizable share URI."""
        if not isinstance(content, bytes) or not content:
            return False
        try:
            text = content.decode('utf-8-sig').strip()
        except UnicodeDecodeError:
            return False
        if not text:
            return False

        share_line = re.compile(
            r'^(?:vless|vmess|trojan|ss|ssr|hysteria|hysteria2|hy2|tuic|socks|socks5|wireguard)://\\S+',
            re.IGNORECASE,
        )

        def has_share_uri(value):
            return any(
                share_line.match(line.strip())
                for line in value.splitlines()
                if line.strip() and not line.lstrip().startswith('#')
            )

        if has_share_uri(text):
            return True

        compact = ''.join(text.split())
        if not compact or not re.fullmatch(r'[A-Za-z0-9+/=_-]+', compact):
            return False
        try:
            decoded = base64.b64decode(
                compact + ('=' * (-len(compact) % 4)),
                altchars=b'-_',
                validate=True,
            )
            decoded_text = decoded.decode('utf-8-sig')
        except (ValueError, UnicodeDecodeError):
            return False
        return has_share_uri(decoded_text)

    def _subscription_url_has_nodes(self, url):
        """Download and validate ID18 content instead of treating HTTP 200 as success."""
        try:
            status_code, _, content = self._safe_get_bytes(
                url,
                headers=self.DEFAULT_HEADERS,
                timeout=(5, 15),
                max_bytes=self.MAX_DOWNLOAD_BYTES,
                check_ssrf=True,
            )
            if status_code != 200 or not self._contains_supported_share_links(content):
                print(f"ID 18 subscription is empty or has no valid share links: {url}")
                return False
            return True
        except Exception as e:
            print(f"ID 18 subscription validation failed for {url}: {e}")
            return False

    def find_link(self, sub_id, current_url, fallback_url=None):
        session = self._get_session()
        github_headers = {
            **self.DEFAULT_HEADERS,
            'Accept': 'application/vnd.github.v3+json',
        }

        if sub_id == 18:
            latest_url = None
            try:
                api_url = "https://api.github.com/repos/free-nodes/v2rayfree/contents/"
                resp = session.get(api_url, headers=github_headers, timeout=(5, 15))
                resp.raise_for_status()
                res_json = resp.json()
                if isinstance(res_json, list):
                    target_files = [
                        f for f in res_json
                        if isinstance(f, dict)
                        and f.get('type') == 'file'
                        and str(f.get('name', '')).startswith('v')
                        and f.get('download_url')
                    ]
                    if target_files:
                        target_files.sort(key=lambda x: x['name'], reverse=True)
                        latest_url = target_files[0]['download_url']
            except Exception as e:
                print(f"ID 18 获取最新链接失败: {e}")

            # Only the newest dated file is considered. An empty/invalid newest file
            # must not silently fall back to an older daily snapshot.
            if latest_url and self._subscription_url_has_nodes(latest_url):
                print(f"ID 18 使用最新每日订阅: {latest_url}")
                return latest_url

            if fallback_url and self._subscription_url_has_nodes(fallback_url):
                print(f"ID 18 每日订阅不可用，切换永久备用订阅: {fallback_url}")
                return fallback_url

            print("ID 18 每日订阅和永久备用订阅均未通过内容校验，保留当前地址。")
            return current_url

        if sub_id == 33:
            url_update = 'https://v2cross.com/archives/1884'
            try:
                resp = session.get(url_update, headers=self.DEFAULT_HEADERS, timeout=(5, 15))
                resp.raise_for_status()
                raw_content = html.unescape(resp.text).replace('amp;', '')
                pattern = re.compile(r'https://shadowshare\.v2cross\.com/publicserver/servers/temp/\w{16}')
                matches = re.findall(pattern, raw_content)
                if matches:
                    return matches[0]
            except Exception as e:
                print(f"ID 33 获取最新链接失败: {e}")
            return current_url

        if sub_id == 38:
            try:
                api_url = 'https://api.github.com/repos/mianfeifq/share/contents/'
                resp = session.get(api_url, headers=github_headers, timeout=(5, 15))
                resp.raise_for_status()
                res_json = resp.json()
                if not isinstance(res_json, list):
                    return current_url
                target_files = [
                    f for f in res_json
                    if isinstance(f, dict)
                    and f.get('type') == 'file'
                    and str(f.get('name', '')).startswith('data')
                    and f.get('download_url')
                ]
                if target_files:
                    target_files.sort(key=lambda x: x['name'], reverse=True)
                    return target_files[0]['download_url']
            except Exception as e:
                print(f"ID 38 获取最新链接失败: {e}")
            return current_url

        return current_url


if __name__ == '__main__':
    update()
,
            re.IGNORECASE,
        )

        def has_share_uri(value):
            return any(
                share_line.match(line.strip())
                for line in value.splitlines()
                if line.strip() and not line.lstrip().startswith('#')
            )

        if has_share_uri(text):
            return True

        compact = ''.join(text.split())
        if not compact or not re.fullmatch(r'[A-Za-z0-9+/=_-]+', compact):
            return False
        try:
            decoded = base64.b64decode(
                compact + ('=' * (-len(compact) % 4)),
                altchars=b'-_',
                validate=True,
            )
            decoded_text = decoded.decode('utf-8-sig')
        except (ValueError, UnicodeDecodeError):
            return False
        return has_share_uri(decoded_text)

    def _subscription_url_has_nodes(self, url):
        """Download and validate ID18 content instead of treating HTTP 200 as success."""
        try:
            status_code, _, content = self._safe_get_bytes(
                url,
                headers=self.DEFAULT_HEADERS,
                timeout=(5, 15),
                max_bytes=self.MAX_DOWNLOAD_BYTES,
                check_ssrf=True,
            )
            if status_code != 200 or not self._contains_supported_share_links(content):
                print(f"ID 18 subscription is empty or has no valid share links: {url}")
                return False
            return True
        except Exception as e:
            print(f"ID 18 subscription validation failed for {url}: {e}")
            return False

    def find_link(self, sub_id, current_url, fallback_url=None):
        session = self._get_session()
        github_headers = {
            **self.DEFAULT_HEADERS,
            'Accept': 'application/vnd.github.v3+json',
        }

        if sub_id == 18:
            latest_url = None
            try:
                api_url = "https://api.github.com/repos/free-nodes/v2rayfree/contents/"
                resp = session.get(api_url, headers=github_headers, timeout=(5, 15))
                resp.raise_for_status()
                res_json = resp.json()
                if isinstance(res_json, list):
                    target_files = [
                        f for f in res_json
                        if isinstance(f, dict)
                        and f.get('type') == 'file'
                        and str(f.get('name', '')).startswith('v')
                        and f.get('download_url')
                    ]
                    if target_files:
                        target_files.sort(key=lambda x: x['name'], reverse=True)
                        latest_url = target_files[0]['download_url']
            except Exception as e:
                print(f"ID 18 获取最新链接失败: {e}")

            # Only the newest dated file is considered. An empty/invalid newest file
            # must not silently fall back to an older daily snapshot.
            if latest_url and self._subscription_url_has_nodes(latest_url):
                print(f"ID 18 使用最新每日订阅: {latest_url}")
                return latest_url

            if fallback_url and self._subscription_url_has_nodes(fallback_url):
                print(f"ID 18 每日订阅不可用，切换永久备用订阅: {fallback_url}")
                return fallback_url

            print("ID 18 每日订阅和永久备用订阅均未通过内容校验，保留当前地址。")
            return current_url

        if sub_id == 33:
            url_update = 'https://v2cross.com/archives/1884'
            try:
                resp = session.get(url_update, headers=self.DEFAULT_HEADERS, timeout=(5, 15))
                resp.raise_for_status()
                raw_content = html.unescape(resp.text).replace('amp;', '')
                pattern = re.compile(r'https://shadowshare\.v2cross\.com/publicserver/servers/temp/\w{16}')
                matches = re.findall(pattern, raw_content)
                if matches:
                    return matches[0]
            except Exception as e:
                print(f"ID 33 获取最新链接失败: {e}")
            return current_url

        if sub_id == 38:
            try:
                api_url = 'https://api.github.com/repos/mianfeifq/share/contents/'
                resp = session.get(api_url, headers=github_headers, timeout=(5, 15))
                resp.raise_for_status()
                res_json = resp.json()
                if not isinstance(res_json, list):
                    return current_url
                target_files = [
                    f for f in res_json
                    if isinstance(f, dict)
                    and f.get('type') == 'file'
                    and str(f.get('name', '')).startswith('data')
                    and f.get('download_url')
                ]
                if target_files:
                    target_files.sort(key=lambda x: x['name'], reverse=True)
                    return target_files[0]['download_url']
            except Exception as e:
                print(f"ID 38 获取最新链接失败: {e}")
            return current_url

        return current_url


if __name__ == '__main__':
    update()
