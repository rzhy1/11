import sys
import os
import re
import json
import math
import html
import yaml
import time
import queue
import shutil
import socket
import base64
import hashlib
import tempfile
import threading
import traceback
import subprocess
import signal
import select
import errno
import urllib.parse
import ipaddress
import datetime
from concurrent.futures import ThreadPoolExecutor, wait, FIRST_COMPLETED, as_completed

import requests
from requests.adapters import HTTPAdapter
from PySide6.QtCore import (
    Qt, QThread, Signal, QTimer, QAbstractTableModel, QModelIndex,
    QItemSelection, QItemSelectionModel, QEvent, QEventLoop,
)
from PySide6.QtGui import QShortcut, QKeySequence, QAction, QBrush
from PySide6.QtWidgets import (
    QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout,
    QPushButton, QTableView, QHeaderView,
    QLabel, QLineEdit, QSpinBox, QFileDialog, QMessageBox,
    QInputDialog, QProgressBar, QAbstractItemView, QComboBox, QMenu,
    QDialog, QPlainTextEdit, QCheckBox, QFormLayout, QSizePolicy
)

try:
    import orjson as _orjson
except ImportError:
    _orjson = None

_YAML_CLOADER = getattr(yaml, 'CSafeLoader', yaml.SafeLoader)
_YAML_CDUMPER = getattr(yaml, 'CSafeDumper', yaml.SafeDumper)


def _json_loads(s):
    """优先使用 orjson 解析；失败或未安装时回退标准库。"""
    if _orjson is not None:
        try:
            return _orjson.loads(s)
        except Exception:
            pass
    return json.loads(s)




def _json_default(obj):
    if isinstance(obj, (datetime.datetime, datetime.date, datetime.time)):
        return obj.isoformat()
    raise TypeError(f"Object of type {type(obj).__name__} is not JSON serializable")


def _json_dumps_str(obj, *, sort_keys: bool = False) -> str:
    """优先使用 orjson 序列化为紧凑字符串；失败或未安装时回退标准库。"""
    if _orjson is not None:
        try:
            opt = _orjson.OPT_SORT_KEYS if sort_keys else 0
            return _orjson.dumps(obj, option=opt).decode('utf-8')
        except Exception:
            pass
    try:
        return json.dumps(
            obj, ensure_ascii=False, sort_keys=sort_keys,
            separators=(',', ':'), allow_nan=False, default=_json_default,
        )
    except ValueError:
        return json.dumps(
            _to_json_compatible(obj), ensure_ascii=False, sort_keys=sort_keys,
            separators=(',', ':'), allow_nan=False, default=_json_default,
        )


def _json_dumps_bytes(obj) -> bytes:
    """优先使用 orjson 序列化为紧凑 bytes；失败或未安装时回退标准库。"""
    if _orjson is not None:
        try:
            return _orjson.dumps(obj)
        except Exception:
            pass
    try:
        return json.dumps(
            obj, ensure_ascii=False, separators=(',', ':'),
            allow_nan=False, default=_json_default,
        ).encode('utf-8')
    except ValueError:
        return json.dumps(
            _to_json_compatible(obj), ensure_ascii=False, separators=(',', ':'),
            allow_nan=False, default=_json_default,
        ).encode('utf-8')


# ==================== 常量定义 ====================

# 结果状态码
RESULT_OK = 0
RESULT_TIMEOUT = -1
RESULT_CONFIG_INVALID = -2
RESULT_ENV_FAILED = -3
RESULT_UNSUPPORTED = -4
RESULT_DEP_MISSING = -5

# AI 检测被拦截的地区代码（ISO 3166-1 alpha-3）
# Gemini 网页版不可用地区（网页版名单与 API/AI Studio 名单不同：
# 香港、澳门自 2026 年起已支持网页版，但 API 仍不支持；阿富汗已列入不可用）。
BLOCKED_REGION_CODES = frozenset({
    'CHN', 'RUS', 'BLR', 'CUB', 'IRN',
    'PRK', 'SYR', 'AFG',
})

# 会话版本
SESSION_VERSION = 4

# 订阅文件大小上限（字节）
MAX_SUB_BYTES = 20 * 1024 * 1024

# Xray xmux 与 Mihomo reuse-settings 字段映射
_XHTTP_XMUX_TO_MIHOMO = {
    'maxConcurrency': 'max-concurrency',
    'maxConnections': 'max-connections',
    'cMaxReuseTimes': 'c-max-reuse-times',
    'hMaxRequestTimes': 'h-max-request-times',
    'hMaxReusableSecs': 'h-max-reusable-secs',
    'hKeepAlivePeriod': 'h-keep-alive-period',
}
_XHTTP_MIHOMO_TO_XMUX = {v: k for k, v in _XHTTP_XMUX_TO_MIHOMO.items()}

# AI 检测固定请求头与地区匹配正则，避免每个节点重复构造。
_AI_HEADERS = {
    'User-Agent': (
        'Mozilla/5.0 (Windows NT 10.0; Win64; x64) '
        'AppleWebKit/537.36 (KHTML, like Gecko) '
        'Chrome/130.0.0.0 Safari/537.36'
    ),
    'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8',
    'Accept-Language': 'en-US,en;q=0.9,zh-CN;q=0.7',
    'Cache-Control': 'no-cache',
}
_AI_GOOGLE_COOKIES = {
    'CONSENT': 'YES+1',
    'SOCS': 'CAISHAgBEhJnd3NfMjAyMzA4MTAtMF9SQzIaAmVuIAEaBgiA_LyaBg',
}
_AI_REGION_RE = re.compile(re.escape(',2,1,200,"') + r'([A-Z]{3})')
_GPT_BLOCKED_GEO = frozenset({'CN', 'HK', 'MO', 'RU', 'BY', 'IR', 'KP', 'SY', 'CU'})

# 表格前景色画刷缓存，避免每次重绘都分配新 QBrush。
_BRUSH_CACHE = {}

# Qt 模型方法的默认父索引；使用模块级空索引避免每次调用都构造 QModelIndex。
_NULL_INDEX = QModelIndex()


def _brush_for(color):
    brush = _BRUSH_CACHE.get(color)
    if brush is None:
        brush = QBrush(color)
        _BRUSH_CACHE[color] = brush
    return brush


# ==================== 工具函数 ====================

class IndentDumper(yaml.SafeDumper):
    """YAML 输出时保持缩进风格一致。"""
    def increase_indent(self, flow=False, indentless=False):
        return super().increase_indent(flow, False)


# 线程本地存储，避免多线程解析时的全局变量竞态
_parse_stats_local = threading.local()


def get_parse_stats() -> dict:
    """获取当前线程的解析统计对象。"""
    if not hasattr(_parse_stats_local, 'stats'):
        _parse_stats_local.stats = {}
    return _parse_stats_local.stats


def set_parse_stats(stats: dict) -> None:
    """设置当前线程的解析统计对象。"""
    _parse_stats_local.stats = stats


def _format_worker_exception(error: BaseException, context: str = "") -> str:
    """统一格式化工作线程异常，同时保留订阅代理的常见依赖提示。"""
    message = str(error).strip() or type(error).__name__
    if 'socks' in message.lower() and 'missing dependencies' in message.lower():
        message += "\n提示：使用 socks 代理需要安装 pysocks，建议代理地址改填 http://127.0.0.1:端口"
    text = f"{context}{message}" if context else message
    return _redact_url_credentials(text)


_URL_CREDENTIAL_RE = re.compile(r'(?i)\b(https?|socks5h?|socks4a?)://[^/\s:@]+:[^/\s@]+@')


def _redact_url_credentials(text: str) -> str:
    """把 URL 中的 user:password@ 替换为 ***:***@，避免错误提示泄露凭据。"""
    return _URL_CREDENTIAL_RE.sub(lambda m: f"{m.group(1)}://***:***@", str(text))

def _format_provider_exception(provider_name: str, error: BaseException, stage: str = "拉取失败") -> str:
    """为订阅集异常补充来源和阶段，便于定位具体失败项。"""
    name = str(provider_name or "").strip() or "未知订阅集"
    return f"{name}（{stage}）：{_format_worker_exception(error)}"


_USER_REGEX_MAX_LEN = 512
_NESTED_QUANTIFIER_RE = re.compile(
    r'\([^)]*[+*][^)]*\)\s*(?:[+*]|\{\s*\d*\s*,?\s*\d*\s*\})'
)


def _compile_provider_exclude(pattern):
    """编译 provider 排除规则；拒绝过长和高风险嵌套量词，防止 ReDoS。"""
    raw = str(pattern or '').strip()
    if not raw:
        return None
    flags = re.IGNORECASE if raw.startswith('(?i)') else 0
    body = raw.removeprefix('(?i)')
    if len(body) > _USER_REGEX_MAX_LEN:
        raise ValueError("排除规则过长")
    if _NESTED_QUANTIFIER_RE.search(body):
        raise ValueError("排除规则包含高风险嵌套量词")
    return re.compile(body, flags)


def base64_decode(s: str) -> str:
    try:
        s = ''.join(s.split()).replace('-', '+').replace('_', '/')
        pad = len(s) % 4
        if pad:
            s += '=' * (4 - pad)
        return base64.b64decode(s).decode('utf-8', 'ignore')
    except Exception:
        return ""


def base64_encode(s: str) -> str:
    return base64.b64encode(s.encode('utf-8')).decode('ascii')


def base64_encode_urlsafe_nopad(s: str) -> str:
    return base64.urlsafe_b64encode(s.encode('utf-8')).decode('ascii').rstrip('=')


def create_local_session(pool_size: int = 32) -> requests.Session:
    sess = requests.Session()
    sess.trust_env = False
    adapter = HTTPAdapter(pool_connections=pool_size, pool_maxsize=pool_size)
    sess.mount('http://', adapter)
    sess.mount('https://', adapter)
    return sess
class _ScopedSessionPool:
    """按线程池生命周期隔离的 Session 集合，池销毁时同步释放所有 FD/连接池。"""
    def __init__(self, pool_size: int = 16):
        self.pool_size = pool_size
        self.tls = threading.local()
        self.lock = threading.Lock()
        self.sessions = []

    def get(self) -> requests.Session:
        sess = getattr(self.tls, 'session', None)
        if sess is None:
            sess = create_local_session(self.pool_size)
            self.tls.session = sess
            with self.lock:
                self.sessions.append(sess)
        return sess

    def close_all(self):
        with self.lock:
            items = list(self.sessions)
            self.sessions.clear()
        for sess in items:
            try:
                sess.close()
            except Exception:
                pass

def get_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(('127.0.0.1', 0))
        return s.getsockname()[1]


def get_free_ports(count: int) -> list:
    ports, sockets = [], []
    try:
        for _ in range(count):
            s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            s.bind(('127.0.0.1', 0))
            ports.append(s.getsockname()[1])
            sockets.append(s)
    finally:
        for s in sockets:
            s.close()
    return ports


def wait_all_ports_ready(ports, proc, stop_flag_fn, timeout_s: float = 6.0) -> bool:
    """并发探活本地环回端口。

    使用非阻塞 connect_ex + select 检查 SO_ERROR，避免 Windows 上每个未监听
    端口都要等满 connect 超时（旧实现 100 个端口单轮可能阻塞 5 秒）。
    """
    deadline = time.perf_counter() + timeout_s
    pending = list(dict.fromkeys(ports))
    # Windows 的 WSAEWOULDBLOCK 与 Unix 的 EINPROGRESS/EWOULDBLOCK 都表示连接进行中。
    in_progress = {
        errno.EINPROGRESS,
        errno.EWOULDBLOCK,
        getattr(errno, 'WSAEWOULDBLOCK', errno.EWOULDBLOCK),
    }
    while pending and time.perf_counter() < deadline:
        if stop_flag_fn() or proc.poll() is not None:
            return False
        still_waiting = []
        for start in range(0, len(pending), 64):
            chunk = pending[start:start + 64]
            socks = []
            try:
                for p in chunk:
                    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                    sock.setblocking(False)
                    rc = sock.connect_ex(('127.0.0.1', p))
                    socks.append((p, sock, rc))
                wait_socks = [sock for _p, sock, rc in socks if rc in in_progress]
                writable = set()
                if wait_socks:
                    remaining = deadline - time.perf_counter()
                    if remaining > 0:
                        try:
                            _r, writable_list, _e = select.select(
                                [], wait_socks, [], min(0.04, remaining)
                            )
                            writable = set(writable_list)
                        except OSError:
                            writable = set()
                for p, sock, rc in socks:
                    ready = rc == 0 or rc == errno.EISCONN
                    if not ready and sock in writable:
                        try:
                            ready = sock.getsockopt(socket.SOL_SOCKET, socket.SO_ERROR) == 0
                        except OSError:
                            ready = False
                    if not ready:
                        still_waiting.append(p)
            finally:
                for _p, sock, _rc in socks:
                    try:
                        sock.close()
                    except OSError:
                        pass
        pending = still_waiting
        if pending:
            time.sleep(0.005)
    return len(pending) == 0


def wait_http_api_ready(session: requests.Session, api_base: str, proc, stop_flag_fn, timeout_s: float = 8.0) -> bool:
    deadline = time.perf_counter() + timeout_s
    while time.perf_counter() < deadline:
        if stop_flag_fn() or proc.poll() is not None:
            return False
        try:
            if session.get(f"{api_base}/version", timeout=(0.1, 0.4)).status_code == 200:
                return True
        except Exception:
            pass
        time.sleep(0.05)
    return False

def format_host_port(host: str, port: int) -> str:
    host = str(host).strip()
    if ':' in host and not (host.startswith('[') and host.endswith(']')):
        host = f"[{host}]"
    return f"{host}:{port}"


def valid_port(port: int) -> bool:
    return 1 <= port <= 65535


def _parse_session_int(value) -> int:
    """严格恢复会话中的整数设置，兼容 JSON 字符串形式的整数。"""
    if isinstance(value, bool):
        raise ValueError("不能使用布尔值")
    if isinstance(value, int):
        return value
    if isinstance(value, str) and re.fullmatch(r'[+-]?\d+', value.strip()):
        return int(value.strip())
    raise ValueError("必须是整数")


def parse_port_value(value) -> int:
    """严格解析端口：整数/纯数字字符串走快路径，拒绝 bool 和小数截断。"""
    if isinstance(value, bool):
        raise ValueError('端口不能是布尔值')
    if type(value) is int:
        if 1 <= value <= 65535:
            return value
        raise ValueError('端口必须在 1 到 65535 之间')
    if isinstance(value, int):
        port = value
    elif isinstance(value, str):
        s = value.strip()
        if not s.isdigit():
            raise ValueError('端口必须是整数或纯数字字符串')
        port = int(s)
    else:
        raise ValueError('端口必须是整数或纯数字字符串')
    if not valid_port(port):
        raise ValueError('端口必须在 1 到 65535 之间')
    return port


def extract_int(val, default=50) -> int:
    m = re.search(r'\d+', str(val or ''))
    return int(m.group()) if m else default


def _decode_subscription_bytes(raw_bytes: bytes, content_type: str = "") -> str:
    """兼容 UTF-16 / UTF-8-SIG / GB18030 解码订阅字节流，并拦截无效 HTML 错误页。"""
    text = ""
    if raw_bytes.startswith((b'\xff\xfe', b'\xfe\xff')):
        try:
            text = raw_bytes.decode('utf-16', errors='strict')
        except UnicodeDecodeError:
            text = ""
    if not text:
        candidates = []
        m_cs = re.search(r'charset=([^\s;,"\'`]+)', content_type or "", re.IGNORECASE)
        if m_cs:
            cs = m_cs.group(1).strip().lower()
            if cs not in ('iso-8859-1', 'latin1'):
                candidates.append(cs)
        candidates.extend(['utf-8-sig', 'gb18030'])
        for enc in candidates:
            try:
                text = raw_bytes.decode(enc, errors='strict')
                break
            except (LookupError, UnicodeDecodeError):
                continue
        if not text:
            text = raw_bytes.decode('utf-8', errors='ignore')

    stripped = text.lstrip('\ufeff \t\r\n').lower()
    ct_main = (content_type or "").split(';', 1)[0].strip().lower()
    looks_like_html = stripped.startswith(('<!doctype html', '<html', '<head', '<body'))
    if looks_like_html or (ct_main == 'text/html' and stripped.startswith('<')):
        if not SHARE_SCHEME_RE.search(text) and not _CLASH_TOP_KEY_RE.search(text):
            raise ValueError("订阅地址返回了 HTML 网页（可能订阅已失效、需要登录或被 Cloudflare 拦截）")
    return text


def fetch_text_limited(url: str, proxies=None, timeout: int = 15,
                       max_bytes: int = MAX_SUB_BYTES, stop_fn=None) -> str:
    """流式下载文本内容，超过上限立即中断，自动兼容多编码并识别无效 HTML 错误页。"""
    data = bytearray()
    total = 0
    content_type = ""
    with requests.Session() as session:
        # 只使用程序内配置的代理，忽略系统 HTTP(S)_PROXY，避免配置/操作不一致。
        session.trust_env = False
        with session.get(
            url,
            headers={'User-Agent': 'clash-verge/v1.7.7'},
            proxies=proxies,
            timeout=timeout,
            stream=True,
        ) as r:
            r.raise_for_status()
            content_type = r.headers.get('Content-Type') or ''
            cl = r.headers.get('Content-Length')
            if cl and cl.isdigit() and int(cl) > max_bytes:
                raise ValueError("订阅文件超过 20MB 上限，已取消加载")
            for chunk in r.iter_content(chunk_size=65536):
                if stop_fn and stop_fn():
                    raise InterruptedError("下载已取消")
                if chunk:
                    total += len(chunk)
                    if total > max_bytes:
                        raise ValueError("订阅文件超过 20MB 上限，已取消加载")
                    data.extend(chunk)
    return _decode_subscription_bytes(bytes(data), content_type)


# ==================== 协议解析与格式互转 ====================

VALID_UTLS_FPS = {'chrome', 'firefox', 'safari', 'ios', 'android', 'edge', '360', 'qq', 'random', 'randomized'}

SUPPORTED_SHARE_SCHEMES = {
    'vmess', 'vless', 'trojan', 'ss', 'ssr', 'tuic', 'socks', 'socks5',
    'hysteria', 'hysteria2', 'hy2', 'anytls', 'http', 'https', 'wireguard',
    'naive', 'naive+https', 'naive+quic', 'mieru', 'mierus', 'masque'
}
SHARE_SCHEME_RE = re.compile(r'(?i)(?<![A-Za-z0-9+.-])([A-Za-z][A-Za-z0-9+.-]*)://')
_CLASH_TOP_KEY_RE = re.compile(r'(?m)^(?:proxies|proxy-providers)\s*:(?:\s|$|#)')


def result_state_label(state) -> str:
    return {
        RESULT_TIMEOUT: "超时",
        RESULT_CONFIG_INVALID: "配置无效",
        RESULT_ENV_FAILED: "环境失败",
        RESULT_UNSUPPORTED: "内核不支持",
        RESULT_DEP_MISSING: "缺少前置",
    }.get(state, "未测速")


def format_elapsed_time(seconds: float) -> str:
    """把耗时格式化为 12s / 4min 5s / 1h 2min 5s，分钟不补零。"""
    total = max(0, int(seconds))
    if total < 60:
        return f"{total}s"
    if total < 3600:
        minutes, secs = divmod(total, 60)
        return f"{minutes}min" if secs == 0 else f"{minutes}min {secs}s"
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    return f"{hours}h {minutes}min {secs}s"


_FAST_NET_NAMES = frozenset({'tcp', 'ws', 'grpc', 'xhttp', 'httpupgrade', 'h2', 'http', 'mkcp', 'xdrive'})


def _clean_net_name(raw_net, default: str = 'tcp'):
    if isinstance(raw_net, str):
        s_fast = raw_net.strip().lower()
        if s_fast in _FAST_NET_NAMES:
            return s_fast, False
        if s_fast in ('', 'none', 'raw'):
            return 'tcp', False
    s = str(raw_net or default).strip()
    cleaned = False
    if '%' in s:
        unq = urllib.parse.unquote(s)
        if unq != s:
            s, cleaned = unq, True
    s = s.lower()
    m = re.search(r'[#?@¬]', s)
    if m:
        prefix = s[:m.start()].strip()
        if prefix:
            s, cleaned = prefix, True
    m_glued = re.search(
        r'(?:vmess|vless|trojan|ssr|ss|tuic|hysteria2|hysteria|hy2|anytls|wireguard'
        r'|naive(?:\+https|\+quic)?)://', s
    )
    if m_glued and m_glued.start() > 0:
        prefix = s[:m_glued.start()].strip()
        if prefix:
            s, cleaned = prefix, True
    if s in ('', 'none', 'raw'):
        s = 'tcp'
    elif s in ('udp', 'tcp,udp', 'udp,tcp'):
        s = 'tcp'
        cleaned = True
    elif s == 'splithttp':
        s = 'xhttp'
        cleaned = True
    return s, cleaned

def _normalize_reality_query_params(params: dict) -> dict:
    """兼容 Reality 公钥/短 ID 的常见分享参数别名，保留原始参数字典。"""
    # 只有确实缺字段时才复制并扫描别名，避免每个 VLESS/Trojan 节点都额外构造字典。
    normalized = params
    if not normalized.get('pbk'):
        for k, v in params.items():
            if v and str(k).lower().replace('_', '-') in ('publickey', 'public-key'):
                normalized = dict(params)
                normalized['pbk'] = v
                break
    if not normalized.get('sid'):
        for k, v in params.items():
            if v and str(k).lower().replace('_', '-') in ('shortid', 'short-id'):
                if normalized is params:
                    normalized = dict(params)
                normalized['sid'] = v
                break
    return normalized


_CAMEL_QUERY_ALIASES = {
    'allowinsecure': 'allowInsecure',
    'headertype': 'headerType',
    'packetencoding': 'packetEncoding',
    'servicename': 'serviceName',
    'obfsparam': 'obfsParam',
    'publickey': 'publicKey',
    'privatekey': 'privateKey',
    'presharedkey': 'preSharedKey',
    'pinsha256': 'pinSHA256',
}


def _unquote_query_pairs(query_str: str, keep_blank_values: bool = False):
    """按 & 拆分 query，仅做百分号解码，不把字面 + 当作空格。

    分享链接中的 Base64 公钥/密钥经常直接携带 +，若使用 parse_qsl 会被
    静默替换为空格，导致握手失败。
    """
    pairs = []
    for part in query_str.split('&'):
        if not part:
            continue
        key, _sep, value = part.partition('=')
        if '%' in key:
            key = urllib.parse.unquote(key)
        if '%' in value:
            value = urllib.parse.unquote(value)
        if not value and not keep_blank_values:
            continue
        pairs.append((key, value))
    return pairs


def _parse_share_query(query_str: str, keep_blank_values: bool = False) -> dict:
    """解析分享链接 query：保留原大小写键，同时补齐小写与驼峰别名，并合并重复的 alpn 参数。"""
    pairs = _unquote_query_pairs(query_str, keep_blank_values=keep_blank_values)
    params = dict(pairs)
    alpn_vals = []
    for k, v in pairs:
        kl = str(k).lower()
        params.setdefault(kl, v)
        camel = _CAMEL_QUERY_ALIASES.get(kl)
        if camel:
            params.setdefault(camel, v)
        if kl == 'alpn' and str(v).strip():
            alpn_vals.append(str(v).strip())
    if len(alpn_vals) > 1:
        params['alpn'] = ','.join(alpn_vals)
    return params


def _apply_share_tls_params(proxy: dict, params: dict, proto: str, security: str) -> None:
    """将 VLESS/Trojan 分享链接中的 TLS/Reality 参数映射到统一节点字段。"""
    proxy['tls'] = True
    sni = params.get('sni') or params.get('peer') or params.get('servername')
    if sni:
        proxy['servername' if proto == 'vless' else 'sni'] = sni
    if params.get('fp'):
        proxy['client-fingerprint'] = params['fp']
    if params.get('alpn'):
        proxy['alpn'] = _normalize_alpn_values(params['alpn'])
    if params.get('pcs'):
        proxy['x-pcs'] = params['pcs']
    if params.get('vcn'):
        proxy['x-vcn'] = params['vcn']
    if security == 'reality':
        proxy['reality-opts'] = {
            'public-key': params.get('pbk', ''),
            'short-id': params.get('sid', ''),
        }
        if params.get('spx'):
            proxy['x-spx'] = params['spx']


def _normalize_alpn_values(value):
    """将 ALPN 字符串或序列统一转换为去空白的字符串列表。"""
    if isinstance(value, str):
        values = value.split(',')
    elif isinstance(value, (list, tuple)):
        values = value
    else:
        return None
    return [str(item).strip() for item in values if str(item).strip()]


def _find_suspicious_alpn_values(value):
    """找出不在常见 ALPN 标识中的值，仅用于提醒，不据此自动删除。"""
    values = _normalize_alpn_values(value)
    if values is None:
        return []
    known = {
        'h2', 'http/1.1', 'h3', 'h2c',
        'spdy/3', 'spdy/3.1', 'acme-tls/1',
        'dot', 'doq', 'mqtt', 'xmpp-client', 'xmpp-server',
        'stun.turn', 'stun.nat-discovery',
    }
    return [
        item for item in values
        if item.lower() not in known and not re.fullmatch(r'h3-\d+', item.lower())
    ]


def coerce_proxy_fields(p: dict):
    """在导入出口统一规整节点字段，返回 (clean_dict, errors)。

    errors 中以 required: 开头表示节点必须丢弃，optional: 表示仅丢弃该字段。
    """
    errors = []
    if not isinstance(p, dict):
        return {}, ['required:节点配置不是字典']
    clean = dict(p)

    for key in ('type', 'server'):
        if key in clean:
            clean[key] = str(clean[key]).strip()
    clean['type'] = str(clean.get('type', '')).lower()
    if not clean['type'] or not clean.get('server'):
        errors.append('required:缺少协议或服务器')
        return clean, errors

    try:
        clean['port'] = parse_port_value(clean.get('port'))
    except (TypeError, ValueError):
        errors.append('required:端口非法')
        return clean, errors

    if 'network' in clean and clean['type'] in ('vmess', 'vless', 'trojan'):
        cleaned_net, _ = _clean_net_name(clean['network'], default='')
        if cleaned_net in ('', 'tcp'):
            clean.pop('network', None)
        else:
            clean['network'] = cleaned_net

    if 'alterId' in clean:
        try:
            clean['alterId'] = int(clean['alterId'])
        except (TypeError, ValueError):
            clean.pop('alterId', None)
            errors.append('optional:alterId')

    if 'mtu' in clean:
        try:
            mtu = int(clean['mtu'])
            if mtu <= 0:
                raise ValueError('mtu 必须为正数')
            clean['mtu'] = mtu
        except (TypeError, ValueError):
            clean.pop('mtu', None)
            errors.append('optional:mtu')

    if 'alpn' in clean:
        alpn_clean = _normalize_alpn_values(clean['alpn'])
        if alpn_clean is None:
            clean.pop('alpn', None)
            errors.append('optional:alpn')
        elif alpn_clean:
            clean['alpn'] = alpn_clean
        else:
            clean.pop('alpn', None)

    if 'reserved' in clean:
        try:
            reserved = [int(x) for x in clean['reserved']]
            if len(reserved) != 3 or any(x < 0 or x > 255 for x in reserved):
                raise ValueError('reserved 需要 3 个 0-255 的整数')
            clean['reserved'] = reserved
        except (TypeError, ValueError):
            clean.pop('reserved', None)
            errors.append('optional:reserved')
    if 'dialer-proxy' in clean:
        dp = str(clean['dialer-proxy'] or '').strip()
        if dp:
            clean['dialer-proxy'] = dp
        else:
            clean.pop('dialer-proxy', None)
    return clean, errors



def _split_proxy_field_errors(errors):
    """统一拆分字段校验错误，返回 (必需字段错误, 可选字段错误)，并去掉内部分类前缀。"""
    required = []
    optional = []
    for error in errors or ():
        message = str(error)
        if message.startswith('required:'):
            required.append(message[len('required:'):])
        elif message.startswith('optional:'):
            optional.append(message[len('optional:'):])
    return required, optional

def _ensure_cidr(addr: str) -> str:
    addr = str(addr).strip()
    if not addr or '/' in addr:
        return addr
    return f"{addr}/128" if ':' in addr else f"{addr}/32"


def _to_singbox_server_ports(raw_ports) -> list:
    items = []
    for part in str(raw_ports or '').split(','):
        part = part.strip()
        if not part:
            continue
        if '-' in part:
            a, b = part.split('-', 1)
            if a.strip().isdigit() and b.strip().isdigit():
                items.append(f"{a.strip()}:{b.strip()}")
        elif ':' in part:
            a, b = part.split(':', 1)
            if a.strip().isdigit() and b.strip().isdigit():
                items.append(f"{a.strip()}:{b.strip()}")
        elif part.isdigit():
            items.append(f"{part}:{part}")
    return items


def _clash_ss_plugin_to_singbox(plugin_name: str, opts):
    """将 Clash/SIP002 的 SS plugin 转换为 sing-box 支持的 (plugin, plugin_opts)。"""
    pname = str(plugin_name or '').strip().lower()
    if not pname:
        return None, None
    opts = opts if isinstance(opts, dict) else {}
    if pname in ('obfs', 'obfs-local', 'simple-obfs'):
        parts = []
        if 'obfs' in opts:
            for k, v in opts.items():
                if isinstance(v, (dict, list, tuple)):
                    continue
                if v not in (None, '', False):
                    parts.append(str(k) if v is True else f"{k}={v}")
        else:
            if opts.get('mode'):
                parts.append(f"obfs={opts['mode']}")
            if opts.get('host'):
                parts.append(f"obfs-host={opts['host']}")
        return 'obfs-local', ';'.join(parts)
    if pname == 'v2ray-plugin':
        parts = []
        for k, v in opts.items():
            kl = str(k).strip().lower()
            if kl == 'skip-cert-verify':
                continue
            if isinstance(v, bool):
                if v:
                    if kl == 'mux':
                        parts.append('mux=4')
                    else:
                        parts.append(str(k).strip())
            elif isinstance(v, (dict, list, tuple)):
                continue
            elif v not in (None, ''):
                parts.append(f"{str(k).strip()}={v}")
        return 'v2ray-plugin', ';'.join(parts)
    return None, None


_XHTTP_EXTRA_TYPE_METADATA_KEY = '__nodesCatch2_extra_types__'
_XHTTP_TYPED_EXTRA_FIELDS = ('xPaddingBytes', 'scMaxEachPostBytes', 'scMinPostsIntervalMs')


def _json_value_type_name(value) -> str:
    if isinstance(value, bool):
        return 'bool'
    if isinstance(value, int):
        return 'int'
    if isinstance(value, float):
        return 'float'
    return 'str'


def _to_mihomo_xhttp_opts(xh: dict) -> dict:
    """将含 Xray extra 的 xhttp-opts 规整为 Mihomo v1.19.22+ 兼容格式，并记录被字符串化的 JSON 类型。"""
    if not isinstance(xh, dict):
        return {}
    out = {k: v for k, v in xh.items() if k != 'extra'}
    extra = xh.get('extra')
    if isinstance(extra, dict):
        original_types = dict(out.get('x-extra-types')) if isinstance(out.get('x-extra-types'), dict) else {}
        for key in _XHTTP_TYPED_EXTRA_FIELDS:
            value = extra.get(key)
            if value is not None and not isinstance(value, str):
                original_types[key] = _json_value_type_name(value)
        if original_types:
            out['x-extra-types'] = original_types
        if isinstance(extra.get('headers'), dict) and extra['headers'] and 'headers' not in out:
            out['headers'] = dict(extra['headers'])
        if 'noGRPCHeader' in extra and 'no-grpc-header' not in out:
            out['no-grpc-header'] = bool(extra['noGRPCHeader'])
        if extra.get('xPaddingBytes') is not None and 'x-padding-bytes' not in out:
            out['x-padding-bytes'] = str(extra['xPaddingBytes'])
        if extra.get('scMaxEachPostBytes') is not None and 'sc-max-each-post-bytes' not in out:
            out['sc-max-each-post-bytes'] = str(extra['scMaxEachPostBytes'])
        if extra.get('scMinPostsIntervalMs') is not None and 'sc-min-posts-interval-ms' not in out:
            out['sc-min-posts-interval-ms'] = str(extra['scMinPostsIntervalMs'])
        xmux = extra.get('xmux')
        if isinstance(xmux, dict) and 'reuse-settings' not in out:
            reuse = {}
            for xk, mk in _XHTTP_XMUX_TO_MIHOMO.items():
                if xk in xmux and xmux[xk] is not None:
                    reuse[mk] = xmux[xk]
            if reuse:
                out['reuse-settings'] = reuse
    return out


def _unmapped_xhttp_extra(xh: dict):
    """提取 Mihomo xhttp-opts 无对应字段的 Xray extra 及原始 JSON 类型元数据。"""
    if not isinstance(xh, dict):
        return None
    extra = xh.get('extra') if isinstance(xh.get('extra'), dict) else {}
    mapped = {
        'headers', 'noGRPCHeader', 'xPaddingBytes',
        'scMaxEachPostBytes', 'scMinPostsIntervalMs', 'xmux',
    }
    preserved = {k: v for k, v in extra.items() if k not in mapped}
    xmux = extra.get('xmux')
    if isinstance(xmux, dict):
        unknown_xmux = {k: v for k, v in xmux.items() if k not in _XHTTP_XMUX_TO_MIHOMO}
        if unknown_xmux:
            preserved['xmux'] = unknown_xmux
    original_types = dict(xh.get('x-extra-types')) if isinstance(xh.get('x-extra-types'), dict) else {}
    # YAML 注释从原始节点生成，而 sanitize_mihomo_proxy 处理的是副本；
    # 因此必须在这里直接从原始 extra 记录将被 Mihomo 字符串字段改写的 JSON 类型。
    for key in _XHTTP_TYPED_EXTRA_FIELDS:
        value = extra.get(key)
        if value is not None and not isinstance(value, str):
            original_types[key] = _json_value_type_name(value)
    if original_types:
        preserved[_XHTTP_EXTRA_TYPE_METADATA_KEY] = {
            key: value for key, value in original_types.items()
            if key in _XHTTP_TYPED_EXTRA_FIELDS and value in ('int', 'float', 'bool', 'str')
        }
    return preserved or None


def _encode_xhttp_yaml_metadata(xh: dict) -> str:
    """将 Mihomo 无法原生表达的 XHTTP 扩展编码为 YAML 注释内容。"""
    preserved = _unmapped_xhttp_extra(xh)
    if not preserved:
        return ''
    raw = json.dumps(preserved, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
    return base64.urlsafe_b64encode(raw).decode('ascii').rstrip('=')


def _iter_yaml_proxy_item_lines(raw_text: str):
    """按 proxies 列表实际缩进枚举节点行，忽略节点内部更深层的嵌套列表。"""
    in_proxies = False
    item_indent = None
    proxy_index = 0
    for line in (raw_text or '').splitlines():
        if not in_proxies:
            if re.match(r'^proxies\s*:\s*(?:#.*)?$', line):
                in_proxies = True
            continue
        if (
            line and not line[0].isspace() and not line.startswith('#')
            and not re.match(r'^-\s+', line)
        ):
            break
        match = re.match(r'^(\s*)-\s+', line)
        if not match:
            continue
        indent = len(match.group(1))
        if item_indent is None:
            item_indent = indent
        if indent != item_indent:
            continue
        yield proxy_index, line
        proxy_index += 1


_XHTTP_YAML_META_RE = re.compile(r'# nodesCatch2-xhttp-extra-v1:([A-Za-z0-9_-]+)(?:\s|$)')
_CUSTOM_YAML_META_RE = re.compile(r'(?:^|\s)nodesCatch2-custom-fields-v1:([A-Za-z0-9_-]+)(?:\s|$)')
_WIREGUARD_YAML_META_RE = re.compile(r'nodesCatch2-wireguard-address-v1:([A-Za-z0-9_-]+)')


def _decode_yaml_meta_token(token: str):
    token += '=' * (-len(token) % 4)
    return json.loads(base64.urlsafe_b64decode(token.encode('ascii')).decode('utf-8'))


def _extract_yaml_proxy_metadata(raw_text: str):
    """单次扫描同时提取 XHTTP / 自定义字段 / WireGuard 三类注释元数据。"""
    xhttp_metadata, custom_metadata, wireguard_metadata = {}, {}, {}
    for proxy_index, line in _iter_yaml_proxy_item_lines(raw_text):
        match = _XHTTP_YAML_META_RE.search(line)
        if match:
            try:
                value = _decode_yaml_meta_token(match.group(1))
                if isinstance(value, dict):
                    xhttp_metadata[proxy_index] = value
            except (ValueError, UnicodeDecodeError, json.JSONDecodeError):
                pass
        match = _CUSTOM_YAML_META_RE.search(line)
        if match:
            try:
                value = _decode_yaml_meta_token(match.group(1))
                if isinstance(value, dict):
                    custom_metadata[proxy_index] = value
            except (ValueError, UnicodeDecodeError, json.JSONDecodeError):
                pass
        match = _WIREGUARD_YAML_META_RE.search(line)
        if match:
            try:
                value = _decode_yaml_meta_token(match.group(1))
                if isinstance(value, list) and all(isinstance(item, str) for item in value):
                    wireguard_metadata[proxy_index] = value
            except (ValueError, UnicodeDecodeError, json.JSONDecodeError):
                pass
    return xhttp_metadata, custom_metadata, wireguard_metadata



def _restore_xhttp_yaml_metadata(proxy: dict, metadata: dict) -> None:
    """将 YAML 注释中的非标准 XHTTP 扩展恢复到节点内部 extra。"""
    if not isinstance(proxy, dict) or not isinstance(metadata, dict):
        return
    if str(proxy.get('network', '')).lower() != 'xhttp':
        return
    xh = proxy.get('xhttp-opts')
    if not isinstance(xh, dict):
        return
    extra = dict(xh.get('extra')) if isinstance(xh.get('extra'), dict) else {}
    for key, value in metadata.items():
        if key == _XHTTP_EXTRA_TYPE_METADATA_KEY and isinstance(value, dict):
            xh['x-extra-types'] = {
                type_key: type_name for type_key, type_name in value.items()
                if type_key in _XHTTP_TYPED_EXTRA_FIELDS
                and type_name in ('int', 'float', 'bool', 'str')
            }
        elif key == 'xmux' and isinstance(value, dict):
            xmux = dict(extra.get('xmux')) if isinstance(extra.get('xmux'), dict) else {}
            for xmux_key, xmux_value in value.items():
                xmux.setdefault(xmux_key, xmux_value)
            if xmux:
                extra['xmux'] = xmux
        else:
            extra.setdefault(key, value)
    if extra:
        xh['extra'] = extra


def _encode_custom_yaml_metadata(proxy: dict) -> str:
    """保存 YAML 原生字段无法表达的 nodesCatch2 扩展字段，供本程序重新导入时恢复。"""
    if not isinstance(proxy, dict):
        return ''
    preserved = {
        key: value for key, value in proxy.items()
        if str(key).startswith('x-') and key != 'x-import-id'
    }
    if str(proxy.get('network', '')).lower() == 'xhttp' and isinstance(proxy.get('xhttp-opts'), dict):
        # XHTTP 会被规范化为 Mihomo reuse-settings；保留原始内部结构以保证本程序往返一致。
        preserved['__xhttp_opts__'] = proxy['xhttp-opts']
    if not preserved:
        return ''
    raw = json.dumps(preserved, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
    return base64.urlsafe_b64encode(raw).decode('ascii').rstrip('=')


def _restore_custom_yaml_metadata(proxy: dict, metadata: dict) -> None:
    """恢复本程序 YAML 导出时写入注释的扩展字段。"""
    if not isinstance(proxy, dict) or not isinstance(metadata, dict):
        return
    for key, value in metadata.items():
        if key == '__xhttp_opts__' and str(proxy.get('network', '')).lower() == 'xhttp':
            # XHTTP 专项注释先恢复 x-extra-types；随后恢复原始 xhttp-opts 时必须合并，
            # 否则会把刚恢复的 JSON 类型信息覆盖掉。
            current_xh = proxy.get('xhttp-opts')
            restored_xh = dict(value) if isinstance(value, dict) else value
            if isinstance(restored_xh, dict) and isinstance(current_xh, dict):
                current_types = current_xh.get('x-extra-types')
                restored_types = restored_xh.get('x-extra-types')
                if isinstance(current_types, dict):
                    merged_types = dict(current_types)
                    if isinstance(restored_types, dict):
                        merged_types.update(restored_types)
                    restored_xh['x-extra-types'] = merged_types
            proxy['xhttp-opts'] = restored_xh
        elif str(key).startswith('x-'):
            proxy[key] = value


def _wireguard_address_key(value, include_prefix: bool = True) -> str:
    """生成 WireGuard 地址去重键；可选择保留 CIDR 前缀语义。"""
    raw = str(value or '').strip()
    if not raw:
        return ''
    if '/' in raw:
        host, prefix = raw.split('/', 1)
        suffix = '/' + prefix.strip() if include_prefix else ''
    else:
        host, suffix = raw, ''
    try:
        normalized = str(ipaddress.ip_address(host.strip()))
    except ValueError:
        normalized = host.strip().lower()
    return normalized + suffix


def _wireguard_addresses(proxy: dict) -> list:
    """保留不同 CIDR 的原始地址，同时避免兼容字段重复追加相同 IP。"""
    if not isinstance(proxy, dict):
        return []
    raw = proxy.get('x-addresses')
    addresses = []
    seen_exact = set()
    seen_hosts = set()
    if isinstance(raw, (list, tuple)):
        for value in raw:
            value = str(value or '').strip()
            exact_key = _wireguard_address_key(value)
            if not value or not exact_key or exact_key in seen_exact:
                continue
            addresses.append(value)
            seen_exact.add(exact_key)
            seen_hosts.add(_wireguard_address_key(value, include_prefix=False))
    for key in ('ip', 'ipv6'):
        raw_value = proxy.get(key)
        values = raw_value if isinstance(raw_value, (list, tuple)) else [raw_value]
        for item in values:
            value = str(item or '').strip()
            host_key = _wireguard_address_key(value, include_prefix=False)
            if value and host_key and host_key not in seen_hosts:
                addresses.append(value)
                seen_exact.add(_wireguard_address_key(value))
                seen_hosts.add(host_key)
    return addresses


def _wireguard_psk(proxy: dict) -> str:
    """读取 WireGuard 预共享密钥，兼容 Mihomo 的两种字段写法。"""
    if not isinstance(proxy, dict):
        return ''
    return str(proxy.get('preshared-key') or proxy.get('pre-shared-key') or '').strip()


def _set_wireguard_address_fields(proxy: dict, addresses) -> None:
    """保留原始地址/CIDR，并按地址族写入 Mihomo 的 ip 与 ipv6 字段。"""
    if not isinstance(proxy, dict):
        return
    clean = [str(value).strip() for value in (addresses or ()) if str(value).strip()]
    proxy['x-addresses'] = clean
    proxy.pop('ip', None)
    proxy.pop('ipv6', None)
    for value in clean:
        host = value.split('/', 1)[0].strip()
        try:
            version = ipaddress.ip_address(host).version
        except ValueError:
            # 保持旧版对非标准地址的容错行为，不在此处擅自丢弃原始值。
            version = 4 if 'ip' not in proxy else 6
        key = 'ip' if version == 4 else 'ipv6'
        if key not in proxy:
            proxy[key] = host


def _encode_wireguard_yaml_metadata(proxy: dict) -> str:
    """将 WireGuard 完整地址（含 CIDR 前缀）编码到 YAML 注释。"""
    if not isinstance(proxy, dict) or str(proxy.get('type', '')).lower() != 'wireguard':
        return ''
    addresses = _wireguard_addresses(proxy)
    if not addresses:
        return ''
    raw = json.dumps(addresses, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
    return base64.urlsafe_b64encode(raw).decode('ascii').rstrip('=')


def _restore_wireguard_yaml_metadata(proxy: dict, addresses) -> None:
    """恢复 WireGuard YAML 注释中的原始地址及 CIDR 前缀。"""
    if not isinstance(proxy, dict) or str(proxy.get('type', '')).lower() != 'wireguard':
        return
    if not isinstance(addresses, list) or not addresses:
        return
    _set_wireguard_address_fields(proxy, addresses)


def _to_xray_xhttp_extra(xh: dict):
    """从 xhttp-opts 提取或反推 Xray extra 字典（若无需 extra 则返回 None）。"""
    if not isinstance(xh, dict):
        return None
    # 不能因 extra 已存在就提前返回：Mihomo 规范字段可能与 extra 并存，
    # 必须合并转换，避免丢失 headers / padding / xmux 等字段。
    extra = dict(xh.get('extra')) if isinstance(xh.get('extra'), dict) else {}
    if isinstance(xh.get('headers'), dict) and xh['headers']:
        extra.setdefault('headers', dict(xh['headers']))
    if 'no-grpc-header' in xh:
        extra.setdefault('noGRPCHeader', bool(xh['no-grpc-header']))
    if xh.get('x-padding-bytes') is not None:
        extra.setdefault('xPaddingBytes', str(xh['x-padding-bytes']))
    if xh.get('sc-max-each-post-bytes') is not None:
        extra.setdefault('scMaxEachPostBytes', xh['sc-max-each-post-bytes'])
    if xh.get('sc-min-posts-interval-ms') is not None:
        extra.setdefault('scMinPostsIntervalMs', xh['sc-min-posts-interval-ms'])
    reuse = xh.get('reuse-settings')
    if isinstance(reuse, dict) and reuse:
        xmux = dict(extra.get('xmux')) if isinstance(extra.get('xmux'), dict) else {}
        for mk, xk in _XHTTP_MIHOMO_TO_XMUX.items():
            if mk in reuse and reuse[mk] is not None:
                xmux.setdefault(xk, reuse[mk])
        if xmux:
            extra['xmux'] = xmux

    original_types = xh.get('x-extra-types')
    if isinstance(original_types, dict):
        for key, type_name in original_types.items():
            if key not in extra:
                continue
            try:
                if type_name == 'int':
                    extra[key] = int(extra[key])
                elif type_name == 'float':
                    extra[key] = float(extra[key])
                elif type_name == 'bool':
                    value = extra[key]
                    extra[key] = value if isinstance(value, bool) else str(value).strip().lower() in ('1', 'true', 'yes', 'on')
                elif type_name == 'str':
                    extra[key] = str(extra[key])
            except (TypeError, ValueError, OverflowError):
                # 字段值可能已被用户修改为不兼容内容；保留当前字符串，不让导出失败。
                pass
    return extra or None

# ============ 放在 parse_share_link_to_mihomo 之前 ============

_KNOWN_QUERY_KEYS = frozenset(k.lower() for k in (
    'security','sni','peer','fp','alpn','pbk','sid','spx','flow','type','network','path','host','mode',
    'extra','encryption','allowInsecure','insecure','allow_insecure','headerType','packetEncoding',
    'serviceName','ed','eh','obfs','obfs-password','obfsParam','mport','plugin','udp','quic',
    'quic_congestion_control','congestion_control','udp_relay_mode','disable_sni','pcs','vcn',
    'publickey','public-key','address','ip','reserved','mtu','presharedkey','pre-shared-key','dns',
    'transport','protocol','multiplexing','handshake-mode','traffic-pattern','profile','port',
    'username','password','upmbps','downmbps','auth','pinSHA256','ech','fast-open',
    'xdrive','service','remotefolder','remote_folder','folder','secrets','s3','template',
    'segmentbytes','flushintervalms','pollintervalms','maxpollintervalms',
    'hole_timeout_ms','sessionttlseconds','stream_address','stream_port',
))

# Xray XDRIVE 能力探针使用的合法 VLESS Encryption（仅用于 run -test 格式探测）。
_XDRIVE_PROBE_ENCRYPTION = (
    'mlkem768x25519plus.native.0rtt.100-111-1111.75-0-111.50-0-3333.'
    'ptjHQxBQxTJ9MWr2cd5qWIflBSACHOevTauCQwa_71U'
)

_SS_CIPHERS = frozenset({    'aes-128-gcm','aes-192-gcm','aes-256-gcm','aes-128-cfb','aes-192-cfb','aes-256-cfb',
    'aes-128-ctr','aes-192-ctr','aes-256-ctr','aes-128-ofb','aes-192-ofb','aes-256-ofb',
    'chacha20','chacha20-ietf','xchacha20','chacha20-ietf-poly1305','xchacha20-ietf-poly1305',
    'rc4','rc4-md5','rc4-md5-6','salsa20','bf-cfb','cast5-cfb','des-cfb','idea-cfb','seed-cfb',
    'camellia-128-cfb','camellia-192-cfb','camellia-256-cfb',
    'sm4-gcm','sm4-cfb','sm4-ctr','sm4-ofb',
    'table','none','plain','dummy',
    '2022-blake3-aes-128-gcm','2022-blake3-aes-256-gcm','2022-blake3-chacha20-poly1305',
})


def _looks_like_query(text: str) -> bool:
    """片段里是否含已知协议参数（用于判断 # 后面是水印还是被吞掉的 query）"""
    text = text or ''
    if '=' not in text:
        return False
    keys = re.findall(r'(?:^|&)([A-Za-z][A-Za-z0-9_.\-]*)=', text)
    return any(k.lower() in _KNOWN_QUERY_KEYS for k in keys)


def _classify_extra_json(text: str):
    """区分 extra JSON 的明显截断与一般语法错误；不尝试修复原文。"""
    value = str(text or '').strip()
    if not value:
        return 'empty', ''
    try:
        parsed = json.loads(value)
    except json.JSONDecodeError as exc:
        at_end = exc.pos >= max(0, len(value) - 1)
        end_messages = ('unexpected end of data', 'unterminated string')
        likely_truncated = at_end or any(msg in exc.msg.lower() for msg in end_messages)
        if likely_truncated:
            return 'truncated', f'JSON疑似截断（解析位置 {exc.pos}/{len(value)}：{exc.msg}）'
        return 'invalid', f'JSON语法错误（解析位置 {exc.pos}/{len(value)}：{exc.msg}）'
    except (TypeError, ValueError) as exc:
        return 'invalid', f'JSON解析失败（{exc}）'
    if not isinstance(parsed, dict):
        return 'shape', 'JSON语法有效，但extra顶层不是对象'
    return 'valid', ''


def _split_main_and_remarks(rest: str):
    """回收被 #水印 截断的 query，并保留水印文字；返回 (main_part, remarks, recovered)"""
    if '#' not in rest:
        return rest, '', False
    segs = rest.split('#')
    main, remarks, recovered = segs[0], '', False
    for seg in segs[1:]:
        seg = seg.strip()
        if not seg:
            continue
        tail = ''
        remark_candidate = ''
        if _looks_like_query(seg):
            tail = seg
        else:
            i = seg.find('&')
            if i > 0 and _looks_like_query(seg[i + 1:]):
                remark_candidate = seg[:i].strip()
                tail = seg[i + 1:]
        if tail:
            main += ('&' if '?' in main else '?') + tail
            recovered = True
            if remark_candidate and not remarks:
                remarks = urllib.parse.unquote(remark_candidate).strip()
        elif not remarks:
            remarks = urllib.parse.unquote(seg).strip()
    return main, remarks, recovered

def _recover_watermarked_vmess_json(rest: str):
    """仅在能识别并完整校验水印拼接内容时，恢复被 #水印 插断的明文 VMess JSON。"""
    prefix, marker, fragment = str(rest or '').partition('#')
    if not marker or not prefix.lstrip().startswith('{') or not fragment:
        return None

    # 分享源常把 # 后的 JSON 续文 URL 编码；解码后再检查明确的水印特征。
    suffix = urllib.parse.unquote(fragment)
    watermark_re = re.compile(
        r'(?:\\u[0-9a-fA-F]{4}){1,4}[0-9]{1,6}@[A-Za-z0-9][A-Za-z0-9_.-]{1,63}'
    )
    cleaned_suffix, count = watermark_re.subn('', suffix, count=1)
    if count != 1:
        return None

    # 水印后必须紧接 JSON 结构内容，避免把普通 #备注拼接进 JSON。
    if not re.match(r'\s*(?:["}]|,)', cleaned_suffix):
        return None

    candidate = prefix + cleaned_suffix
    try:
        cfg = json.loads(candidate)
    except (TypeError, ValueError):
        return None
    if not isinstance(cfg, dict):
        return None
    if not all(str(cfg.get(key) or '').strip() for key in ('add', 'port', 'id')):
        return None
    return candidate


def _normalize_query_str(query_str: str) -> tuple[str, bool]:
    """修复被上游 HTML 转义并二次 URL 编码的 &amp%3B / &%3B 参数分隔符。"""
    s = str(query_str or '')
    cleaned = re.sub(
        r'(^|&)(?:amp(?:;|%3[bB])|%3[bB])',
        lambda m: m.group(1),
        s,
        flags=re.IGNORECASE,
    )
    return cleaned, (cleaned != s)

def _repair_plus_spaced_json(text: str):
    """仅当 JSON 解析失败且双引号外存在 +（空格被 urlencode 成 +/%2B）时，还原空格再解析。"""
    value = str(text or '').strip()
    if not value:
        return None, False
    try:
        parsed = json.loads(value)
        return (parsed if isinstance(parsed, dict) else None), False
    except (TypeError, ValueError):
        pass

    if '+' not in value:
        return None, False

    out = []
    in_string = False
    escaped = False
    changed = False
    for ch in value:
        if in_string:
            out.append(ch)
            if escaped:
                escaped = False
            elif ch == '\\':
                escaped = True
            elif ch == '"':
                in_string = False
        else:
            if ch == '"':
                in_string = True
                out.append(ch)
            elif ch == '+':
                out.append(' ')
                changed = True
            else:
                out.append(ch)
    if not changed:
        return None, False
    try:
        parsed = json.loads(''.join(out))
    except (TypeError, ValueError):
        return None, False
    return (parsed if isinstance(parsed, dict) else None), True


def split_host_port(host_port: str, default_port: int = 0, require_port: bool = True):
    """加固版：常见 domain:port / ipv4:port 走无正则快路径。"""
    s = str(host_port or '').strip()
    if s and '[' not in s and '?' not in s and '#' not in s and '/' not in s and s.count(':') == 1:
        host, port_text = s.split(':', 1)
        host, port_text = host.strip(), port_text.strip()
        if host and port_text.isdigit():
            port = int(port_text)
            if 1 <= port <= 65535:
                return host, port
            raise ValueError(f'端口超出范围({port})')
    s = re.split(r'[?#]', s, maxsplit=1)[0].strip()
    if s.startswith('['):
        end = s.find(']')
        if end < 0:
            raise ValueError('IPv6 地址缺少 "]"')
        host = s[1:end].strip()
        tail = s[end + 1:].split('/', 1)[0].strip()
        port_text = tail[1:].strip() if tail.startswith(':') else ''
    else:
        s = s.split('/', 1)[0].strip()
        if s.count(':') == 1:
            host, port_text = s.rsplit(':', 1)
            host, port_text = host.strip(), port_text.strip()
        elif s.count(':') > 1:
            is_bare_ipv6 = False
            try:
                ipaddress.ip_address(s)
                is_bare_ipv6 = True
            except ValueError:
                pass
            if is_bare_ipv6:
                host, port_text = s, ''
            else:
                cand_host, cand_port = s.rsplit(':', 1)
                cand_host, cand_port = cand_host.strip(), cand_port.strip()
                is_ipv6_prefix = False
                if cand_port.isdigit():
                    try:
                        ipaddress.ip_address(cand_host)
                        is_ipv6_prefix = True
                    except ValueError:
                        pass
                if is_ipv6_prefix:
                    host, port_text = cand_host, cand_port
                else:
                    host, port_text = s, ''
        else:
            host, port_text = s, ''   # 无端口域名或 IPv4
    if not host:
        raise ValueError('服务器地址为空')
    if not port_text:
        if default_port:
            return host, int(default_port)
        if not require_port:
            return host, 0
        raise ValueError('缺少端口')
    if not port_text.isdigit():
        raise ValueError(f'端口非法({port_text})')
    port = int(port_text)
    if not valid_port(port):
        raise ValueError(f'端口超出范围({port})')
    return host, port


def split_host_port_multi(host_port: str):
    """Hysteria 官方 URI 允许 host:443,2000-3000 多端口；返回 (host, first_port, ports_text)"""
    s = re.split(r'[?#]', str(host_port or '').strip(), maxsplit=1)[0].split('/', 1)[0].strip()
    if s.startswith('['):
        end = s.find(']')
        if end < 0:
            raise ValueError('IPv6 地址缺少 "]"')
        host = s[1:end].strip()
        tail = s[end + 1:].strip()
        port_text = tail[1:].strip() if tail.startswith(':') else ''
    elif s.count(':') == 1:
        host, port_text = s.rsplit(':', 1)
        host, port_text = host.strip(), port_text.strip()
    else:
        host, port_text = s, ''
    if not host:
        raise ValueError('服务器地址为空')
    if not port_text:
        return host, 443, ''
    for seg in port_text.split(','):
        seg = seg.strip()
        if re.fullmatch(r'\d{1,5}', seg):
            if not valid_port(int(seg)):
                raise ValueError(f'端口超出范围({seg})')
        elif re.fullmatch(r'\d{1,5}-\d{1,5}', seg):
            a, b = (int(x) for x in seg.split('-'))
            if not (1 <= a <= b <= 65535):
                raise ValueError(f'端口范围非法({seg})')
        else:
            raise ValueError(f'端口非法({port_text})')
    first = int(re.match(r'\d+', port_text).group())
    multi = port_text if (',' in port_text or '-' in port_text) else ''
    return host, first, multi


def _split_authority(main_part: str):
    """先切 query，再按最后一个 @ 切 userinfo（兼容密码含 @ 与 path 含 @）"""
    authority, query_str = (main_part.split('?', 1) + [''])[:2]
    if '@' not in authority:
        raise ValueError("缺少'@'分隔符")
    user_part, host_port = authority.rsplit('@', 1)
    return user_part, host_port, query_str

def base64_decode_strict(s: str) -> str:
    """凭证专用严格解码：坏 base64 不再被 errors='ignore' 洗成乱码"""
    try:
        t = re.sub(r'\s+', '', str(s or '')).replace('-', '+').replace('_', '/')
        if not t:
            return ''
        t += '=' * ((4 - len(t) % 4) % 4)
        return base64.b64decode(t, validate=True).decode('utf-8', 'strict')
    except Exception:
        return ''

_UUID_RE = re.compile(r'[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}')
_CTRL_CHAR_RE = re.compile(r'[\x00-\x1f\x7f]')
_VLESS_ONLY_KEYS = {'encryption', 'security', 'pbk', 'sid', 'spx', 'flow',
                    'headertype', 'servicename', 'fm', 'mode', 'extra', 'type'}

def _looks_like_mislabeled_vless(body_part: str, query_str: str) -> bool:
    if '@' not in body_part or '=' not in query_str:
        return False
    # 先判断 query 是否带 VLESS 专有参数，避免普通 SS 节点做无谓的 unquote/UUID 校验。
    keys = {k.lower() for k, _ in _unquote_query_pairs(query_str)}
    if 'plugin' in keys or not (keys & _VLESS_ONLY_KEYS):
        return False
    cred = urllib.parse.unquote(body_part.rsplit('@', 1)[0]).strip()
    if not _UUID_RE.fullmatch(cred):
        return False
    return ':' not in base64_decode_strict(cred)

def _ws_opts(path: str, host: str, params: dict) -> dict:
    ws = {'path': path or '/'}
    if host:
        ws['headers'] = {'Host': host}
    ed = str(params.get('ed') or '')
    if not ed:
        m = re.search(r'[?&]ed=(\d+)', path or '')
        if m:
            ed = m.group(1)
    if ed.isdigit():
        ws['max-early-data'] = int(ed)
    if params.get('eh'):
        ws['early-data-header-name'] = params['eh']
    return ws

def _normalize_share_link_protocol(source_proto: str) -> tuple[str, bool]:
    """统一分享链接协议别名，并返回是否启用 Naive QUIC 模式。"""
    source_proto = str(source_proto or '').lower()
    aliases = {
        'hy2': 'hysteria2',
        'socks': 'socks5',
        'https': 'http',
        'naive+https': 'naive',
        'naive+quic': 'naive',
        'mierus': 'mieru',
    }
    return aliases.get(source_proto, source_proto), source_proto == 'naive+quic'


def _is_explicit_http_proxy_uri(link: str) -> bool:
    """区分 HTTP 代理 URI 与普通网页 URL，避免将网站地址导入为代理节点。"""
    try:
        parsed = urllib.parse.urlsplit(str(link or '').strip())
        if parsed.scheme.lower() not in ('http', 'https') or not parsed.hostname:
            return False
        # HTTP 代理分享 URI 必须提供认证信息或显式端口；普通网页 URL 通常两者皆无。
        has_auth = parsed.username is not None or parsed.password is not None
        has_explicit_port = parsed.port is not None
        # 代理节点 URI 不应带网页资源路径；允许空路径或根路径。
        has_proxy_path = parsed.path in ('', '/')
        return (has_auth or has_explicit_port) and has_proxy_path
    except (TypeError, ValueError):
        return False
        
_HTML_ENTITY_RE = re.compile(r'&(?:amp|lt|gt|quot|apos|#\d+|#[xX][0-9a-fA-F]+);')

def _build_xdrive_opts(params: dict):
    """把 Hiddify JSON 或扁平 query 参数归一为 Xray 的 xdriveSettings。"""
    if not isinstance(params, dict):
        return None
    raw = params.get('xdrive') or params.get('xdriveSettings')
    if raw not in (None, ''):
        obj, _ = _repair_plus_spaced_json(str(raw))
        return dict(obj) if isinstance(obj, dict) else None
    lower = {str(k).lower(): v for k, v in params.items()}
    xd = {}
    if lower.get('service'):
        xd['service'] = str(lower['service']).strip()
    folder = lower.get('remotefolder') or lower.get('remote_folder') or lower.get('folder')
    if folder:
        xd['remoteFolder'] = str(folder)
    sec_raw = str(lower.get('secrets') or '').strip()
    if sec_raw:
        obj, _ = _repair_plus_spaced_json(sec_raw)
        xd['secrets'] = obj if isinstance(obj, list) else [x for x in sec_raw.split(',') if x]
    for key in ('s3', 'template'):
        raw_val = str(lower.get(key) or '').strip()
        if raw_val:
            obj, _ = _repair_plus_spaced_json(raw_val)
            xd[key] = obj if obj is not None else raw_val
    numeric = {
        'segmentbytes': 'segmentBytes', 'flushintervalms': 'flushIntervalMs',
        'pollintervalms': 'pollIntervalMs', 'maxpollintervalms': 'maxPollIntervalMs',
        'hole_timeout_ms': 'hole_timeout_ms', 'sessionttlseconds': 'sessionTTLSeconds',
    }
    for src, dst in numeric.items():
        val = lower.get(src)
        try:
            if val not in (None, ''):
                xd[dst] = int(val)
        except (TypeError, ValueError):
            pass
    return xd


def parse_share_link_to_mihomo(link: str, default_insecure: bool = True):
    link = (link or '').strip()
    if '&' in link and ';' in link:
        link = _HTML_ENTITY_RE.sub(lambda m: html.unescape(m.group(0)), link)
    if '://' not in link:
        return None, "格式缺少协议头'://'"
    try:
        source_proto, rest = link.split('://', 1)
        source_proto = source_proto.lower()
        proto, quic_mode = _normalize_share_link_protocol(source_proto)
        if proto == 'http' and not _is_explicit_http_proxy_uri(link):
            return None, "普通 HTTP/HTTPS 网页 URL 不符合代理分享链接特征（需认证信息或显式端口，且不能包含网页路径）"
        raw_link_dirty = False

        main_part, remarks, recovered = _split_main_and_remarks(rest)
        raw_link_dirty = raw_link_dirty or recovered
        if '?' in main_part:
            head_part, q_tail = main_part.split('?', 1)
            q_low = q_tail.lower()
            if '%3b' in q_low or 'amp;' in q_low:
                q_tail, q_cleaned = _normalize_query_str(q_tail)
                if q_cleaned:
                    main_part = f"{head_part}?{q_tail}"
                    raw_link_dirty = True
        proxy = None

        # ---------------- VMess ----------------
        if proto == 'vmess':
            b64_part, query_str = (main_part.split('?', 1) + [''])[:2]
            b64_part = b64_part.strip()
            if '%' in b64_part:
                b64_part = urllib.parse.unquote(b64_part)
            # VMess 常见格式是 Base64(JSON)，部分订阅源也直接输出 vmess://{...} 明文 JSON。
            # 对被分享源水印插断的明文 JSON，仅接受可识别水印且恢复后通过完整 JSON 校验的内容。
            is_plain_json = b64_part.startswith('{')
            if is_plain_json and '#' in rest:
                recovered_json = _recover_watermarked_vmess_json(rest)
                if recovered_json:
                    b64_part = recovered_json
                    remarks = ''  # 丢弃水印片段，优先使用 JSON 内原始 ps 作为节点名称。
                    raw_link_dirty = True
            dec_str = b64_part if is_plain_json else base64_decode(b64_part)
            if not dec_str:
                return None, "VMess Base64解码为空或损坏"
            brace = dec_str.find('{')
            if brace < 0:
                return None, "VMess内容非合法JSON"
            try:
                cfg = _json_loads(dec_str[brace:])
            except Exception:
                try:
                    cfg, _end = json.JSONDecoder().raw_decode(dec_str[brace:])
                except Exception:
                    return None, "VMess JSON格式错误"
            if not isinstance(cfg, dict):
                return None, "VMess JSON 不是对象"
            q_params = _parse_share_query(query_str) if query_str else {}
            server = str(cfg.get('add', '')).strip()
            if server.startswith('[') and server.endswith(']'):
                server = server[1:-1].strip()
            try:
                port = int(str(cfg.get('port', 0)).strip() or 0)
            except (TypeError, ValueError):
                port = 0
            uuid = str(cfg.get('id', '')).strip()
            if not server:
                return None, "缺少服务器地址(add)"
            if not valid_port(port):
                return None, f"端口非法({cfg.get('port')})"
            if not uuid:
                return None, "缺少用户ID(id/uuid)"
            remarks = remarks or str(cfg.get('ps', '')).strip() or f"{server}:{port}"
            try:
                aid = int(str(cfg.get('aid', 0) or 0).strip() or 0)
            except (TypeError, ValueError):
                aid = 0
            insecure = default_insecure if cfg.get('insecure', '') == '' \
                else str(cfg.get('insecure')).lower() in ('1', 'true')
            proxy = {
                'type': 'vmess', 'server': server, 'port': port, 'uuid': uuid,
                'alterId': aid, 'cipher': cfg.get('scy') or 'auto', 'udp': True,
                'tls': str(cfg.get('tls', '')).strip().lower() in ('tls', 'true', '1'), 'skip-cert-verify': insecure,
            }
            if cfg.get('sni'):
                proxy['servername'] = str(cfg['sni']).strip()
            if cfg.get('fp'):
                proxy['client-fingerprint'] = str(cfg['fp']).strip()
            if cfg.get('alpn'):
                proxy['alpn'] = _normalize_alpn_values(cfg['alpn'])
            if cfg.get('pcs'):
                proxy['x-pcs'] = str(cfg['pcs']).strip()
            if cfg.get('vcn'):
                proxy['x-vcn'] = str(cfg['vcn']).strip()

            net, net_cleaned = _clean_net_name(cfg.get('net', 'tcp'))
            raw_link_dirty = raw_link_dirty or net_cleaned
            if net == 'tcp' and str(cfg.get('type', '')).lower() == 'http':
                net = 'http'
            if net and net not in ('tcp', 'raw'):
                if net in ('kcp', 'mkcp'):
                    proxy['network'] = 'mkcp'
                    mk = {}
                    ht = str(cfg.get('type') or q_params.get('headerType') or '').strip()
                    if ht and ht.lower() != 'none':
                        mk['header-type'] = ht
                    sd = str(cfg.get('path') or q_params.get('seed') or '').strip()
                    if sd:
                        mk['seed'] = sd
                    if mk:
                        proxy['mkcp-opts'] = mk
                else:
                    proxy['network'] = net
                    if net == 'http':
                        paths = [x.strip() for x in str(cfg.get('path') or '/').split(',') if x.strip()] or ['/']
                        hosts = [x.strip() for x in str(cfg.get('host') or '').split(',') if x.strip()]
                        ho = {'path': paths}
                        if hosts:
                            ho['headers'] = {'Host': hosts}
                        proxy['http-opts'] = ho
                    elif net == 'ws':
                        proxy['ws-opts'] = _ws_opts(str(cfg.get('path') or '/'),
                                                    str(cfg.get('host') or '').strip(), q_params)
                    elif net == 'grpc':
                        svc = str(cfg.get('path') or cfg.get('serviceName') or '').strip()
                        if svc:
                            proxy['grpc-opts'] = {'grpc-service-name': svc}
                    elif net == 'h2':
                        h2 = {'path': str(cfg.get('path') or '/')}
                        if cfg.get('host'):
                            h2['host'] = [h.strip() for h in str(cfg['host']).split(',') if h.strip()]
                        proxy['h2-opts'] = h2
                    elif net == 'httpupgrade':
                        hu = {'path': str(cfg.get('path') or '/')}
                        if cfg.get('host'):
                            hu['host'] = str(cfg['host']).strip()
                        proxy['httpupgrade-opts'] = hu
                    elif net == 'xhttp':
                        xh = {'path': str(cfg.get('path') or q_params.get('path') or '/')}
                        hv = str(cfg.get('host') or q_params.get('host') or '').strip()
                        if hv:
                            xh['host'] = hv
                        mv = str(cfg.get('mode') or q_params.get('mode') or '').strip()
                        if mv:
                            xh['mode'] = mv
                        ev = cfg.get('extra') if cfg.get('extra') is not None else q_params.get('extra')
                        if ev:
                            if isinstance(ev, dict):
                                xh['extra'] = ev
                            else:
                                extra_obj, ev_repaired = _repair_plus_spaced_json(str(ev))
                                if extra_obj is not None:
                                    xh['extra'] = extra_obj
                                    if ev_repaired:
                                        raw_link_dirty = True
                        proxy['xhttp-opts'] = xh

        # ---------------- VLESS / Trojan ----------------
        elif proto in ('vless', 'trojan'):
            user_part, host_port, query_str = _split_authority(main_part)
            server, port = split_host_port(host_port)
            cred = urllib.parse.unquote(user_part).strip()
            if not cred:
                return None, "缺少UUID" if proto == 'vless' else "缺少密码"
            params = _parse_share_query(query_str)
            # 兼容 Reality 公钥/短 ID 的常见别名。
            params = _normalize_reality_query_params(params)
            sec = str(params.get('security', '')).lower()
            parse_warnings = []
            has_explicit_type = bool(str(params.get('type') or '').strip())
            transport_hints = [key for key in ('mode', 'path', 'extra') if str(params.get(key) or '').strip()]
            if not has_explicit_type and transport_hints:
                parse_warnings.append(
                    "包含 " + "/".join(transport_hints)
                    + " 传输参数，但缺少 type；为避免误判，仍按默认 TCP 解析，未自动推断 XHTTP。"
                )
            extra_value = str(params.get('extra') or '').strip()
            repaired_extra_obj = None
            if extra_value:
                repaired_extra_obj, extra_repaired = _repair_plus_spaced_json(extra_value)
                if repaired_extra_obj is not None:
                    if extra_repaired:
                        raw_link_dirty = True
                else:
                    extra_status, extra_detail = _classify_extra_json(extra_value)
                    if extra_status != 'valid':
                        parse_warnings.append(
                            f"extra 参数诊断：{extra_detail}；已保留原始链接，但未将 extra 写入节点配置。"
                        )
            if sec == 'reality' and not params.get('pbk'):
                # 不把所有缺少公钥的情况都归因为水印：仅在 extra 明显是未闭合 JSON 时提示疑似截断。
                extra_value = str(params.get('extra') or '').strip()
                if extra_value.startswith('{'):
                    try:
                        json.loads(extra_value)
                        extra_incomplete = False
                    except (TypeError, ValueError):
                        extra_incomplete = True
                else:
                    extra_incomplete = False
                if extra_incomplete:
                    return None, "Reality缺少必填公钥(pbk/publicKey)，且extra参数JSON未闭合，链接可能被截断"
                return None, "Reality缺少必填公钥(pbk/publicKey/public-key)，原始链接中未找到可用公钥参数"
            insecure = default_insecure
            if 'allowInsecure' in params or 'insecure' in params:
                insecure = str(params.get('allowInsecure') or params.get('insecure')).lower() in ('1', 'true')
            proxy = {'type': proto, 'server': server, 'port': port,
                     'udp': str(params.get('udp', 'true')).lower() in ('1', 'true', 'yes'),
                     'skip-cert-verify': insecure}
            if proto == 'vless':
                proxy['uuid'] = cred
                if params.get('flow'):
                    proxy['flow'] = params['flow']
                enc = params.get('encryption', '').strip()
                if enc and enc.lower() != 'none':
                    proxy['encryption'] = enc
            else:
                proxy['password'] = cred
            if proto == 'trojan' or sec in ('tls', 'reality'):
                _apply_share_tls_params(proxy, params, proto, sec)
            if params.get('packetEncoding'):
                proxy['packet-encoding'] = params['packetEncoding']

            net, net_cleaned = _clean_net_name(params.get('type', 'tcp'))
            raw_link_dirty = raw_link_dirty or net_cleaned
            if net in ('tcp', 'raw') and str(params.get('headerType') or '').strip().lower() == 'http':
                # VLESS TCP HTTP 伪装在内部统一映射为 Mihomo 的 network=http/http-opts。
                paths = [x.strip() for x in str(params.get('path') or '/').split(',') if x.strip()] or ['/']
                hosts = [x.strip() for x in str(params.get('host') or '').split(',') if x.strip()]
                http_opts = {'path': paths}
                if hosts:
                    http_opts['headers'] = {'Host': hosts}
                proxy['network'] = 'http'
                proxy['http-opts'] = http_opts
            elif net and net not in ('tcp', 'raw'):
                if net in ('kcp', 'mkcp'):
                    proxy['network'] = 'mkcp'
                    mk = {}
                    ht = str(params.get('headerType') or '').strip()
                    if ht and ht.lower() != 'none':
                        mk['header-type'] = ht
                    if params.get('seed'):
                        mk['seed'] = params['seed']
                    if mk:
                        proxy['mkcp-opts'] = mk
                else:
                    proxy['network'] = net
                    if net == 'ws':
                        proxy['ws-opts'] = _ws_opts(params.get('path') or '/', params.get('host', ''), params)
                    elif net == 'grpc':
                        if params.get('serviceName'):
                            proxy['grpc-opts'] = {'grpc-service-name': params['serviceName']}
                    elif net == 'h2':
                        h2 = {'path': params.get('path') or '/'}
                        if params.get('host'):
                            h2['host'] = [h.strip() for h in params['host'].split(',') if h.strip()]
                        proxy['h2-opts'] = h2
                    elif net == 'httpupgrade':
                        hu = {'path': params.get('path') or '/'}
                        if params.get('host'):
                            hu['host'] = params['host']
                        proxy['httpupgrade-opts'] = hu
                    elif net == 'xhttp':
                        xh = {'path': params.get('path') or '/'}
                        if params.get('host'):
                            xh['host'] = params['host']
                        if params.get('mode'):
                            xh['mode'] = params['mode']
                        if repaired_extra_obj is not None:
                            xh['extra'] = repaired_extra_obj
                        proxy['xhttp-opts'] = xh

                    elif net == 'xdrive':
                        if proto != 'vless':
                            return None, "XDRIVE 传输仅支持 VLESS 协议"
                        xd = _build_xdrive_opts(params)
                        if not isinstance(xd, dict) or not xd:
                            return None, "XDRIVE 缺少 xdriveSettings 参数"
                        proxy['xdrive-opts'] = xd
                        # Xray 明确禁止 XDRIVE 搭配 VLESS flow。
                        proxy.pop('flow', None)
                        if params.get('stream_address'):
                            proxy['stream_address'] = str(params['stream_address']).strip()
                        if params.get('stream_port'):
                            try:
                                proxy['stream_port'] = int(params['stream_port'])
                            except (TypeError, ValueError):
                                pass

        # ---------------- Shadowsocks ----------------
        elif proto == 'ss':
            body_part, query_str = (main_part.split('?', 1) + [''])[:2]
            if _looks_like_mislabeled_vless(body_part, query_str):
                fixed = 'vless://' + main_part
                if remarks:
                    fixed += '#' + urllib.parse.quote(remarks, safe='')
                node, err = parse_share_link_to_mihomo(fixed, default_insecure=default_insecure)
                if node:
                    node['scheme_fixed'] = 'ss→vless'
                    return node, ""
                return None, f"疑似 VLESS 错标为 ss，按 VLESS 重解析仍失败: {err}"
            params = _parse_share_query(query_str)
            if '@' in body_part:
                cred_part, host_port = body_part.rsplit('@', 1)
                server, port = split_host_port(host_port)
                cred = urllib.parse.unquote(cred_part)
                if ':' not in cred:
                    strict = base64_decode_strict(cred)
                    # 某些聚合源会把完整 ss:// 分享链接再次 Base64 编码后，
                    # 错误地放进外层 ss:// 的 userinfo。识别后递归解析内层链接，
                    # 避免把内层协议头 "ss" 当成加密算法。
                    if strict.lower().startswith('ss://'):
                        # 这类源只把 method:password 的 Base64 部分二次编码，
                        # 服务器地址仍在外层 @host:port，需拼回内层 SIP002 URI。
                        nested_link = strict
                        if '@' not in nested_link.split('://', 1)[1]:
                            nested_link = nested_link.rstrip('@') + '@' + host_port
                        nested_node, nested_err = parse_share_link_to_mihomo(
                            nested_link, default_insecure=default_insecure
                        )
                        if nested_node:
                            if remarks:
                                nested_node['name'] = remarks
                            nested_node['raw_link'] = ''
                            return nested_node, ""
                        return None, f"SS嵌套分享链接解析失败: {nested_err}"
                    if ':' not in strict:
                        return None, "SS凭证Base64损坏或不是 method:password"
                    cred = strict
            else:
                raw_body = urllib.parse.unquote(body_part)
                decoded = base64_decode_strict(raw_body) or base64_decode(raw_body)
                if '@' not in decoded and raw_body.endswith('/'):
                    # 兼容旧式 ss://BASE64/ 末尾分隔符；仅当原串解码失败时去掉一个斜杠。
                    raw_body = raw_body[:-1]
                    decoded = base64_decode_strict(raw_body) or base64_decode(raw_body)
                if '@' not in decoded:
                    return None, "SS格式损坏，缺少'@'"
                decoded_main, inner_q = (decoded.split('?', 1) + [''])[:2]
                if inner_q:
                    for k, v in _unquote_query_pairs(inner_q):
                        params.setdefault(k, v)
                cred, host_port = decoded_main.rsplit('@', 1)
                server, port = split_host_port(host_port)
            cipher, password = (cred.split(':', 1) + [''])[:2]
            # cipher 是标识符，可清理首尾空白；password 是不透明凭证，必须原样保留。
            # 分享链接中经 URL/Base64 编码的前后空格也属于密码内容。
            cipher = cipher.strip()
            if not (cipher and password):
                return None, "缺少加密方式或密码"
            cipher_key = cipher.lower()
            if cipher_key not in _SS_CIPHERS and cipher_key != 'chacha20-poly1305':
                return None, f"加密方式非法({cipher!r})，链接可能已损坏"
            # V2Ray/Xray 将 chacha20-poly1305 作为 chacha20-ietf-poly1305 的兼容名称。
            # 统一输出为通用内核更常见的标准名称，避免只通过白名单却在后续内核阶段失败。
            if cipher_key == 'chacha20-poly1305':
                cipher = 'chacha20-ietf-poly1305'
            if _CTRL_CHAR_RE.search(password):
                return None, "密码含控制字符，链接可能已损坏"
            proxy = {'type': 'ss', 'server': server, 'port': port,
                     'cipher': cipher, 'password': password, 'udp': True}
            if params.get('plugin'):
                parts = params['plugin'].split(';')
                proxy['plugin'] = parts[0].strip()
                opts = {}
                for kv in parts[1:]:
                    if not kv.strip():
                        continue
                    if '=' in kv:
                        k, v = kv.split('=', 1)
                        k = k.strip()
                        if k:
                            # 参数名可清理空白；参数值必须原样保留，避免破坏合法配置。
                            opts[k] = v
                    else:
                        opts[kv.strip()] = True
                if opts:
                    proxy['plugin-opts'] = opts

        # ---------------- SSR ----------------
        elif proto == 'ssr':
            if '/?' in main_part:
                b64_main, ssr_query = main_part.split('/?', 1)
                ssr_main = base64_decode(b64_main)
            else:
                decoded = base64_decode(main_part)
                ssr_main, ssr_query = (decoded.split('/?', 1) + [''])[:2]
            parts = ssr_main.rsplit(':', 5)
            if len(parts) != 6:
                return None, "SSR参数段不满足6段"
            server, port_s, ssr_proto, cipher, obfs, pwd_b64 = parts
            port = int(port_s) if port_s.strip().isdigit() else 0
            password = base64_decode(pwd_b64)
            if not (server.strip() and valid_port(port) and password):
                return None, "缺少服务器、端口或密码"
            q = {}
            for kv in ssr_query.split('&'):
                if '=' in kv:
                    k, v = kv.split('=', 1)
                    q[urllib.parse.unquote(k)] = urllib.parse.unquote(v)
            if not remarks and q.get('remarks'):
                remarks = base64_decode(q['remarks'])
            server = server.strip()
            if server.startswith('[') and server.endswith(']'):
                server = server[1:-1].strip()
            proxy = {'type': 'ssr', 'server': server, 'port': port,
                     'cipher': cipher.strip(), 'password': password,
                     'protocol': ssr_proto.strip(), 'obfs': obfs.strip(), 'udp': True}
            if q.get('obfsparam'):
                v = base64_decode(q['obfsparam'])
                if v:
                    proxy['obfs-param'] = v
            if q.get('protoparam'):
                v = base64_decode(q['protoparam'])
                if v:
                    proxy['protocol-param'] = v

        # ---------------- TUIC ----------------
        elif proto == 'tuic':
            user_part, host_port, query_str = _split_authority(main_part)
            server, port = split_host_port(host_port)
            user_dec = urllib.parse.unquote(user_part)
            params = _parse_share_query(query_str)
            insecure = default_insecure
            if 'allow_insecure' in params or 'insecure' in params:
                insecure = str(params.get('allow_insecure') or params.get('insecure')).lower() in ('1', 'true')
            proxy = {'type': 'tuic', 'server': server, 'port': port,
                     'congestion-controller': params.get('congestion_control', 'bbr'),
                     'udp-relay-mode': params.get('udp_relay_mode', 'native'),
                     'skip-cert-verify': insecure}
            if ':' in user_dec:
                u, pw = user_dec.split(':', 1)
                proxy['uuid'] = u.strip()
                proxy['password'] = pw
            else:
                proxy['token'] = user_dec.strip()
            if params.get('sni'):
                proxy['sni'] = params['sni']
            if params.get('alpn'):
                proxy['alpn'] = _normalize_alpn_values(params['alpn'])
            if params.get('disable_sni') in ('1', 'true'):
                proxy['disable-sni'] = True

        # ---------------- HTTP / Naive ----------------
        elif proto in ('http', 'naive'):
            raw_main, query_str = (main_part.split('?', 1) + [''])[:2]
            username = password = ''
            if '@' in raw_main:
                cred_part, host_port = raw_main.rsplit('@', 1)
                cred = urllib.parse.unquote(cred_part)
                if ':' in cred:
                    username, password = cred.split(':', 1)
                else:
                    username = cred
            else:
                host_port = raw_main
            server, port = split_host_port(
                host_port, default_port=443 if (source_proto == 'https' or proto == 'naive') else 80
            )
            params = _parse_share_query(query_str)
            proxy = {'type': proto, 'server': server, 'port': port}
            if username:
                proxy['username'] = username
            if password:
                proxy['password'] = password
            if proto == 'http':
                tls_on = source_proto == 'https' or str(params.get('tls', '')).lower() in ('1', 'true')
                if tls_on:
                    proxy['tls'] = True
                sni = params.get('sni') or params.get('peer') or params.get('servername')
                if sni:
                    proxy['sni'] = sni
                insec_keys = ('skip-cert-verify', 'insecure', 'allowInsecure', 'allow_insecure')
                if any(k in params for k in insec_keys):
                    proxy['skip-cert-verify'] = str(
                        params.get('skip-cert-verify') or params.get('insecure')
                        or params.get('allowInsecure') or params.get('allow_insecure') or ''
                    ).lower() in ('1', 'true')
                elif tls_on:
                    proxy['skip-cert-verify'] = default_insecure
            else:
                if quic_mode or str(params.get('quic', '')).lower() in ('1', 'true'):
                    proxy['quic'] = True
                sni = params.get('sni') or params.get('peer') or params.get('servername')
                if sni:
                    proxy['sni'] = sni
                if params.get('quic_congestion_control'):
                    proxy['quic-congestion-control'] = params['quic_congestion_control']

        # ---------------- SOCKS5 ----------------
        elif proto == 'socks5':
            raw_main, query_str = (main_part.split('?', 1) + [''])[:2]
            params = _parse_share_query(query_str)
            username = password = ''
            if '@' in raw_main:
                cred_part, server_part = raw_main.rsplit('@', 1)
                server, port = split_host_port(server_part, default_port=1080)
                cred = urllib.parse.unquote(cred_part)
                if ':' not in cred:
                    dec = base64_decode_strict(cred)
                    if ':' in dec:
                        cred = dec
                if ':' in cred:
                    username, password = cred.split(':', 1)
                else:
                    username = cred
            else:
                dec = base64_decode(raw_main)
                if '@' in dec:
                    cred, server_part = dec.rsplit('@', 1)
                    server, port = split_host_port(server_part, default_port=1080)
                    if ':' in cred:
                        username, password = cred.split(':', 1)
                    else:
                        username = cred
                else:
                    server, port = split_host_port(raw_main or dec, default_port=1080)
            proxy = {'type': 'socks5', 'server': server, 'port': port,
                     'udp': str(params.get('udp', 'true')).lower() in ('1', 'true', 'yes')}
            if username:
                proxy['username'] = username
            if password:
                proxy['password'] = password

        # ---------------- Hysteria2 ----------------
        elif proto == 'hysteria2':
            user_part, host_port, query_str = _split_authority(main_part)
            server, port, multi = split_host_port_multi(host_port)
            password = urllib.parse.unquote(user_part).strip()
            if not password:
                return None, "缺少密码"
            params = _parse_share_query(query_str)
            insecure = default_insecure
            if 'insecure' in params or 'allowInsecure' in params or 'allow_insecure' in params:
                insecure = str(
                    params.get('insecure') or params.get('allowInsecure') or params.get('allow_insecure')
                ).lower() in ('1', 'true')
            proxy = {'type': 'hysteria2', 'server': server, 'port': port,
                     'password': password, 'skip-cert-verify': insecure}
            up_val = params.get('upmbps') or params.get('up')
            down_val = params.get('downmbps') or params.get('down')
            if up_val:
                proxy['up'] = up_val
            if down_val:
                proxy['down'] = down_val
            if multi:
                proxy['ports'] = multi
                raw_link_dirty = True
            if params.get('mport'):
                proxy['ports'] = params['mport']
            sni = params.get('sni') or params.get('peer') or params.get('servername')
            if sni:
                proxy['sni'] = sni
            obfs_val = params.get('obfs')
            if obfs_val and str(obfs_val).strip().lower() != 'none':
                proxy['obfs'] = obfs_val
            if params.get('obfs-password'):
                proxy['obfs-password'] = params['obfs-password']
            if params.get('pinSHA256'):
                # pinSHA256 是证书 SHA-256 固定值，不是 uTLS client fingerprint。
                proxy['x-pcs'] = params['pinSHA256']
            if params.get('alpn'):
                proxy['alpn'] = _normalize_alpn_values(params['alpn'])

        # ---------------- Hysteria v1 ----------------
        elif proto == 'hysteria':
            host_port, query_str = (main_part.split('?', 1) + [''])[:2]
            server, port, multi = split_host_port_multi(host_port)
            params = _parse_share_query(query_str)
            insecure = default_insecure
            if 'insecure' in params or 'allowInsecure' in params or 'allow_insecure' in params:
                insecure = str(
                    params.get('insecure') or params.get('allowInsecure') or params.get('allow_insecure')
                ).lower() in ('1', 'true')
            auth_str = params.get('auth') or params.get('auth_str') or params.get('auth-str') or ''
            up_val = params.get('upmbps') or params.get('up') or '50'
            down_val = params.get('downmbps') or params.get('down') or '50'
            proxy = {'type': 'hysteria', 'server': server, 'port': port,
                     'auth-str': auth_str,
                     'up': up_val, 'down': down_val,
                     'protocol': params.get('protocol', 'udp'), 'skip-cert-verify': insecure}
            if multi:
                proxy['ports'] = multi
                raw_link_dirty = True
            if params.get('mport'):
                proxy['ports'] = params['mport']
            sni = params.get('peer') or params.get('sni') or params.get('servername')
            if sni:
                proxy['sni'] = sni
            obfs_val = params.get('obfsParam') or params.get('obfs')
            if obfs_val and str(obfs_val).strip().lower() != 'none':
                proxy['obfs'] = obfs_val
            if params.get('alpn'):
                proxy['alpn'] = _normalize_alpn_values(params['alpn'])

        # ---------------- WireGuard ----------------
        elif proto == 'wireguard':
            user_part, host_port, query_str = _split_authority(main_part)
            server, port = split_host_port(host_port)
            private_key = urllib.parse.unquote(user_part).strip()
            params = _parse_share_query(query_str, keep_blank_values=True)
            public_key = str(params.get('publickey') or params.get('public-key') or '').strip()
            addresses = [x.strip() for x in str(params.get('address') or params.get('ip') or '').split(',') if x.strip()]
            if not (private_key and public_key and addresses):
                return None, "缺少私钥/公钥/分配IP"
            proxy = {'type': 'wireguard', 'server': server, 'port': port,
                     'private-key': private_key, 'public-key': public_key,
                     'udp': str(params.get('udp', 'true')).lower() in ('1', 'true', 'yes')}
            _set_wireguard_address_fields(proxy, addresses)
            if params.get('presharedkey') or params.get('pre-shared-key'):
                proxy['preshared-key'] = params.get('presharedkey') or params.get('pre-shared-key')
            if params.get('reserved'):
                try:
                    reserved_text = str(params['reserved']).strip()
                    # 兼容 reserved=1,2,3 与 URL 编码后的 JSON 数组 [1,2,3]。
                    if reserved_text.startswith('[') and reserved_text.endswith(']'):
                        reserved_text = reserved_text[1:-1]
                    reserved = [int(x.strip()) for x in reserved_text.split(',') if x.strip()]
                    if len(reserved) != 3 or any(x < 0 or x > 255 for x in reserved):
                        return None, "WireGuard reserved 字段格式错误"
                    proxy['reserved'] = reserved
                except (TypeError, ValueError):
                    return None, "WireGuard reserved 解析失败"
            if params.get('mtu'):
                try:
                    proxy['mtu'] = int(params['mtu'])
                except (TypeError, ValueError):
                    return None, "WireGuard MTU 解析失败"
            proxy['remote-dns-resolve'] = True
            if params.get('dns'):
                dns_list = [x.strip() for x in str(params['dns']).split(',') if x.strip()]
                if dns_list:
                    proxy['dns'] = dns_list
            if 'dns' not in proxy:
                proxy['dns'] = ['1.1.1.1', '2606:4700:4700::1111'] if proxy.get('ipv6') else ['1.1.1.1', '8.8.8.8']

        # ---------------- Mieru ----------------
        elif proto == 'mieru':
            # mierus://user:pass@host?profile=default&port=34567&protocol=TCP&multiplexing=...
            raw_main, query_str = (main_part.split('?', 1) + [''])[:2]
            username = password = ''
            if '@' in raw_main:
                cred_part, host_part = raw_main.rsplit('@', 1)
                cred = urllib.parse.unquote(cred_part)
                if ':' in cred:
                    username, password = cred.split(':', 1)
                else:
                    username = cred
            else:
                host_part = raw_main
            pairs = _unquote_query_pairs(query_str, keep_blank_values=True)
            params = {k.lower(): v for k, v in pairs}
            q_ports = [v.strip() for k, v in pairs if k.lower() == 'port' and v.strip()]
            q_trans = [v.strip().upper() for k, v in pairs
                       if k.lower() in ('protocol', 'transport') and v.strip()]
            server, auth_port = split_host_port(host_part, require_port=False)

            # 官方 mierus 分享格式允许重复 port/protocol，必须按位置一一配对。
            # Mihomo 单节点字段只表达一个绑定，因此完整列表放入 x-port-bindings，
            # 首个绑定仍映射到兼容字段 port/transport，避免导入时静默丢弃其余绑定。
            bindings = []
            if q_ports:
                if q_trans and len(q_trans) != len(q_ports):
                    return None, (
                        f"Mieru port/protocol 数量不匹配"
                        f"(port={len(q_ports)}, protocol={len(q_trans)})"
                    )
                for i, cand in enumerate(q_ports):
                    protocol = q_trans[i] if q_trans else str(params.get('transport', 'TCP')).upper()
                    if protocol not in ('TCP', 'UDP'):
                        return None, f"Mieru transport 非法({protocol})"
                    if re.fullmatch(r'\d{1,5}', cand):
                        binding_port = int(cand)
                        if not valid_port(binding_port):
                            return None, f"Mieru 端口非法({cand})"
                        bindings.append({'protocol': protocol, 'port': binding_port})
                    elif re.fullmatch(r'\d{1,5}-\d{1,5}', cand):
                        a, b = (int(x) for x in cand.split('-'))
                        if not (1 <= a <= b <= 65535):
                            return None, f"Mieru 端口范围非法({cand})"
                        bindings.append({'protocol': protocol, 'portRange': cand})
                    else:
                        return None, f"Mieru 端口非法({cand})"
            elif auth_port:
                if not valid_port(auth_port):
                    return None, f"Mieru 端口非法({auth_port})"
                if len(q_trans) > 1:
                    return None, f"Mieru port/protocol 数量不匹配(port=1, protocol={len(q_trans)})"
                protocol = q_trans[0] if q_trans else str(params.get('transport', 'TCP')).upper()
                if protocol not in ('TCP', 'UDP'):
                    return None, f"Mieru transport 非法({protocol})"
                bindings.append({'protocol': protocol, 'port': auth_port})
            else:
                return None, "Mieru 缺少端口（authority 与 port 参数均为空）"

            first_binding = bindings[0]
            port = first_binding.get('port') or int(first_binding['portRange'].split('-', 1)[0])
            transport = first_binding['protocol']
            username = username or params.get('username', '')
            password = password or params.get('password', '')
            if not (username and password):
                return None, "Mieru 缺少用户名或密码"
            proxy = {'type': 'mieru', 'server': server, 'port': port,
                     'username': username, 'password': password,
                     'transport': transport, 'udp': True,
                     'x-port-bindings': bindings}
            if 'portRange' in first_binding:
                # Mihomo 的 port 与 port-range 互斥；首端口用于内部兼容，范围完整保留在扩展字段。
                proxy['x-port-range'] = first_binding['portRange']
            if params.get('multiplexing'):
                proxy['multiplexing'] = params['multiplexing'].upper()
            if params.get('handshake-mode'):
                proxy['handshake-mode'] = params['handshake-mode'].upper()
            if params.get('traffic-pattern'):
                proxy['traffic-pattern'] = params['traffic-pattern']
            if params.get('mtu'):
                try:
                    proxy['mtu'] = int(params['mtu'])
                except (TypeError, ValueError):
                    return None, "Mieru MTU 解析失败"

        # ---------------- AnyTLS ----------------
        elif proto == 'anytls':
            user_part, host_port, query_str = _split_authority(main_part)
            server, port = split_host_port(host_port)
            password = urllib.parse.unquote(user_part).strip()
            if not password:
                return None, "缺少密码"
            params = _parse_share_query(query_str)
            insecure = default_insecure
            if 'insecure' in params or 'allowInsecure' in params or 'allow_insecure' in params:
                insecure = str(
                    params.get('insecure') or params.get('allowInsecure') or params.get('allow_insecure')
                ).lower() in ('1', 'true')
            proxy = {'type': 'anytls', 'server': server, 'port': port,
                     'password': password, 'skip-cert-verify': insecure}
            sni = params.get('sni') or params.get('peer') or params.get('servername')
            if sni:
                proxy['sni'] = sni
            if params.get('fp'):
                proxy['client-fingerprint'] = params['fp']
            if params.get('alpn'):
                proxy['alpn'] = _normalize_alpn_values(params['alpn'])

        # ---------------- MASQUE (WARP over MASQUE) ----------------
        elif proto == 'masque':
            # 格式：masque://162.159.198.1:500?publicKey=...&privateKey=...&ip=...#WARP-xxx
            raw_main, query_str = (main_part.split('?', 1) + [''])[:2]
            server, port = split_host_port(raw_main, default_port=443)
            params = _parse_share_query(query_str, keep_blank_values=True)
            
            priv_key = params.get('privateKey') or params.get('private-key') or ''
            pub_key = params.get('publicKey') or params.get('public-key') or ''
            if not priv_key or not pub_key:
                return None, "MASQUE 缺少必要参数(privateKey 或 publicKey)"

            proxy = {
                'type': 'masque',
                'server': server,
                'port': port,
                'private-key': priv_key,
                'public-key': pub_key,
                'ip': params.get('ip', '172.16.0.2'),
                'udp': str(params.get('udp', '1')).lower() not in ('0', 'false', 'no'),
                'remote-dns-resolve': True
            }
            if params.get('ipv6'):
                proxy['ipv6'] = params['ipv6']
            # 自动为 WARP 节点补齐官方 SNI，否则服务端 TLS 握手会被直接拒绝
            sni = params.get('sni') or ''
            if not sni and ('162.159.' in server or '2606:4700:' in server or 'warp' in main_part.lower()):
                sni = 'zt-masque.cloudflareclient.com'
            if sni:
                proxy['sni'] = sni
            if params.get('mtu'):
                try:
                    proxy['mtu'] = int(params['mtu'])
                except (TypeError, ValueError):
                    pass
            if params.get('dns'):
                proxy['dns'] = [x.strip() for x in params['dns'].split(',') if x.strip()]
            insec_keys = ('skip-cert-verify', 'insecure', 'allowInsecure', 'allow_insecure')
            if any(k in params for k in insec_keys):
                proxy['skip-cert-verify'] = str(
                    params.get('skip-cert-verify') or params.get('insecure')
                    or params.get('allowInsecure') or params.get('allow_insecure') or ''
                ).lower() in ('1', 'true')
            if params.get('alpn'):
                proxy['alpn'] = _normalize_alpn_values(params['alpn'])
            if params.get('pcs'):
                proxy['x-pcs'] = params['pcs']
            if params.get('vcn'):
                proxy['x-vcn'] = params['vcn']
        
        if not proxy:
            return None, "未知不支持协议"
        proxy, field_errors = coerce_proxy_fields(proxy)
        required_errors, _ = _split_proxy_field_errors(field_errors)
        if required_errors:
            return None, f"字段校验失败: {';'.join(field_errors)}"
        remarks = remarks or f"{proxy['server']}:{proxy['port']}"
        return {
            'type': proto, 'name': remarks,
            'server': str(proxy['server']), 'port': int(proxy['port']),
            'delay': None, 'speed': None, 'ai': '', 'err_tip': '',
            'delay_err': '', 'speed_err': '', 'ai_err': '',
            'raw_link': '' if raw_link_dirty else link,
            'proxy_dict': proxy,
            **({'_parse_warnings': parse_warnings} if proto == 'vless' and parse_warnings else {}),
        }, ""
    except ValueError as exc:
        return None, f"地址/端口解析失败: {exc}"
    except Exception as exc:
        return None, f"解析异常: {exc}"


def _to_json_compatible(v, _seen=None):
    """把 YAML 解析出的 date/datetime 与非有限浮点转为 JSON 兼容值，并防御循环引用。"""
    if isinstance(v, (datetime.datetime, datetime.date, datetime.time)):
        return v.isoformat()
    if isinstance(v, float) and not math.isfinite(v):
        return None
    if isinstance(v, dict):
        if _seen is None:
            _seen = set()
        vid = id(v)
        if vid in _seen:
            return None
        _seen.add(vid)
        try:
            return {(str(k) if not isinstance(k, str) else k): _to_json_compatible(x, _seen) for k, x in v.items()}
        finally:
            _seen.discard(vid)
    if isinstance(v, (list, tuple)):
        if _seen is None:
            _seen = set()
        vid = id(v)
        if vid in _seen:
            return None
        _seen.add(vid)
        try:
            return [_to_json_compatible(x, _seen) for x in v]
        finally:
            _seen.discard(vid)
    return v




def normalize_yaml_proxy(p: dict) -> dict:
    clean = {}
    for k, v in p.items():
        if v is None:
            continue
        clean[k] = _to_json_compatible(v)
    t = str(clean.get('type', '')).lower()
    if t == 'https':
        # Mihomo/Clash 没有独立的 https 类型，统一为 http + TLS。
        t = 'http'
        clean['tls'] = True
    if t == 'socks':
        t = 'socks5'
    clean['type'] = t
    if t == 'wireguard' and clean.get('pre-shared-key') is not None:
        # Mihomo 存在两种预共享密钥字段写法，统一为内部使用的 preshared-key。
        if not clean.get('preshared-key'):
            clean['preshared-key'] = clean['pre-shared-key']
        clean.pop('pre-shared-key', None)
    if t == 'ss' and str(clean.get('cipher', '')).strip().lower() == 'chacha20-poly1305':
        clean['cipher'] = 'chacha20-ietf-poly1305'

    net = str(clean.get('network', '')).lower()
    if net in ('raw', 'none'):
        clean['network'] = 'tcp'
    elif net == 'kcp':
        clean['network'] = 'mkcp'
        if 'kcp-opts' in clean and 'mkcp-opts' not in clean:
            clean['mkcp-opts'] = clean.pop('kcp-opts')

    if 'alpn' in clean:
        alpn = clean['alpn']
        if isinstance(alpn, list):
            alpn_clean = [str(x).strip() for x in alpn if str(x).strip()]
            if alpn_clean:
                clean['alpn'] = alpn_clean
            else:
                clean.pop('alpn', None)
        elif not str(alpn).strip():
            clean.pop('alpn', None)
    return clean


def _prepare_mieru_yaml_proxy(proxy: dict) -> dict:
    """将 Mieru 的 port-range-only YAML 规整为内部首端口与完整范围字段。"""
    clean = dict(proxy)
    raw_range = clean.get('port-range')
    if raw_range not in (None, ''):
        if clean.get('port') not in (None, ''):
            raise ValueError('Mieru 的 port 与 port-range 不能同时填写')
        port_range = str(raw_range).strip()
        match = re.fullmatch(r'(\d{1,5})-(\d{1,5})', port_range)
        if not match:
            raise ValueError(f'Mieru port-range 格式错误({port_range})')
        first, last = (int(value) for value in match.groups())
        if not (1 <= first <= last <= 65535):
            raise ValueError(f'Mieru port-range 范围非法({port_range})')
        transport = str(clean.get('transport') or 'TCP').strip().upper()
        if transport not in ('TCP', 'UDP'):
            raise ValueError(f'Mieru transport 非法({transport})')
        clean.pop('port-range', None)
        clean['port'] = first
        clean['transport'] = transport
        clean['x-port-range'] = port_range
        clean['x-port-bindings'] = [{
            'protocol': transport,
            'portRange': port_range,
        }]
    return clean


def extract_proxies_lenient(raw_text: str):
    """当完整 YAML 因个别行乱码粘连报错时，逐块提取 proxies 里的合法节点"""
    m = re.search(r'(?m)^proxies:\s*$', raw_text)
    if not m:
        return []
    after = raw_text[m.end():]
    end_m = re.search(r'(?m)^[A-Za-z0-9_-]+:\s*', after)
    proxies_block = after[:end_m.start()] if end_m else after

    wrapped = 'proxies:\n' + proxies_block
    try:
        _yaml_precheck(wrapped)
        parsed = yaml.load(wrapped, Loader=_YAML_CLOADER)
        if isinstance(parsed, dict) and isinstance(parsed.get('proxies'), list):
            return parsed['proxies']
    except Exception:
        # 仅在原始块解析失败时才尝试修复行间粘连，避免误伤名称中含
        # 两个空格和 "type:" 等字样的合法 YAML。
        proxies_block = re.sub(
            r'(\S)[ \t]{2,}(network:|port:|server:|type:|uuid:|password:|proxies:)',
            r'\1\n  \2',
            proxies_block,
        )
        try:
            wrapped = 'proxies:\n' + proxies_block
            _yaml_precheck(wrapped)
            parsed = yaml.load(wrapped, Loader=_YAML_CLOADER)
            if isinstance(parsed, dict) and isinstance(parsed.get('proxies'), list):
                return parsed['proxies']
        except Exception:
            pass

    # 按最外层列表项的缩进切块，保留原始缩进再重新包进 proxies:，
    # 既兼容常见两空格缩进，也不会把节点内部更深缩进的列表项误当成分隔点。
    starts = list(re.finditer(r'(?m)^([ \t]*)-[ \t]+', proxies_block))
    if starts:
        base_indent = starts[0].group(1)
        starts = [s for s in starts if s.group(1) == base_indent]
    result = []
    for i, match in enumerate(starts):
        end = starts[i + 1].start() if i + 1 < len(starts) else len(proxies_block)
        chunk = proxies_block[match.start():end].rstrip()
        if not chunk:
            continue
        try:
            wrapped = 'proxies:\n' + chunk
            _yaml_precheck(wrapped)
            obj = yaml.load(wrapped, Loader=_YAML_CLOADER)
        except Exception:
            continue
        if isinstance(obj, dict) and isinstance(obj.get('proxies'), list):
            for item in obj['proxies']:
                if isinstance(item, dict):
                    result.append(item)
    return result


_YAML_MAX_DEPTH = 100
_YAML_MAX_ALIASES = 5000
_YAML_DEEP_FLOW_RE = re.compile(r'[\[{]{100,}')
_YAML_ALIAS_RE = re.compile(r'(?<![A-Za-z0-9_])[*][A-Za-z0-9_-]+')


def _yaml_precheck(raw_text: str):
    """在交给 C 解析器前做廉价预检，拦截别名炸弹与极端深嵌套。"""
    if not raw_text:
        return
    if _YAML_DEEP_FLOW_RE.search(raw_text):
        raise yaml.YAMLError("YAML 嵌套层级超过安全上限")
    count = 0
    for _ in _YAML_ALIAS_RE.finditer(raw_text):
        count += 1
        if count > _YAML_MAX_ALIASES:
            raise yaml.YAMLError("YAML 别名数量超过安全上限")


class _LimitedSafeLoader(_YAML_CLOADER):
    """安全加载器 + 别名/嵌套上限，拦截 YAML 别名炸弹和极端深嵌套。"""

    def __init__(self, stream):
        super().__init__(stream)
        self._alias_count = 0
        self._node_depth = 0

    def compose_node(self, parent, index):
        if self.check_event(yaml.events.AliasEvent):
            self._alias_count += 1
            if self._alias_count > _YAML_MAX_ALIASES:
                raise yaml.YAMLError("YAML 别名数量超过安全上限")
        self._node_depth += 1
        try:
            if self._node_depth > _YAML_MAX_DEPTH:
                raise yaml.YAMLError("YAML 嵌套层级超过安全上限")
            return super().compose_node(parent, index)
        finally:
            self._node_depth -= 1


def _load_yaml_document(raw_text: str):
    """使用 PyYAML C 安全加载器；未编译 C 扩展时回退到纯 Python 安全加载器。"""
    _yaml_precheck(raw_text)
    return yaml.load(raw_text, Loader=_LimitedSafeLoader)


def parse_clash_yaml_data(raw_text: str):
    """返回 (static_nodes_list, provider_items_list)，并记录 YAML 导入审计数据。"""
    data = None
    yaml_error = ''
    try:
        data = _load_yaml_document(raw_text)
    except Exception as exc:
        yaml_error = str(exc).splitlines()[0][:180]

    raw_proxies = []
    providers = []
    raw_providers = (
        data.get('proxy-providers')
        if isinstance(data, dict) and isinstance(data.get('proxy-providers'), dict)
        else {}
    )
    if isinstance(data, dict) and isinstance(data.get('proxies'), list):
        raw_proxies = data['proxies']
    elif not isinstance(data, dict) and _CLASH_TOP_KEY_RE.search(raw_text):
        raw_proxies = extract_proxies_lenient(raw_text)

    has_chain = (
        any(isinstance(p, dict) and str(p.get('dialer-proxy') or '').strip() for p in raw_proxies)
        or any(
            isinstance(pcfg, dict) and isinstance(pcfg.get('override'), dict)
            and str(pcfg['override'].get('dialer-proxy') or '').strip()
            for pcfg in raw_providers.values()
        )
    )
    import_scope = f"imp_{time.time_ns()}_{id(raw_proxies)}" if has_chain else ""

    for pname, pcfg in raw_providers.items():
        if isinstance(pcfg, dict) and pcfg.get('url'):
            ov = pcfg.get('override') or {}
            if not isinstance(ov, dict):
                ov = {}
            providers.append({
                'name': str(pname),
                'url': str(pcfg['url']).strip(),
                'prefix': str(ov.get('additional-prefix', '')),
                'suffix': str(ov.get('additional-suffix', '')),
                'dialer_proxy': str(ov.get('dialer-proxy') or '').strip(),
                'exclude': str(pcfg.get('exclude-filter', '')),
                'parent_scope': import_scope,
            })

    xhttp_metadata, custom_metadata, wireguard_metadata = _extract_yaml_proxy_metadata(raw_text)
    nodes = []
    invalid = 0
    protocol_counts = {}
    for proxy_index, p in enumerate(raw_proxies):
        if not isinstance(p, dict):
            invalid += 1
            continue
        proto = str(p.get('type') or 'unknown').lower()
        protocol_counts[proto] = protocol_counts.get(proto, 0) + 1
        if not (p.get('type') and p.get('server')):
            invalid += 1
            continue
        p_copy = normalize_yaml_proxy(p)
        if proto == 'mieru':
            try:
                p_copy = _prepare_mieru_yaml_proxy(p_copy)
            except ValueError:
                invalid += 1
                continue
        try:
            port = int(p_copy.get('port'))
        except Exception:
            invalid += 1
            continue
        if not valid_port(port):
            invalid += 1
            continue
        if proxy_index in xhttp_metadata:
            _restore_xhttp_yaml_metadata(p_copy, xhttp_metadata[proxy_index])
        if proxy_index in wireguard_metadata:
            _restore_wireguard_yaml_metadata(p_copy, wireguard_metadata[proxy_index])
        if proxy_index in custom_metadata:
            _restore_custom_yaml_metadata(p_copy, custom_metadata[proxy_index])
        p_copy, field_errors = coerce_proxy_fields(p_copy)
        if import_scope:
            p_copy['x-import-id'] = import_scope
        required_errors, _ = _split_proxy_field_errors(field_errors)
        if required_errors:
            invalid += 1
            continue
        port = int(p_copy['port'])
        nodes.append({
            'type': p_copy['type'],
            'name': str(p_copy.get('name') or f"{p_copy['server']}:{port}"),
            'server': str(p_copy['server']),
            'port': port,
            'delay': None,
            'speed': None,
            'ai': '',
            'err_tip': '',
            'delay_err': '',
            'speed_err': '',
            'ai_err': '',
            'raw_link': '',
            'proxy_dict': p_copy,
        })
    stats = {
        'format': 'Clash YAML', 'raw_records': len(raw_proxies),
        'parsed': len(nodes), 'invalid': invalid, 'providers': len(providers),
        'protocols': protocol_counts, 'yaml_error': yaml_error,
    }
    set_parse_stats(stats)
    return nodes, providers


_BOUNDARY_RE = re.compile(
    r'(?im)(?:^|[\s,;，；])([A-Za-z][A-Za-z0-9+.-]*://)'
    r'|(?<![A-Za-z0-9+.-])((?:vmess|vless|trojan|ssr|ss|hysteria2|hysteria|hy2|tuic|anytls|wireguard'
    r'|naive(?:\+https|\+quic)?|mieru|mierus|masque)://)'
)
# 与 str.isspace() 完全等价（含 \x1c-\x1f），用于快速判断链接主体是否含空白。
_TOKEN_WS_RE = re.compile(r'[\s\x1c-\x1f]')
_TOKEN_LINE_WS_RE = re.compile(r'[\r\n\s]')


def _extract_share_link_tokens(raw_text: str):
    """常规“一行一条”走零正则快路径；粘连/多链接行回退到边界扫描。"""
    for line in raw_text.splitlines():
        s = line.strip().strip('"\'<>，,；;')
        if not s:
            continue
        pos = s.find('://')
        if pos > 0 and s.find('://', pos + 3) < 0:
            scheme = s[:pos]
            if scheme.replace('+', '').replace('-', '').replace('.', '').isalnum():
                hash_pos = s.find('#')
                pre = s[:hash_pos] if hash_pos >= 0 else s
                if _TOKEN_WS_RE.search(pre) is None:
                    yield s
                    continue
        matches = iter(_BOUNDARY_RE.finditer(line))
        current = next(matches, None)
        while current is not None:
            nxt = next(matches, None)
            start = current.start(1) if current.group(1) is not None else current.start(2)
            next_start = (nxt.start(1) if nxt.group(1) is not None else nxt.start(2)) if nxt is not None else len(line)
            segment = line[start:next_start]
            hash_pos = segment.find('#')
            if hash_pos >= 0:
                pre = segment[:hash_pos]
                pre_ws = _TOKEN_LINE_WS_RE.search(pre)
                if pre_ws:
                    segment = pre[:pre_ws.start()]
            else:
                boundary = _TOKEN_LINE_WS_RE.search(segment)
                if boundary:
                    segment = segment[:boundary.start()]
            token = segment.strip().strip('"\'<>，,；;')
            if token:
                yield token
            current = nxt

def _parse_xray_json_nodes(raw_text: str, default_insecure: bool = True):
    """从 Xray JSON 配置中提取 XDRIVE 出站；非 Xray JSON 返回空列表。"""
    text = (raw_text or '').strip()
    if not text.startswith(('{', '[')):
        return []
    try:
        data = _json_loads(text)
    except Exception:
        return []
    outbounds = data.get('outbounds') if isinstance(data, dict) else data
    if not isinstance(outbounds, list):
        return []
    nodes = []
    for ob in outbounds:
        if not isinstance(ob, dict) or str(ob.get('protocol', '')).lower() != 'vless':
            continue
        ss = ob.get('streamSettings') if isinstance(ob.get('streamSettings'), dict) else {}
        if str(ss.get('network', '')).lower() != 'xdrive':
            continue
        try:
            vnext = (ob.get('settings') or {}).get('vnext') or []
            ep = vnext[0] if vnext else {}
            user = (ep.get('users') or [{}])[0]
            server = str(ep.get('address') or '').strip()
            port = int(ep.get('port') or 0)
            uuid = str(user.get('id') or '').strip()
        except (TypeError, ValueError, AttributeError, IndexError):
            continue
        xd = ss.get('xdriveSettings')
        if not (server and uuid and isinstance(xd, dict) and xd):
            continue
        p = {
            'type': 'vless', 'server': server, 'port': port, 'uuid': uuid,
            'udp': True, 'network': 'xdrive', 'skip-cert-verify': default_insecure,
            'xdrive-opts': dict(xd),
        }
        enc = str(user.get('encryption') or '').strip()
        if enc and enc.lower() != 'none':
            p['encryption'] = enc
        if ss.get('address'):
            p['stream_address'] = str(ss['address'])
        if ss.get('port'):
            try:
                p['stream_port'] = int(ss['port'])
            except (TypeError, ValueError):
                pass
        tls_set = ss.get('tlsSettings') if isinstance(ss.get('tlsSettings'), dict) else None
        if tls_set:
            p['tls'] = True
            if tls_set.get('serverName'):
                p['sni'] = str(tls_set['serverName'])
            if tls_set.get('fingerprint'):
                p['client-fingerprint'] = str(tls_set['fingerprint'])
            if tls_set.get('alpn'):
                p['alpn'] = _normalize_alpn_values(tls_set['alpn'])
            if tls_set.get('allowInsecure') is not None:
                p['skip-cert-verify'] = bool(tls_set['allowInsecure'])
        p, field_errors = coerce_proxy_fields(p)
        if _split_proxy_field_errors(field_errors)[0]:
            continue
        name = str(ob.get('tag') or '').strip() or f"{server}:{port}"
        nodes.append({
            'type': 'vless', 'name': name,
            'server': str(p['server']), 'port': int(p['port']),
            'delay': None, 'speed': None, 'ai': '', 'err_tip': '',
            'delay_err': '', 'speed_err': '', 'ai_err': '',
            'raw_link': '', 'proxy_dict': p,
        })
    return nodes


def parse_content_to_nodes(raw_text: str, default_insecure: bool = True, stop_fn=None):
    raw_text = (raw_text or '').lstrip('\ufeff').strip()
    if not raw_text:
        stats = {'format': 'empty', 'raw_records': 0, 'parsed': 0, 'invalid': 0, 'unsupported': 0, 'protocols': {}}
        set_parse_stats(stats)
        return []

    if raw_text[:1] in ('{', '['):
        xray_nodes = _parse_xray_json_nodes(raw_text, default_insecure)
        if xray_nodes:
            set_parse_stats({
                'format': 'Xray JSON', 'raw_records': len(xray_nodes),
                'parsed': len(xray_nodes), 'invalid': 0, 'unsupported': 0,
                'protocols': {'vless': len(xray_nodes)},
            })
            return xray_nodes

    if _CLASH_TOP_KEY_RE.search(raw_text):
        nodes, providers = parse_clash_yaml_data(raw_text)
        if nodes or providers or get_parse_stats().get('yaml_error') or not SHARE_SCHEME_RE.search(raw_text):
            return nodes

    input_lines = sum(1 for line in raw_text.splitlines() if line.strip())
    source_text = raw_text
    decoded = ''
    if not SHARE_SCHEME_RE.search(source_text):
        compact = re.sub(r'\s+', '', source_text)
        if compact and re.fullmatch(r'[A-Za-z0-9_+/=-]+', compact):
            decoded = base64_decode(compact).lstrip('\ufeff')
            if _CLASH_TOP_KEY_RE.search(decoded):
                nodes, _ = parse_clash_yaml_data(decoded)
                return nodes
            if SHARE_SCHEME_RE.search(decoded):
                source_text = decoded

    raw_records = 0
    nodes = []
    protocol_counts = {}
    failed_counts = {}
    unsupported_counts = {}
    failed_samples = []
    failed_sample_counts = {}
    warning_counts = {}
    warning_samples = []
    warning_sample_counts = {}
    sample_limit_per_protocol = 10
    for token in _extract_share_link_tokens(source_text):
        if stop_fn and (raw_records & 0xFF) == 0 and stop_fn():
            raise InterruptedError("解析已取消")
        raw_records += 1
        match = SHARE_SCHEME_RE.match(token)
        if not match:
            continue
        scheme = match.group(1).lower()
        protocol_counts[scheme] = protocol_counts.get(scheme, 0) + 1
        if scheme not in SUPPORTED_SHARE_SCHEMES:
            unsupported_counts[scheme] = unsupported_counts.get(scheme, 0) + 1
            if failed_sample_counts.get(scheme, 0) < sample_limit_per_protocol:
                failed_samples.append({'protocol': scheme, 'reason': '工具暂不支持此协议Scheme', 'link': token})
                failed_sample_counts[scheme] = failed_sample_counts.get(scheme, 0) + 1
            continue
        item, reason = parse_share_link_to_mihomo(token, default_insecure=default_insecure)
        if item:
            item_warnings = item.pop('_parse_warnings', [])
            for warning in item_warnings:
                warning_counts[scheme] = warning_counts.get(scheme, 0) + 1
                if warning_sample_counts.get(scheme, 0) < sample_limit_per_protocol:
                    warning_samples.append({'protocol': scheme, 'reason': warning, 'link': token})
                    warning_sample_counts[scheme] = warning_sample_counts.get(scheme, 0) + 1
            nodes.append(item)
        else:
            failed_counts[scheme] = failed_counts.get(scheme, 0) + 1
            if failed_sample_counts.get(scheme, 0) < sample_limit_per_protocol:
                failed_samples.append({'protocol': scheme, 'reason': reason or '参数不完整', 'link': token})
                failed_sample_counts[scheme] = failed_sample_counts.get(scheme, 0) + 1

    stats = {
        'format': 'Base64' if decoded and source_text == decoded else '分享链接',
        'input_lines': input_lines, 'raw_records': raw_records, 'parsed': len(nodes),
        'unrecognized_lines': max(0, input_lines - raw_records),
        'invalid': sum(failed_counts.values()),
        'unsupported': sum(unsupported_counts.values()),
        'protocols': protocol_counts,
        'failed_protocols': failed_counts,
        'unsupported_protocols': unsupported_counts,
        'failed_samples': failed_samples,
        'warning_protocols': warning_counts,
        'warning_samples': warning_samples,
    }
    set_parse_stats(stats)
    return nodes

def _build_proxy_name_lookup_multi(all_nodes: list) -> tuple[dict, dict]:
    """构建节点名 -> 索引列表映射，用于识别同名歧义。"""
    global_map = {}
    scoped_map = {}
    for idx, node in enumerate(all_nodes or ()):
        if not isinstance(node, dict):
            continue
        p = node.get('proxy_dict') if isinstance(node.get('proxy_dict'), dict) else {}
        scope = str(p.get('x-import-id') or '')
        for cand in (p.get('name'), node.get('name')):
            name = str(cand or '').strip()
            if not name:
                continue
            global_list = global_map.setdefault(name, [])
            if idx not in global_list:
                global_list.append(idx)
            if scope:
                scoped_list = scoped_map.setdefault((scope, name), [])
                if idx not in scoped_list:
                    scoped_list.append(idx)
    return global_map, scoped_map


def _build_proxy_name_lookup(all_nodes: list) -> tuple[dict, dict]:
    """构建节点名 -> 索引映射；同名且配置不同标记为 None（歧义），不再任取第一个。"""
    global_multi, scoped_multi = _build_proxy_name_lookup_multi(all_nodes)

    def signature(idxs):
        if len(idxs) == 1:
            return True
        first = None
        for idx in idxs:
            node = all_nodes[idx] if 0 <= idx < len(all_nodes) else None
            p = node.get('proxy_dict') if isinstance(node, dict) and isinstance(node.get('proxy_dict'), dict) else None
            if not p:
                return False
            current = {k: v for k, v in p.items() if k not in ('name', 'x-import-id')}
            if first is None:
                first = current
            elif current != first:
                return False
        return True

    global_map = {
        name: (idxs[0] if signature(idxs) else None)
        for name, idxs in global_multi.items()
    }
    scoped_map = {
        key: (idxs[0] if signature(idxs) else None)
        for key, idxs in scoped_multi.items()
    }
    return global_map, scoped_map


class _UnsafeIdentity(Exception):
    """配置身份无法可靠判定（前置缺失/歧义/循环等），不应参与自动去重。"""


def _find_dialer_target_index(node: dict, dialer: str, global_map: dict, scoped_map: dict):
    """严格作用域查找：节点带 x-import-id 时只在该作用域内查找，绝不静默跨订阅回退。"""
    p = node.get('proxy_dict') if isinstance(node.get('proxy_dict'), dict) else {}
    scope = str(p.get('x-import-id') or '')
    if scope:
        return scoped_map.get((scope, dialer))
    return global_map.get(dialer)


def _resolve_chain_for_batch(items, all_nodes, lookup=None):
    """解析一批 (idx, node) 的传递 dialer-proxy 依赖。

    返回 (valid_items, dep_indices, dep_map, invalid_items)
    """
    if not any(
        isinstance(n, dict) and isinstance(n.get('proxy_dict'), dict)
        and str(n['proxy_dict'].get('dialer-proxy') or '').strip()
        for _, n in items
    ):
        return list(items), [], {}, []

    if not all_nodes:
        tmp = {idx: node for idx, node in items}
        max_idx = max(tmp.keys(), default=-1)
        all_nodes = [tmp.get(i) for i in range(max_idx + 1)]

    global_map, scoped_map = lookup if lookup is not None else _build_proxy_name_lookup(all_nodes)
    item_idx_set = {idx for idx, _ in items}
    dep_map = {}
    invalid_items = []
    valid_items = []
    dep_order = []
    dep_seen = set()

    def trace_node(cur_idx, visiting):
        if cur_idx in visiting:
            return False, RESULT_CONFIG_INVALID, "dialer-proxy 存在循环依赖"
        node = all_nodes[cur_idx] if 0 <= cur_idx < len(all_nodes) else None
        if not isinstance(node, dict) or not isinstance(node.get('proxy_dict'), dict):
            return False, RESULT_DEP_MISSING, "前置代理配置缺失"
        p = node['proxy_dict']
        dialer = str(p.get('dialer-proxy') or '').strip()
        if not dialer:
            return True, RESULT_OK, ""
        dep_idx = _find_dialer_target_index(node, dialer, global_map, scoped_map)
        if dep_idx is None:
            scope = str(p.get('x-import-id') or '')
            table = scoped_map if scope else global_map
            table_key = (scope, dialer) if scope else dialer
            if table_key in table and table[table_key] is None:
                return False, RESULT_DEP_MISSING, f"前置代理同名且配置不同，存在歧义: {dialer}"
            return False, RESULT_DEP_MISSING, f"找不到前置代理(dialer-proxy): {dialer}"
        if dep_idx == cur_idx:
            return False, RESULT_CONFIG_INVALID, f"dialer-proxy 不能指向自身: {dialer}"
        ok, st, err = trace_node(dep_idx, visiting | {cur_idx})
        if not ok:
            return False, st, err
        dep_map[cur_idx] = dep_idx
        if dep_idx not in dep_seen:
            dep_seen.add(dep_idx)
            dep_order.append(dep_idx)
        return True, RESULT_OK, ""

    for idx, node in items:
        ok, st, err = trace_node(idx, set())
        if ok:
            valid_items.append((idx, node))
        else:
            invalid_items.append((idx, st, err))

    dep_indices = [d for d in dep_order if d not in item_idx_set]
    return valid_items, dep_indices, dep_map, invalid_items

def _explain_share_link_skip(node: dict) -> str:
    p = node.get('proxy_dict') if isinstance(node, dict) and isinstance(node.get('proxy_dict'), dict) else {}
    if str(p.get('dialer-proxy') or '').strip():
        return f"链式代理节点(dialer-proxy: {p['dialer-proxy']})没有标准单节点分享链接格式，请改用 Clash YAML 导出"
    ntype = str(p.get('type') or (node.get('type') if isinstance(node, dict) else '') or '').lower()
    if ntype in ('openvpn', 'ssh', 'snell'):
        return f"{ntype.upper()} 协议没有标准分享链接格式，请改用 Clash YAML 导出"
    return "该节点不支持生成分享链接"

def sanitize_mihomo_proxy(p: dict, name: str, skip_verify: bool = True) -> dict:
    clean = {'name': name}
    for k, v in p.items():
        if k != 'name' and not k.startswith('x-'):
            clean[k] = v
    clean['type'] = str(clean.get('type', '')).lower()
    if 'dialer-proxy' in clean:
        dp = str(clean['dialer-proxy'] or '').strip()
        if dp:
            clean['dialer-proxy'] = dp
        else:
            clean.pop('dialer-proxy', None)
    if clean['type'] == 'socks':
        clean['type'] = 'socks5'
    if clean['type'] == 'https':
        # 与 normalize_yaml_proxy 保持一致，避免导出 Clash YAML 时被内核拒绝。
        clean['type'] = 'http'
        clean['tls'] = True
    # 测试通道中“跳过验证”开关应覆盖节点里显式保存的 False；
    # 导出通道传入 skip_verify=False，保留节点原有字段。
    if skip_verify:
        clean['skip-cert-verify'] = True

    net_low = str(clean.get('network', '')).lower()
    if net_low == 'kcp':
        clean['network'] = 'mkcp'
        if 'kcp-opts' in clean and 'mkcp-opts' not in clean:
            clean['mkcp-opts'] = clean.pop('kcp-opts')

    # Mihomo 将 httpupgrade 表示为 ws + v2ray-http-upgrade: true
    if net_low == 'httpupgrade':
        hu = clean.pop('httpupgrade-opts', None) or {}
        ws_opts = {'path': hu.get('path') or '/', 'v2ray-http-upgrade': True}
        if hu.get('host'):
            ws_opts['headers'] = {'Host': hu['host']}
        clean['network'] = 'ws'
        clean['ws-opts'] = ws_opts

    if str(clean.get('client-fingerprint', '')).strip().lower() not in VALID_UTLS_FPS:
        clean.pop('client-fingerprint', None)

    # Mihomo v1.19.22+ 原生支持 xhttp：保留参数并将 Xray extra 字段规整为 Mihomo 格式
    if str(clean.get('network', '')).lower() == 'xhttp' and isinstance(clean.get('xhttp-opts'), dict):
        clean['xhttp-opts'] = _to_mihomo_xhttp_opts(clean['xhttp-opts'])
        # 原始 JSON 类型通过本程序的 YAML 行注释元数据保存，不写入 Mihomo 配置字段。
        clean['xhttp-opts'].pop('x-extra-types', None)

    # Mieru 的 port 与 port-range 互斥；内部用 x-port-range 保存完整范围，
    # 导出 Clash YAML 时必须恢复成原生 port-range，而不是退化为首端口。
    if clean.get('type') == 'mieru':
        port_range = p.get('x-port-range') or p.get('port-range')
        if port_range:
            clean.pop('port', None)
            clean['port-range'] = str(port_range)

    # 清理有混淆类型却缺少混淆密码的残缺 Hysteria2 节点，避免内核直接报错退出
    if clean.get('type') == 'hysteria2' and clean.get('obfs') and not clean.get('obfs-password'):
        clean.pop('obfs', None)
    if clean.get('type') == 'wireguard':
        # Mihomo 文档存在 pre-shared-key / preshared-key 两种写法，统一为内部字段。
        if clean.get('pre-shared-key') is not None:
            if not clean.get('preshared-key'):
                clean['preshared-key'] = clean['pre-shared-key']
            clean.pop('pre-shared-key', None)
        if 'remote-dns-resolve' not in clean:
            clean['remote-dns-resolve'] = True
        if not clean.get('dns'):
            has_v4 = bool(clean.get('ip'))
            has_v6 = bool(clean.get('ipv6'))
            if has_v6 and not has_v4:
                clean['dns'] = ['2606:4700:4700::1111', '2001:4860:4860::8888']
            elif has_v4 and has_v6:
                clean['dns'] = ['1.1.1.1', '2606:4700:4700::1111']
            else:
                clean['dns'] = ['1.1.1.1', '8.8.8.8']

    # Shadowsocks 的 obfs 系列插件：把 SIP002 的 obfs-local/simple-obfs 统一成 Mihomo 的 obfs + mode/host
    if clean.get('type') == 'ss':
        plugin_name = str(clean.get('plugin') or '').strip().lower()
        if plugin_name in ('obfs', 'obfs-local', 'simple-obfs'):
            opts = clean.get('plugin-opts') if isinstance(clean.get('plugin-opts'), dict) else {}
            mode = opts.get('mode') or opts.get('obfs') or ''
            host = opts.get('host') or opts.get('obfs-host') or ''
            obfs_opts = {}
            if str(mode).strip():
                obfs_opts['mode'] = str(mode).strip()
            if str(host).strip():
                obfs_opts['host'] = str(host).strip()
            clean['plugin'] = 'obfs'
            clean['plugin-opts'] = obfs_opts

    return clean

def _apply_xray_tls_common_options(tls_settings: dict, proxy: dict,
                                   default_insecure: bool = True,
                                   allow_insecure_field: bool = False,
                                   pinned_cert_fallback=None) -> None:
    """统一映射 Xray TLS 的通用校验、ALPN 和证书字段，保持旧字段优先级。"""
    if allow_insecure_field and (default_insecure or proxy.get('skip-cert-verify', False)):
        tls_settings['allowInsecure'] = True
    if proxy.get('alpn'):
        tls_settings['alpn'] = (
            list(proxy['alpn']) if isinstance(proxy['alpn'], list)
            else [str(proxy['alpn'])]
        )
    pinned_cert = proxy.get('x-pcs') or pinned_cert_fallback
    if pinned_cert:
        tls_settings['pinnedPeerCertSha256'] = pinned_cert
    if proxy.get('x-vcn'):
        tls_settings['verifyPeerCertByName'] = proxy['x-vcn']


def proxy_dict_to_xray_outbound(p: dict, tag: str, default_insecure: bool = True,
                                allow_insecure_field: bool = False, mkcp_legacy: bool = True):
    t = str(p.get('type', '')).lower()
    server = str(p.get('server', ''))
    port = int(p.get('port', 0))

    if t == 'hysteria2':
        obfs = str(p.get('obfs') or '').strip().lower()
        obfs_pwd = str(p.get('obfs-password') or '')
        if obfs and obfs != 'salamander':
            return None
        password = str(p.get('password', ''))
        if not password:
            return None
        tls_set = {'serverName': p.get('sni') or p.get('servername') or server}
        _apply_xray_tls_common_options(
            tls_set, p, default_insecure, allow_insecure_field,
            pinned_cert_fallback=p.get('fingerprint'),
        )
        tls_set.setdefault('alpn', ['h3'])
        stream_cfg = {
            'network': 'hysteria',
            'hysteriaSettings': {
                'version': 2,
                'auth': password,
            },
            'security': 'tls',
            'tlsSettings': tls_set,
        }
        if obfs == 'salamander' and obfs_pwd:
            stream_cfg['finalmask'] = {
                'udp': [{
                    'type': 'salamander',
                    'settings': {'password': obfs_pwd},
                }],
                'quicParams': {'congestion': 'bbr'},
            }
        return {
            'tag': tag,
            'protocol': 'hysteria',
            'settings': {
                'version': 2,
                'address': server,
                'port': port,
            },
            'streamSettings': stream_cfg,
        }

    net = str(p.get('network', 'tcp')).lower()
    if net not in ('', 'tcp', 'raw', 'ws', 'grpc', 'h2', 'http', 'httpupgrade', 'xhttp', 'kcp', 'mkcp', 'xdrive'):
        return None
    if net == 'raw':
        net = 'tcp'
    stream = {'network': 'tcp' if net == 'http' else ('http' if net == 'h2' else ('kcp' if net in ('kcp', 'mkcp') else net))}
    if p.get('tls') or p.get('reality-opts') or t in ('trojan', 'https'):
        fp = str(p.get('client-fingerprint', '')).strip().lower()
        if p.get('reality-opts'):
            r_opts = p['reality-opts']
            stream['security'] = 'reality'
            stream['realitySettings'] = {
                'serverName': p.get('servername') or p.get('sni') or server,
                'fingerprint': fp if fp in VALID_UTLS_FPS else 'chrome',
                'publicKey': r_opts.get('public-key', ''),
                'shortId': r_opts.get('short-id', ''),
                'spiderX': p.get('x-spx', ''),
            }
        else:
            tls_set = {'serverName': p.get('servername') or p.get('sni') or server}
            _apply_xray_tls_common_options(tls_set, p, default_insecure, allow_insecure_field)
            if fp in VALID_UTLS_FPS:
                tls_set['fingerprint'] = fp
            stream['security'] = 'tls'
            stream['tlsSettings'] = tls_set

    if net == 'ws':
        ws = p.get('ws-opts') or {}
        if ws.get('v2ray-http-upgrade'):
            hu_set = {'path': ws.get('path') or '/'}
            host = (ws.get('headers') or {}).get('Host', '')
            if host:
                hu_set['host'] = host
            stream['network'] = 'httpupgrade'
            stream['httpupgradeSettings'] = hu_set
        else:
            ws_set = {'path': ws.get('path') or '/'}
            if ws.get('headers'):
                ws_set['headers'] = ws['headers']
            if ws.get('max-early-data') is not None:
                try:
                    ws_set['maxEarlyData'] = int(ws['max-early-data'])
                except (TypeError, ValueError):
                    pass
            if ws.get('early-data-header-name'):
                ws_set['earlyDataHeaderName'] = ws['early-data-header-name']
            stream['wsSettings'] = ws_set
    elif net == 'grpc':
        grpc = p.get('grpc-opts') or {}
        stream['grpcSettings'] = {'serviceName': grpc.get('grpc-service-name', '')}
    elif net == 'h2':
        h2 = p.get('h2-opts') or {}
        h2_set = {'path': h2.get('path') or '/'}
        if h2.get('host'):
            h2_set['host'] = h2['host']
        stream['httpSettings'] = h2_set
    elif net == 'httpupgrade':
        hu = p.get('httpupgrade-opts') or {}
        hu_set = {'path': hu.get('path') or '/'}
        if hu.get('host'):
            hu_set['host'] = hu['host']
        stream['httpupgradeSettings'] = hu_set
    elif net == 'xhttp':
        xh = p.get('xhttp-opts') or {}
        xh_set = {'path': xh.get('path') or '/'}
        if xh.get('host'):
            xh_set['host'] = xh['host']
        if xh.get('mode'):
            xh_set['mode'] = xh['mode']
        extra = _to_xray_xhttp_extra(xh)
        if extra:
            xh_set['extra'] = extra
        stream['xhttpSettings'] = xh_set
    elif net == 'xdrive':
        xd = p.get('xdrive-opts')
        if not isinstance(xd, dict) or not xd:
            return None
        stream['xdriveSettings'] = dict(xd)
        if p.get('stream_address'):
            stream['address'] = str(p['stream_address'])
        if p.get('stream_port'):
            try:
                stream['port'] = int(p['stream_port'])
            except (TypeError, ValueError):
                pass
    elif net == 'http':
        # Mihomo network=http 在本程序中代表 V2Ray TCP + HTTP header 伪装，
        # 不是 Xray 的 HTTP/2 transport（network=http + httpSettings）。
        ho = p.get('http-opts') or {}
        paths = ho.get('path') or ['/']
        if isinstance(paths, str):
            paths = [paths]
        paths = [str(x) for x in paths if x] or ['/']
        host_h = (ho.get('headers') or {}).get('Host') or []
        if isinstance(host_h, str):
            host_h = [host_h]
        request = {'path': paths}
        if host_h:
            request['headers'] = {'Host': [str(x) for x in host_h]}
        stream['tcpSettings'] = {
            'header': {
                'type': 'http',
                'request': request,
            }
        }
    elif net in ('kcp', 'mkcp'):
        mo = p.get('mkcp-opts') or p.get('kcp-opts') or {}
        ht = str(mo.get('header-type') or 'none').strip()
        seed = str(mo.get('seed') or '').strip()
        kcp_set = {
            'mtu': int(p.get('mtu') or 1350),
            'tti': 50,
            'uplinkCapacity': 12,
            'downlinkCapacity': 100,
        }
        if mkcp_legacy:
            kcp_set['cwndMultiplier'] = 1
            kcp_set['maxSendingWindow'] = 2097152
            stream['kcpSettings'] = kcp_set
            udp_masks = []
            if seed:
                udp_masks.append({'type': 'mkcp-legacy', 'settings': {'value': seed}})
            if ht and ht.lower() != 'none':
                hdr = 'wechat' if ht.lower() == 'wechat-video' else ht
                udp_masks.append({'type': 'mkcp-legacy', 'settings': {'header': hdr}})
            if not udp_masks:
                udp_masks.append({'type': 'mkcp-legacy', 'settings': {}})
            stream['finalmask'] = {'udp': udp_masks}
        else:
            if ht and ht.lower() != 'none':
                kcp_set['header'] = {'type': ht}
            if seed:
                kcp_set['seed'] = seed
            stream['kcpSettings'] = kcp_set

    if t == 'wireguard':
        addresses = _wireguard_addresses(p)
        if not (p.get('private-key') and p.get('public-key') and addresses):
            return None
        peer = {
            'publicKey': p.get('public-key', ''),
            'endpoint': f'{server}:{port}',
            'allowedIPs': ['0.0.0.0/0', '::/0'],
        }
        psk = _wireguard_psk(p)
        if psk:
            peer['preSharedKey'] = psk
        settings = {
            'secretKey': p.get('private-key', ''),
            'address': [x.split('/', 1)[0] for x in addresses],
            'peers': [peer],
        }
        if p.get('reserved'):
            settings['reserved'] = list(p['reserved'])
        if p.get('mtu'):
            settings['mtu'] = int(p['mtu'])
        return {'tag': tag, 'protocol': 'wireguard', 'settings': settings}

    if t == 'vmess':
        return {
            'tag': tag,
            'protocol': 'vmess',
            'settings': {
                'vnext': [{
                    'address': server,
                    'port': port,
                    'users': [{
                        'id': p.get('uuid', ''),
                        'alterId': int(p.get('alterId', 0) or 0),
                        'security': p.get('cipher', 'auto')
                    }]
                }]
            },
            'streamSettings': stream
        }
        
    elif t == 'masque':
        # 1. 基础 settings（不写 targetStrategy，保持默认由隧道内 remoteDNS 解析目标域名）
        masque_settings = {
            'address': server,
            'port': port,
        }
        if p.get('dns'):
            raw_dns = p['dns'] if isinstance(p['dns'], list) else [str(p['dns'])]
            # Xray remoteDNS 只接受 IP；域名或非法项交给内核会直接报错。
            clean_dns = []
            for item in raw_dns:
                try:
                    clean_dns.append(str(ipaddress.ip_address(str(item).strip())))
                except ValueError:
                    continue
            if clean_dns:
                masque_settings['remoteDNS'] = clean_dns
            else:
                masque_settings['remoteDNS'] = ['1.1.1.1', '2606:4700:4700::1111']
        else:
            masque_settings['remoteDNS'] = ['1.1.1.1', '2606:4700:4700::1111']

        # 2. TLS 配置（必须开启 TLS；alpn 默认走 h3，如节点显式配了 h2 则走 HTTP/2）
        alpn_val = p.get('alpn')
        if isinstance(alpn_val, list) and alpn_val:
            alpn_list = [str(x).strip() for x in alpn_val if str(x).strip()]
        elif isinstance(alpn_val, str) and alpn_val.strip():
            alpn_list = [x.strip() for x in alpn_val.split(',') if x.strip()]
        else:
            alpn_list = ['h3']

        tls_settings = {
            'serverName': p.get('sni') or p.get('servername') or 'consumer-masque.cloudflareclient.com',
            'alpn': alpn_list,
        }
        if allow_insecure_field and (default_insecure or p.get('skip-cert-verify', False)):
            tls_settings['allowInsecure'] = True
        if p.get('x-pcs'):
            tls_settings['pinnedPeerCertSha256'] = p['x-pcs']
        if p.get('x-vcn'):
            tls_settings['verifyPeerCertByName'] = p['x-vcn']

        # 3. streamSettings.masqueSettings（按官方规范区分 WARP 与通用认证）
        transport_masque_settings = {}
        if p.get('private-key') and p.get('public-key'):
            # Cloudflare WARP 模式：必须嵌套在 warp 对象内，且 address 为带 CIDR 的数组
            addresses = []
            if p.get('ip'):
                addresses.append(_ensure_cidr(p['ip']))
            if p.get('ipv6'):
                addresses.append(_ensure_cidr(p['ipv6']))
            if not addresses:
                addresses = ['172.16.0.2/32']
            transport_masque_settings['warp'] = {
                'privateKey': p['private-key'],
                'publicKey': p['public-key'],
                'address': addresses,
            }
        else:
            # 通用 RFC 9484 MASQUE 模式（账号密码认证）
            if p.get('username'):
                transport_masque_settings['user'] = str(p['username'])
            if p.get('password'):
                transport_masque_settings['pass'] = str(p['password'])

        return {
            'tag': tag,
            'protocol': 'masque',
            'settings': masque_settings,
            'streamSettings': {
                'network': 'masque',
                'security': 'tls',
                'tlsSettings': tls_settings,
                'masqueSettings': transport_masque_settings,
            },
        }
        
    elif t == 'vless':
        if net == 'xdrive' and str(p.get('encryption') or '').lower() in ('', 'none'):
            return None
        user = {'id': p.get('uuid', ''), 'encryption': p.get('encryption') or 'none'}
        if p.get('flow') and net != 'xdrive':
            # Xray 明确禁止 XDRIVE 搭配 VLESS flow。
            user['flow'] = p['flow']
        ob = {
            'tag': tag,
            'protocol': 'vless',
            'settings': {'vnext': [{'address': server, 'port': port, 'users': [user]}]},
            'streamSettings': stream
        }
        if net == 'xdrive':
            try:
                concurrency = int(p.get('x-mux-concurrency') or 8)
            except (TypeError, ValueError):
                concurrency = 8
            # XDRIVE 要求出站开启 mux，且 concurrency 不能为负。
            ob['mux'] = {'enabled': True, 'concurrency': max(1, concurrency)}
        return ob
    elif t == 'trojan':
        return {
            'tag': tag,
            'protocol': 'trojan',
            'settings': {'servers': [{'address': server, 'port': port, 'password': p.get('password', '')}]},
            'streamSettings': stream
        }
    elif t == 'ss':
        if p.get('plugin'):
            return None
        return {
            'tag': tag,
            'protocol': 'shadowsocks',
            'settings': {
                'servers': [{
                    'address': server,
                    'port': port,
                    'method': p.get('cipher', ''),
                    'password': p.get('password', '')
                }]
            }
        }
    elif t in ('http', 'https'):
        srv = {'address': server, 'port': port}
        if p.get('username') or p.get('password'):
            srv['users'] = [{'user': str(p.get('username') or ''), 'pass': str(p.get('password') or '')}]
        ob = {
            'tag': tag,
            'protocol': 'http',
            'settings': {'servers': [srv]},
        }
        if p.get('tls') or t == 'https':
            ob['streamSettings'] = stream
        return ob
    elif t in ('socks5', 'socks'):
        srv = {'address': server, 'port': port}
        if p.get('username') or p.get('password'):
            srv['users'] = [{'user': str(p.get('username') or ''), 'pass': str(p.get('password') or '')}]
        return {
            'tag': tag,
            'protocol': 'socks',
            'settings': {'servers': [srv]}
        }
    return None


def proxy_dict_to_singbox_endpoint(p: dict, tag: str):
    """生成 sing-box 1.11+ 的 WireGuard 及 1.15+ 的 MASQUE-client endpoint 配置。"""
    t = str(p.get('type', '')).lower()
    server = str(p.get('server', '')).strip()
    port = int(p.get('port', 0))
    if not (server and valid_port(port)):
        return None

    # 1. WireGuard endpoint (1.11+)
    if t == 'wireguard':
        addresses = [_ensure_cidr(x) for x in _wireguard_addresses(p)]
        if not (p.get('private-key') and p.get('public-key') and addresses):
            return None
        peer = {
            'address': server,
            'port': port,
            'public_key': p.get('public-key', ''),
            'allowed_ips': ['0.0.0.0/0', '::/0'],
        }
        psk = _wireguard_psk(p)
        if psk:
            peer['pre_shared_key'] = psk
        if p.get('reserved'):
            peer['reserved'] = list(p['reserved'])
        ep = {
            'type': 'wireguard',
            'tag': tag,
            'address': addresses,
            'private_key': p.get('private-key', ''),
            'peers': [peer],
        }
        if p.get('mtu'):
            ep['mtu'] = int(p.get('mtu') or 1280)
        return ep

    # 2. MASQUE Client endpoint (sing-box 1.15.0+ 官方规范)
    elif t == 'masque':
        tls = {
            'enabled': True,
            'server_name': p.get('sni') or p.get('servername') or 'zt-masque.cloudflareclient.com',
            'alpn': ['h3']
        }
        if p.get('skip-cert-verify'):
            tls['insecure'] = True
        # 1.15+ 全证书 SHA256 指纹绑定
        if p.get('x-pcs'):
            tls['certificate_sha256'] = [p['x-pcs']]

        ep = {
            'type': 'masque-client',
            'tag': tag,
            'server': server,
            'server_port': port,
            'version': 3,  # 默认使用 HTTP/3 (QUIC)
            'mtu': int(p.get('mtu') or 1280),
            'tls': tls
        }
        if p.get('username'):
            ep['username'] = p['username']
        if p.get('password'):
            ep['password'] = p['password']
            
        return ep

    return None


def proxy_dict_to_singbox_outbound(p: dict, tag: str, default_insecure: bool = True, caps: dict = None):
    t = str(p.get('type', '')).lower()
    server = str(p.get('server', ''))
    port = int(p.get('port', 0))
    ob = {'tag': tag, 'server': server, 'server_port': port}
    caps = caps or {}
    # Mihomo network=http 在此表示 TCP HTTP header 伪装。
    # sing-box 的 V2Ray HTTP transport 是另一种传输协议，不能用它冒充 TCP header。
    if str(p.get('network', '')).lower() == 'http':
        return None
    if t == 'masque':
        return None
    modern = bool(caps.get('modern', True))
    ver_112 = bool(caps.get('ver_112', True))

    def build_tls():
        tls = {
            'enabled': True,
            'server_name': p.get('servername') or p.get('sni') or server,
            'insecure': bool(default_insecure or p.get('skip-cert-verify', False)),
        }
        if p.get('disable-sni'):
            tls['disable_sni'] = True
        if p.get('alpn'):
            alpn_list = list(p['alpn']) if isinstance(p['alpn'], list) else [str(p['alpn'])]
            net = str(p.get('network', 'tcp')).lower()
            if net in ('ws', 'httpupgrade') or (p.get('ws-opts') or {}).get('v2ray-http-upgrade'):
                alpn_list = [a for a in alpn_list if str(a).lower() != 'h2'] or ['http/1.1']
            tls['alpn'] = alpn_list
        fp = str(p.get('client-fingerprint', '')).strip().lower()
        if p.get('reality-opts'):
            r = p['reality-opts']
            tls['utls'] = {'enabled': True, 'fingerprint': fp if fp in VALID_UTLS_FPS else 'chrome'}
            tls['reality'] = {
                'enabled': True,
                'public_key': r.get('public-key', ''),
                'short_id': r.get('short-id', ''),
            }
        elif fp in VALID_UTLS_FPS:
            tls['utls'] = {'enabled': True, 'fingerprint': fp}
        if p.get('x-pcs') and caps.get('masque', False):
            tls['certificate_sha256'] = [p['x-pcs']]
        return tls

    def build_transport():
        net = str(p.get('network', 'tcp')).lower()
        if net == 'ws':
            ws = p.get('ws-opts') or {}
            if ws.get('v2ray-http-upgrade'):
                tr = {'type': 'httpupgrade', 'path': ws.get('path') or '/'}
                host = (ws.get('headers') or {}).get('Host', '')
                if host:
                    tr['host'] = host
                return tr
            tr = {'type': 'ws', 'path': ws.get('path') or '/'}
            if ws.get('headers'):
                tr['headers'] = ws['headers']
            try:
                early_data = int(ws.get('max-early-data') or 0)
            except (TypeError, ValueError):
                early_data = 0
            if early_data > 0:
                tr['max_early_data'] = early_data
                if ws.get('early-data-header-name'):
                    tr['early_data_header_name'] = str(ws['early-data-header-name'])
            return tr
        elif net == 'grpc':
            grpc = p.get('grpc-opts') or {}
            return {'type': 'grpc', 'service_name': grpc.get('grpc-service-name', '')}
        elif net == 'http':
            ho = p.get('http-opts') or {}
            paths = ho.get('path') or ['/']
            if isinstance(paths, list):
                path = next((str(item) for item in paths if item), '/')
            elif isinstance(paths, str):
                path = paths or '/'
            else:
                path = '/'
            host_h = (ho.get('headers') or {}).get('Host') or []
            tr = {'type': 'http', 'path': path}
            if host_h:
                tr['host'] = host_h if isinstance(host_h, list) else [str(host_h)]
            return tr
        elif net == 'h2':
            h2 = p.get('h2-opts') or {}
            tr = {'type': 'http', 'path': h2.get('path') or '/'}
            if h2.get('host'):
                tr['host'] = h2['host']
            return tr
        elif net == 'httpupgrade':
            hu = p.get('httpupgrade-opts') or {}
            tr = {'type': 'httpupgrade', 'path': hu.get('path') or '/'}
            if hu.get('host'):
                tr['host'] = hu['host']
            return tr
        elif net == 'quic':
            return {'type': 'quic'}
        return None

    if str(p.get('network', '')).lower() == 'xhttp':
        return None

    if t == 'wireguard':
        addresses = [_ensure_cidr(x) for x in _wireguard_addresses(p)]
        if not (p.get('private-key') and p.get('public-key') and addresses):
            return None
        ob.update({
            'type': 'wireguard', 'local_address': addresses,
            'private_key': p.get('private-key', ''),
            'peer_public_key': p.get('public-key', ''),
        })
        psk = _wireguard_psk(p)
        if psk:
            ob['pre_shared_key'] = psk
        if p.get('reserved'):
            ob['reserved'] = list(p['reserved'])
        if p.get('mtu'):
            ob['mtu'] = int(p['mtu'])
    elif t == 'vmess':
        ob['type'] = 'vmess'
        ob['uuid'] = p.get('uuid', '')
        ob['security'] = p.get('cipher') or 'auto'
        ob['alter_id'] = int(p.get('alterId', 0))
        if p.get('packet-encoding'):
            ob['packet_encoding'] = str(p['packet-encoding'])
        if p.get('tls'):
            ob['tls'] = build_tls()
        tr = build_transport()
        if tr:
            ob['transport'] = tr
    elif t == 'vless':
        ob['type'] = 'vless'
        ob['uuid'] = p.get('uuid', '')
        if p.get('flow'):
            ob['flow'] = p['flow']
        if p.get('packet-encoding'):
            ob['packet_encoding'] = str(p['packet-encoding'])
        if p.get('tls') or p.get('reality-opts'):
            ob['tls'] = build_tls()
        tr = build_transport()
        if tr:
            ob['transport'] = tr
    elif t == 'trojan':
        ob['type'] = 'trojan'
        ob['password'] = p.get('password', '')
        ob['tls'] = build_tls()
        tr = build_transport()
        if tr:
            ob['transport'] = tr
    elif t == 'ss':
        ob['type'] = 'shadowsocks'
        ob['method'] = p.get('cipher', '')
        ob['password'] = p.get('password', '')
        if p.get('plugin'):
            sb_plugin, sb_opts = _clash_ss_plugin_to_singbox(p.get('plugin'), p.get('plugin-opts'))
            if not sb_plugin:
                return None
            ob['plugin'] = sb_plugin
            if sb_opts:
                ob['plugin_opts'] = sb_opts
    elif t in ('http', 'https'):
        ob['type'] = 'http'
        if p.get('username'):
            ob['username'] = p['username']
        if p.get('password'):
            ob['password'] = p['password']
        if t == 'https' or p.get('tls'):
            ob['tls'] = build_tls()
    elif t in ('socks5', 'socks', 'socks4', 'socks4a'):
        ob['type'] = 'socks'
        ob['version'] = '4a' if t == 'socks4a' else ('4' if t == 'socks4' else str(p.get('version') or '5'))
        if p.get('username'):
            ob['username'] = p['username']
        if p.get('password'):
            ob['password'] = p['password']
    elif t == 'tuic':
        if not p.get('uuid'):
            return None
        ob['type'] = 'tuic'
        ob['uuid'] = p.get('uuid', '')
        ob['password'] = p.get('password', '')
        cc = str(p.get('congestion-controller', 'bbr')).strip().lower().replace('-', '_')
        if cc in ('cubic', 'new_reno', 'bbr'):
            ob['congestion_control'] = cc
        ob['udp_relay_mode'] = p.get('udp-relay-mode', 'native')
        if p.get('reduce-rtt'):
            ob['zero_rtt_handshake'] = True
        ob['tls'] = build_tls()
    elif t == 'hysteria2':
        ob['type'] = 'hysteria2'
        ob['password'] = p.get('password', '')
        if modern and p.get('ports'):
            sp = _to_singbox_server_ports(p['ports'])
            if sp:
                ob.pop('server_port', None)
                ob['server_ports'] = sp
        if modern and p.get('hop-interval'):
            hv = str(p['hop-interval']).strip()
            ob['hop_interval'] = f"{hv}s" if hv.isdigit() else hv
        if p.get('up'):
            up_val = extract_int(p['up'], 0)
            if up_val > 0:
                ob['up_mbps'] = up_val
        if p.get('down'):
            dn_val = extract_int(p['down'], 0)
            if dn_val > 0:
                ob['down_mbps'] = dn_val
        ob['tls'] = build_tls()
        if p.get('obfs'):
            obfs_type = str(p['obfs']).strip().lower()
            if obfs_type not in ('', 'none'):
                obfs_pwd = str(p.get('obfs-password') or '')
                # 未知类型或缺少密码时不能静默退化成裸连（会表现为超时），
                # 返回 None 让上层判为“内核不支持”。
                if not obfs_pwd or obfs_type not in ('salamander', 'gecko'):
                    return None
                ob['obfs'] = {'type': obfs_type, 'password': obfs_pwd}
    elif t == 'hysteria':
        ob['type'] = 'hysteria'
        ob['auth_str'] = p.get('auth-str') or p.get('auth_str') or ''
        ob['up_mbps'] = extract_int(p.get('up', 50), 50)
        ob['down_mbps'] = extract_int(p.get('down', 50), 50)
        if ver_112 and p.get('ports'):
            sp = _to_singbox_server_ports(p['ports'])
            if sp:
                ob.pop('server_port', None)
                ob['server_ports'] = sp
        if ver_112 and p.get('hop-interval'):
            hv = str(p['hop-interval']).strip()
            ob['hop_interval'] = f"{hv}s" if hv.isdigit() else hv
        if p.get('obfs'):
            ob['obfs'] = p['obfs']
        ob['tls'] = build_tls()
    elif t == 'anytls':
        ob['type'] = 'anytls'
        ob['password'] = p.get('password', '')
        if p.get('idle-session-check-interval'):
            ob['idle_session_check_interval'] = str(p['idle-session-check-interval'])
        if p.get('idle-session-timeout'):
            ob['idle_session_timeout'] = str(p['idle-session-timeout'])
        if p.get('min-idle-session') is not None:
            ob['min_idle_session'] = int(p['min-idle-session'])
        ob['tls'] = build_tls()
    elif t == 'snell':
        psk = str(p.get('psk', '')).strip()
        if not psk:
            return None
        try:
            ver = int(p.get('version', 4) or 4)
        except (TypeError, ValueError):
            return None
        if ver == 5:
            ver = 4
        if ver not in (4, 6):
            return None
        ob['type'] = 'snell'
        ob['version'] = ver
        ob['psk'] = psk
        if p.get('userkey'):
            ob['userkey'] = str(p['userkey'])
        if 'reuse' in p:
            ob['reuse'] = bool(p['reuse'])
        if p.get('network'):
            net_s = str(p['network']).lower()
            if net_s in ('tcp', 'udp'):
                ob['network'] = net_s
        if ver == 4:
            obfs_opts = p.get('obfs-opts') or {}
            if isinstance(obfs_opts, dict):
                omode = str(obfs_opts.get('mode', '')).lower()
                if omode == 'tls':
                    return None
                if omode in ('none', 'http'):
                    ob['obfs_mode'] = omode
                if obfs_opts.get('host'):
                    ob['obfs_host'] = str(obfs_opts['host'])
            elif p.get('obfs-mode'):
                ob['obfs_mode'] = str(p['obfs-mode'])
                if p.get('obfs-host'):
                    ob['obfs_host'] = str(p['obfs-host'])
        else:
            if p.get('mode') in ('default', 'unshaped', 'unsafe-raw'):
                ob['mode'] = p['mode']
    
    elif t == 'naive':
        ob['type'] = 'naive'
        if p.get('username'):
            ob['username'] = str(p['username'])
        if p.get('password'):
            ob['password'] = str(p['password'])
        if p.get('quic'):
            ob['quic'] = True
        qcc = p.get('quic-congestion-control') or p.get('quic_congestion_control')
        if qcc:
            ob['quic_congestion_control'] = str(qcc)
        if p.get('insecure-concurrency'):
            ob['insecure_concurrency'] = int(p['insecure-concurrency'])
        if isinstance(p.get('extra-headers'), dict):
            ob['extra_headers'] = p['extra-headers']
        if 'udp-over-tcp' in p:
            ob['udp_over_tcp'] = p['udp-over-tcp']
        # Naive 的 tls 仅支持 server_name、certificate、certificate_path、ech
        ob['tls'] = {
            'enabled': True,
            'server_name': p.get('servername') or p.get('sni') or server,
        }
    else:
        return None
    return ob


def mihomo_proxy_to_share_link(p: dict, name: str):
    try:
        t = str(p.get('type', '')).lower()
        server = str(p.get('server', '')).strip()
        port = int(p.get('port', 0))
        if not (t and server and port):
            return None
        if p.get('dialer-proxy'):
            return None
        remarks = str(name or p.get('name') or f"{server}:{port}")
        remarks_enc = urllib.parse.quote(remarks, safe='')
        hp = format_host_port(server, port)

        if t == 'mieru':
            # Mieru 分享格式使用重复的 port/protocol 查询参数，保留全部绑定。
            raw_bindings = p.get('x-port-bindings')
            if raw_bindings is None:
                raw_bindings = [{'protocol': p.get('transport', 'TCP'), 'port': port}]
                if p.get('x-port-range'):
                    raw_bindings[0] = {
                        'protocol': p.get('transport', 'TCP'),
                        'portRange': str(p['x-port-range']),
                    }
            if not isinstance(raw_bindings, (list, tuple)) or not raw_bindings:
                return None
            params = [('profile', 'default')]
            for binding in raw_bindings:
                if not isinstance(binding, dict):
                    return None
                protocol = str(binding.get('protocol') or '').upper()
                if protocol not in ('TCP', 'UDP'):
                    return None
                binding_port = binding.get('port')
                binding_range = binding.get('portRange')
                if binding_port is not None:
                    if not valid_port(binding_port):
                        return None
                    port_value = str(int(binding_port))
                elif binding_range is not None:
                    match = re.fullmatch(r'(\d{1,5})-(\d{1,5})', str(binding_range).strip())
                    if not match:
                        return None
                    first, last = (int(x) for x in match.groups())
                    if not (1 <= first <= last <= 65535):
                        return None
                    port_value = f'{first}-{last}'
                else:
                    return None
                params.append(('port', port_value))
                params.append(('protocol', protocol))
            for key in ('multiplexing', 'handshake-mode'):
                if p.get(key):
                    params.append((key, str(p[key]).lower()))
            if p.get('traffic-pattern'):
                params.append(('traffic-pattern', str(p['traffic-pattern'])))
            if p.get('mtu') is not None:
                try:
                    mtu = int(p['mtu'])
                except (TypeError, ValueError):
                    return None
                if mtu <= 0:
                    return None
                params.append(('mtu', str(mtu)))
            username = urllib.parse.quote(str(p.get('username') or ''), safe='')
            password = urllib.parse.quote(str(p.get('password') or ''), safe='')
            if not (username and password):
                return None
            host = f'[{server}]' if ':' in server and not server.startswith('[') else server
            query = urllib.parse.urlencode(params)
            return f'mierus://{username}:{password}@{host}?{query}#{remarks_enc}'

        if t == 'wireguard':
            private_key = str(p.get('private-key') or '').strip()
            public_key = str(p.get('public-key') or '').strip()
            addresses = _wireguard_addresses(p)
            if not (private_key and public_key and addresses):
                return None
            params = {
                'publickey': public_key, 'address': ','.join(addresses),
                'udp': 'true' if p.get('udp', True) else 'false',
            }
            psk = _wireguard_psk(p)
            if psk:
                params['presharedkey'] = psk
            if p.get('reserved'):
                params['reserved'] = ','.join(str(x) for x in p['reserved'])
            if p.get('mtu'):
                params['mtu'] = int(p['mtu'])
            if p.get('dns'):
                dns_val = p['dns']
                params['dns'] = ','.join(str(x) for x in dns_val) if isinstance(dns_val, list) else str(dns_val)
            return f"wireguard://{urllib.parse.quote(private_key, safe='')}@{hp}/?{urllib.parse.urlencode(params)}#{remarks_enc}"

        elif t == 'vmess':
            net = str(p.get('network', 'tcp')).lower()
            host, path = '', ''
            extra_dict = None
            mode_val = ''
            vmess_type = 'none'
            if net == 'http':
                ho = p.get('http-opts') or {}
                paths = ho.get('path') or ['/']
                path = ','.join(str(x) for x in paths) if isinstance(paths, list) else str(paths)
                hosts = (ho.get('headers') or {}).get('Host') or []
                host = ','.join(str(x) for x in hosts) if isinstance(hosts, list) else str(hosts)
                net = 'tcp'
                vmess_type = 'http'
            elif net in ('kcp', 'mkcp'):
                mo = p.get('mkcp-opts') or p.get('kcp-opts') or {}
                vmess_type = mo.get('header-type') or 'none'
                path = mo.get('seed') or ''
                net = 'kcp'
            elif net == 'ws':
                ws_opts = p.get('ws-opts') or {}
                if ws_opts.get('v2ray-http-upgrade'):
                    net = 'httpupgrade'
                host = (ws_opts.get('headers') or {}).get('Host', '')
                path = ws_opts.get('path', '')
            elif net == 'grpc':
                path = (p.get('grpc-opts') or {}).get('grpc-service-name', '')
            elif net == 'h2':
                h2_opts = p.get('h2-opts') or {}
                host_list = h2_opts.get('host') or []
                host = ','.join(host_list) if isinstance(host_list, list) else str(host_list)
                path = h2_opts.get('path', '')
            elif net == 'httpupgrade':
                hu = p.get('httpupgrade-opts') or {}
                host = hu.get('host', '')
                path = hu.get('path', '')
            elif net == 'xhttp':
                xh = p.get('xhttp-opts') or {}
                host = xh.get('host', '')
                path = xh.get('path', '')
                mode_val = xh.get('mode', '')
                extra_dict = _to_xray_xhttp_extra(xh)
            cfg = {
                'v': '2', 'ps': remarks, 'add': server, 'port': port,
                'id': p.get('uuid', ''), 'aid': int(p.get('alterId', 0) or 0),
                'scy': p.get('cipher', 'auto'), 'net': net,
                'type': vmess_type, 'host': host, 'path': path,
                'tls': 'tls' if p.get('tls') else '',
                'sni': p.get('servername') or p.get('sni') or (host if p.get('tls') else ''),
            }
            if mode_val:
                cfg['mode'] = mode_val
            if extra_dict:
                cfg['extra'] = extra_dict
            if p.get('client-fingerprint'):
                cfg['fp'] = p['client-fingerprint']
            if p.get('alpn'):
                alpn = p['alpn']
                cfg['alpn'] = ','.join(str(x) for x in alpn) if isinstance(alpn, list) else str(alpn)
            if 'skip-cert-verify' in p:
                cfg['insecure'] = '1' if p['skip-cert-verify'] else '0'
            if p.get('x-pcs'):
                cfg['pcs'] = p['x-pcs']
            if p.get('x-vcn'):
                cfg['vcn'] = p['x-vcn']
            return f"vmess://{base64_encode(json.dumps(cfg, ensure_ascii=False, separators=(',', ':')))}"

        elif t == 'vless':
            net = str(p.get('network', 'tcp')).lower()
            ws = p.get('ws-opts') or {}
            if net == 'ws' and ws.get('v2ray-http-upgrade'):
                net = 'httpupgrade'
            params = {'type': 'kcp' if net in ('kcp', 'mkcp') else net,
                      'security': 'tls' if (p.get('tls') or p.get('reality-opts')) else 'none'}
            if 'udp' in p:
                params['udp'] = 'true' if p['udp'] else 'false'
            if p.get('flow') and net != 'xdrive':
                params['flow'] = p['flow']
            if p.get('encryption'):
                params['encryption'] = p['encryption']
            if p.get('packet-encoding'):
                params['packetEncoding'] = p['packet-encoding']
            if p.get('tls') or p.get('reality-opts'):
                sni = p.get('servername') or p.get('sni') or ''
                if sni:
                    params['sni'] = sni
                if p.get('client-fingerprint'):
                    params['fp'] = p['client-fingerprint']
                if p.get('alpn'):
                    alpn = p['alpn']
                    params['alpn'] = ','.join(str(x) for x in alpn) if isinstance(alpn, list) else str(alpn)
                if 'skip-cert-verify' in p:
                    params['allowInsecure'] = 1 if p['skip-cert-verify'] else 0
                if p.get('x-pcs'):
                    params['pcs'] = p['x-pcs']
                if p.get('x-vcn'):
                    params['vcn'] = p['x-vcn']
                r = p.get('reality-opts')
                if isinstance(r, dict):
                    params['security'] = 'reality'
                    params['pbk'] = r.get('public-key', '')
                    if r.get('short-id'):
                        params['sid'] = r['short-id']
                    if p.get('x-spx'):
                        params['spx'] = p['x-spx']
            if net == 'ws':
                params['path'] = ws.get('path', '/')
                host = (ws.get('headers') or {}).get('Host', '')
                if host:
                    params['host'] = host
                if ws.get('max-early-data') is not None:
                    params['ed'] = ws['max-early-data']
                if ws.get('early-data-header-name'):
                    params['eh'] = ws['early-data-header-name']
            elif net == 'httpupgrade':
                hu = p.get('httpupgrade-opts') or {}
                params['path'] = hu.get('path') or ws.get('path', '/')
                host = hu.get('host') or (ws.get('headers') or {}).get('Host', '')
                if host:
                    params['host'] = host
            elif net == 'http':
                # Mihomo 的 network=http 对应 VLESS TCP + headerType=http。
                ho = p.get('http-opts') or {}
                paths = ho.get('path') or ['/']
                hosts = (ho.get('headers') or {}).get('Host') or []
                params['type'] = 'tcp'
                params['headerType'] = 'http'
                # '/' 是 TCP HTTP 的默认 Path；分享链接省略它即可保持原始链接的参数形式。
                # 非默认路径仍必须导出，列表路径按逗号分隔保留。
                path_value = ','.join(str(x) for x in paths) if isinstance(paths, list) else str(paths)
                if path_value and path_value != '/':
                    params['path'] = path_value
                if hosts:
                    params['host'] = ','.join(str(x) for x in hosts) if isinstance(hosts, list) else str(hosts)
            elif net == 'xhttp':
                xh = p.get('xhttp-opts') or {}
                params['path'] = xh.get('path', '/')
                if xh.get('host'):
                    params['host'] = xh['host']
                if xh.get('mode'):
                    params['mode'] = xh['mode']
                extra = _to_xray_xhttp_extra(xh)
                if extra:
                    params['extra'] = json.dumps(extra, separators=(',', ':'))
            elif net == 'grpc':
                svc = (p.get('grpc-opts') or {}).get('grpc-service-name', '')
                if svc:
                    params['serviceName'] = svc
            elif net == 'h2':
                h2 = p.get('h2-opts') or {}
                params['path'] = h2.get('path', '/')
                host_list = h2.get('host') or []
                if host_list:
                    params['host'] = ','.join(host_list) if isinstance(host_list, list) else str(host_list)
            elif net in ('kcp', 'mkcp'):
                params['type'] = 'kcp'
                mo = p.get('mkcp-opts') or p.get('kcp-opts') or {}
                if mo.get('header-type'):
                    params['headerType'] = mo['header-type']
                if mo.get('seed'):
                    params['seed'] = mo['seed']
            elif net == 'xdrive':
                xd = p.get('xdrive-opts')
                if isinstance(xd, dict) and xd:
                    params['xdrive'] = json.dumps(xd, ensure_ascii=False, separators=(',', ':'))
                if p.get('stream_address'):
                    params['stream_address'] = p['stream_address']
                if p.get('stream_port'):
                    params['stream_port'] = p['stream_port']
            return f"vless://{p.get('uuid', '')}@{hp}?{urllib.parse.urlencode(params)}#{remarks_enc}"

        elif t == 'trojan':
            params = {}
            if 'udp' in p:
                params['udp'] = 'true' if p['udp'] else 'false'
            sni = p.get('sni') or p.get('servername')
            if sni:
                params['sni'] = sni
            if 'skip-cert-verify' in p:
                params['allowInsecure'] = 1 if p['skip-cert-verify'] else 0
            if p.get('client-fingerprint'):
                params['fp'] = p['client-fingerprint']
            if p.get('alpn'):
                alpn = p['alpn']
                params['alpn'] = ','.join(str(x) for x in alpn) if isinstance(alpn, list) else str(alpn)
            if p.get('x-pcs'):
                params['pcs'] = p['x-pcs']
            if p.get('x-vcn'):
                params['vcn'] = p['x-vcn']
            reality = p.get('reality-opts')
            if isinstance(reality, dict):
                params['security'] = 'reality'
                params['pbk'] = reality.get('public-key', '')
                if reality.get('short-id'):
                    params['sid'] = reality['short-id']
                if p.get('x-spx'):
                    params['spx'] = p['x-spx']
            net = str(p.get('network', 'tcp')).lower()
            ws = p.get('ws-opts') or {}
            if net == 'ws' and ws.get('v2ray-http-upgrade'):
                net = 'httpupgrade'
            if net == 'ws':
                params['type'] = 'ws'
                params['path'] = ws.get('path', '/')
                host = (ws.get('headers') or {}).get('Host', '')
                if host:
                    params['host'] = host
                if ws.get('max-early-data') is not None:
                    params['ed'] = ws['max-early-data']
                if ws.get('early-data-header-name'):
                    params['eh'] = ws['early-data-header-name']
            elif net == 'httpupgrade':
                params['type'] = 'httpupgrade'
                hu = p.get('httpupgrade-opts') or {}
                params['path'] = hu.get('path') or ws.get('path', '/')
                host = hu.get('host') or (ws.get('headers') or {}).get('Host', '')
                if host:
                    params['host'] = host
            elif net == 'xhttp':
                params['type'] = 'xhttp'
                xh = p.get('xhttp-opts') or {}
                params['path'] = xh.get('path', '/')
                if xh.get('host'):
                    params['host'] = xh['host']
                if xh.get('mode'):
                    params['mode'] = xh['mode']
                extra = _to_xray_xhttp_extra(xh)
                if extra:
                    params['extra'] = json.dumps(extra, separators=(',', ':'))
            elif net == 'grpc':
                svc = (p.get('grpc-opts') or {}).get('grpc-service-name', '')
                if svc:
                    params['type'] = 'grpc'
                    params['serviceName'] = svc
            elif net == 'h2':
                params['type'] = 'h2'
                h2 = p.get('h2-opts') or {}
                params['path'] = h2.get('path', '/')
                host_list = h2.get('host') or []
                if host_list:
                    params['host'] = ','.join(host_list) if isinstance(host_list, list) else str(host_list)
            elif net == 'http':
                # Mihomo network=http 对应 TCP + HTTP header 伪装，不是 HTTP transport。
                ho = p.get('http-opts') or {}
                params['type'] = 'tcp'
                params['headerType'] = 'http'
                paths = ho.get('path') or ['/']
                path_value = ','.join(str(x) for x in paths) if isinstance(paths, list) else str(paths)
                if path_value and path_value != '/':
                    params['path'] = path_value
                hosts = (ho.get('headers') or {}).get('Host') or []
                if hosts:
                    params['host'] = ','.join(str(x) for x in hosts) if isinstance(hosts, list) else str(hosts)
            elif net in ('kcp', 'mkcp'):
                params['type'] = 'kcp'
                mo = p.get('mkcp-opts') or p.get('kcp-opts') or {}
                if mo.get('header-type'):
                    params['headerType'] = mo['header-type']
                if mo.get('seed'):
                    params['seed'] = mo['seed']
            q = f"?{urllib.parse.urlencode(params)}" if params else ""
            return f"trojan://{urllib.parse.quote(str(p.get('password', '')), safe='')}@{hp}{q}#{remarks_enc}"

        elif t == 'ss':
            cred = f"{p.get('cipher', '')}:{p.get('password', '')}"
            link = f"ss://{base64_encode_urlsafe_nopad(cred)}@{hp}"
            if p.get('plugin'):
                plugin_str = str(p['plugin'])
                opts = dict(p.get('plugin-opts') or {}) if isinstance(p.get('plugin-opts'), dict) else {}
                if plugin_str.strip().lower() in ('obfs', 'obfs-local', 'simple-obfs'):
                    plugin_str = 'obfs-local'
                    if opts.get('mode') and not opts.get('obfs'):
                        opts['obfs'] = opts.pop('mode')
                    if opts.get('host') and not opts.get('obfs-host'):
                        opts['obfs-host'] = opts.pop('host')
                if opts:
                    parts = []
                    for k, v in opts.items():
                        if v is True:
                            parts.append(str(k))
                        elif v not in (False, None, ''):
                            parts.append(f"{k}={v}")
                    if parts:
                        plugin_str += ';' + ';'.join(parts)
                link += f"?{urllib.parse.urlencode({'plugin': plugin_str})}"
            return f"{link}#{remarks_enc}"

        elif t == 'ssr':
            pwd_b64 = base64_encode_urlsafe_nopad(str(p.get('password', '')))
            ssr_main = f"{server}:{port}:{p.get('protocol', 'origin')}:{p.get('cipher', '')}:{p.get('obfs', 'plain')}:{pwd_b64}"
            q = []
            if p.get('obfs-param'):
                q.append(f"obfsparam={base64_encode_urlsafe_nopad(str(p['obfs-param']))}")
            if p.get('protocol-param'):
                q.append(f"protoparam={base64_encode_urlsafe_nopad(str(p['protocol-param']))}")
            q.append(f"remarks={base64_encode_urlsafe_nopad(remarks)}")
            full = f"{ssr_main}/?{'&'.join(q)}"
            return f"ssr://{base64_encode_urlsafe_nopad(full)}"

        elif t == 'tuic':
            params = {
                'congestion_control': p.get('congestion-controller', 'bbr'),
                'udp_relay_mode': p.get('udp-relay-mode', 'native'),
            }
            if p.get('sni'):
                params['sni'] = p['sni']
            if p.get('alpn'):
                alpn = p['alpn']
                params['alpn'] = ','.join(str(x) for x in alpn) if isinstance(alpn, list) else str(alpn)
            if 'skip-cert-verify' in p:
                params['allow_insecure'] = 1 if p['skip-cert-verify'] else 0
            if p.get('disable-sni'):
                params['disable_sni'] = 1
            auth = f"{p.get('uuid', '')}:{urllib.parse.quote(str(p.get('password', '')), safe='')}" if p.get('uuid') else str(p.get('token', ''))
            return f"tuic://{auth}@{hp}?{urllib.parse.urlencode(params)}#{remarks_enc}"

        elif t in ('http', 'https'):
            scheme = 'https' if (t == 'https' or p.get('tls')) else 'http'
            u, pw = p.get('username', ''), p.get('password', '')
            auth = ''
            if u or pw:
                u_enc = urllib.parse.quote(str(u), safe='')
                pw_enc = urllib.parse.quote(str(pw), safe='')
                auth = f"{u_enc}:{pw_enc}@" if pw else f"{u_enc}@"
            params = {}
            if p.get('sni'):
                params['sni'] = p['sni']
            # 显式 False 也必须导出，否则重新导入会按默认值变回“跳过证书校验”。
            if 'skip-cert-verify' in p:
                params['skip-cert-verify'] = 1 if p['skip-cert-verify'] else 0
            q = f"?{urllib.parse.urlencode(params)}" if params else ""
            return f"{scheme}://{auth}{hp}{q}#{remarks_enc}"

        elif t in ('socks5', 'socks'):
            u, pw = p.get('username', ''), p.get('password', '')
            params = {}
            if 'udp' in p:
                params['udp'] = 'true' if p['udp'] else 'false'
            q = f"?{urllib.parse.urlencode(params)}" if params else ''
            auth = ''
            if u or pw:
                u_enc = urllib.parse.quote(str(u), safe='')
                pw_enc = urllib.parse.quote(str(pw), safe='')
                auth = f"{u_enc}:{pw_enc}@" if pw else f"{u_enc}@"
            return f"socks5://{auth}{hp}{q}#{remarks_enc}"

        elif t == 'hysteria2':
            params = {}
            if p.get('sni'):
                params['sni'] = p['sni']
            if 'skip-cert-verify' in p:
                params['insecure'] = 1 if p['skip-cert-verify'] else 0
            if p.get('obfs'):
                params['obfs'] = p['obfs']
            if p.get('obfs-password'):
                params['obfs-password'] = p['obfs-password']
            if p.get('up'):
                params['upmbps'] = extract_int(p.get('up'), 0)
            if p.get('down'):
                params['downmbps'] = extract_int(p.get('down'), 0)
            if p.get('ports'):
                params['mport'] = p['ports']
            if p.get('alpn'):
                alpn = p['alpn']
                params['alpn'] = ','.join(str(x) for x in alpn) if isinstance(alpn, list) else str(alpn)
            # 兼容旧会话中的 fingerprint 字段；该字段在旧 Hysteria2 导入逻辑中代表 pinSHA256。
            pinned_cert = p.get('x-pcs') or p.get('fingerprint')
            if pinned_cert:
                params['pinSHA256'] = pinned_cert
            q = f"?{urllib.parse.urlencode(params)}" if params else ""
            return f"hy2://{urllib.parse.quote(str(p.get('password', '')), safe='')}@{hp}{q}#{remarks_enc}"

        elif t == 'hysteria':
            params = {
                'protocol': p.get('protocol', 'udp'),
                'auth': p.get('auth-str', ''),
                'upmbps': extract_int(p.get('up', 50), 50),
                'downmbps': extract_int(p.get('down', 50), 50),
            }
            if p.get('sni'):
                params['peer'] = p['sni']
            if 'skip-cert-verify' in p:
                params['insecure'] = 1 if p['skip-cert-verify'] else 0
            if p.get('ports'):
                params['mport'] = p['ports']
            if p.get('obfs'):
                params['obfs'] = p['obfs']
            if p.get('alpn'):
                alpn = p['alpn']
                params['alpn'] = ','.join(str(x) for x in alpn) if isinstance(alpn, list) else str(alpn)
            return f"hysteria://{hp}?{urllib.parse.urlencode(params)}#{remarks_enc}"

        elif t == 'naive':
            scheme = 'naive+quic' if p.get('quic') else 'naive+https'
            u, pw = p.get('username', ''), p.get('password', '')
            auth = ''
            if u or pw:
                u_enc = urllib.parse.quote(str(u), safe='')
                pw_enc = urllib.parse.quote(str(pw), safe='')
                auth = f"{u_enc}:{pw_enc}@" if pw else f"{u_enc}@"
            params = {}
            sni = p.get('sni') or p.get('servername')
            if sni:
                params['sni'] = sni
            if p.get('quic-congestion-control'):
                params['quic_congestion_control'] = p['quic-congestion-control']
            q = f"?{urllib.parse.urlencode(params)}" if params else ""
            return f"{scheme}://{auth}{hp}{q}#{remarks_enc}"

        elif t == 'anytls':
            params = {}
            if p.get('sni'):
                params['sni'] = p['sni']
            if 'skip-cert-verify' in p:
                params['insecure'] = 1 if p['skip-cert-verify'] else 0
            if p.get('client-fingerprint'):
                params['fp'] = p['client-fingerprint']
            if p.get('alpn'):
                alpn = p['alpn']
                params['alpn'] = ','.join(str(x) for x in alpn) if isinstance(alpn, list) else str(alpn)
            q = f"?{urllib.parse.urlencode(params)}" if params else ""
            return f"anytls://{urllib.parse.quote(str(p.get('password', '')), safe='')}@{hp}{q}#{remarks_enc}"
            
        elif t == 'masque':
            priv_key = p.get('private-key', '')
            pub_key = p.get('public-key', '')
            if not priv_key or not pub_key:
                return None
            params = {
                'publicKey': pub_key,
                'privateKey': priv_key,
                'ip': p.get('ip', '172.16.0.2'),
                'udp': '1' if p.get('udp', True) else '0'
            }
            if p.get('ipv6'):
                params['ipv6'] = p['ipv6']
            if p.get('sni'):
                params['sni'] = p['sni']
            if p.get('mtu'):
                params['mtu'] = str(p['mtu'])
            if p.get('dns'):
                dns_val = p['dns']
                params['dns'] = ','.join(dns_val) if isinstance(dns_val, list) else str(dns_val)
            if 'skip-cert-verify' in p:
                params['insecure'] = '1' if p['skip-cert-verify'] else '0'
            if p.get('alpn'):
                alpn = p['alpn']
                params['alpn'] = ','.join(str(x) for x in alpn) if isinstance(alpn, list) else str(alpn)
            if p.get('x-pcs'):
                params['pcs'] = p['x-pcs']
            if p.get('x-vcn'):
                params['vcn'] = p['x-vcn']
            return f"masque://{hp}?{urllib.parse.urlencode(params)}#{remarks_enc}"
            
    except Exception:
        return None
    return None


def get_node_share_link(n: dict) -> str:
    proxy = n.get('proxy_dict') if isinstance(n.get('proxy_dict'), dict) else {}
    if str(proxy.get('dialer-proxy') or '').strip():
        return ''
    if n.get('raw_link'):
        return n['raw_link']
    return mihomo_proxy_to_share_link(proxy, n.get('name', '')) or ''


def _yaml_flow_json(obj) -> str:
    """生成可用于 YAML 流式映射的 JSON 文本。

    JSON 允许原样输出 C1 控制字符（如 U+009F），但 YAML 读取器会直接拒绝，
    导致整份导出 YAML 解析失败。这里把 C1/DEL 转成 \\uXXXX 转义，JSON/YAML
    都能正确还原原字符串。
    """
    text = _json_dumps_str(obj)
    return re.sub(
        r'[\x7f-\x9f]',
        lambda m: '\\u%04x' % ord(m.group()),
        text,
    )


def export_clash_yaml_text(target_nodes, return_stats: bool = False, all_nodes=None):
    supported_types = {
        'ss', 'ssr', 'vmess', 'vless', 'trojan', 'socks5', 'http', 'snell',
        'wireguard', 'hysteria', 'hysteria2', 'tuic', 'ssh', 'mieru', 'anytls',
        'masque', 'openvpn'
    }
    supported_stream_nets = {
        '', 'tcp', 'raw', 'ws', 'grpc', 'h2', 'http', 'httpupgrade', 'xhttp', 'kcp', 'mkcp',
    }

    pool_nodes = list(all_nodes) if all_nodes is not None else list(target_nodes)
    id_by_obj = {id(n): i for i, n in enumerate(pool_nodes)}
    target_items = []
    for n in target_nodes:
        idx = id_by_obj.get(id(n))
        if idx is None:
            idx = len(pool_nodes)
            pool_nodes.append(n)
        target_items.append((idx, n))

    valid_items, dep_indices, dep_map, chain_invalid = _resolve_chain_for_batch(target_items, pool_nodes)
    chain_err_map = {idx: tip for idx, _st, tip in chain_invalid}
    valid_target_set = {idx for idx, _ in valid_items}
    export_items = list(valid_items) + [(d, pool_nodes[d]) for d in dep_indices]

    used_names = set()
    exported_name_by_idx = {}
    built_entries = []
    skipped = []

    for node_index, (pool_idx, node) in enumerate(export_items):
        try:
            raw_proxy = node.get('proxy_dict')
            if not isinstance(raw_proxy, dict):
                raise ValueError("节点代理配置缺失或格式错误")
            raw_type = str(raw_proxy.get('type', '')).strip().lower()
            if raw_type == 'socks':
                normalized_type = 'socks5'
            elif raw_type == 'https':
                # 与 sanitize_mihomo_proxy 一致，https 会归一为 http + tls。
                normalized_type = 'http'
            else:
                normalized_type = raw_type
            if normalized_type not in supported_types:
                raise ValueError(f"不支持的 Mihomo 协议类型: {raw_type or '未指定'}")
            net = str(raw_proxy.get('network', 'tcp')).strip().lower()
            if net == 'xdrive':
                raise ValueError("官方 Mihomo 不支持 XDRIVE 传输，请改用分享链接或 Xray 内核")
            if normalized_type in ('vmess', 'vless', 'trojan'):
                if net not in supported_stream_nets:
                    raise ValueError(f"Mihomo 不支持传输协议: {net}")
                if net in ('kcp', 'mkcp') and normalized_type != 'vmess':
                    raise ValueError(f"Mihomo 仅 VMess 支持 mKCP，{normalized_type} 不支持")

            base_name = str(node.get('name') or '').strip()
            if not base_name:
                server = str(raw_proxy.get('server') or node.get('server') or '').strip()
                port = raw_proxy.get('port', node.get('port'))
                if not server or port is None:
                    raise ValueError("节点名称及 server/port 信息不完整")
                base_name = f"{server}:{port}"
            name = base_name
            k = 2
            while name in used_names:
                name = f"{base_name}_{k}"
                k += 1
            used_names.add(name)
            exported_name_by_idx[pool_idx] = name
            built_entries.append((pool_idx, node, raw_proxy, name))
        except Exception as exc:
            if pool_idx in valid_target_set:
                label = str(node.get('name') or f"第 {node_index + 1} 个节点") if isinstance(node, dict) else f"第 {node_index + 1} 个节点"
                skipped.append((label, str(exc)))

    for pool_idx, node in target_items:
        if pool_idx in chain_err_map:
            label = str(node.get('name') or f"节点#{pool_idx}") if isinstance(node, dict) else f"节点#{pool_idx}"
            skipped.append((label, chain_err_map[pool_idx]))

    # 级联清理因前置被跳过而不可达的多跳节点，防止导出半截链
    changed = True
    while changed:
        changed = False
        for pool_idx, _node, _raw_proxy, name in built_entries:
            if pool_idx in exported_name_by_idx and pool_idx in dep_map and dep_map[pool_idx] not in exported_name_by_idx:
                exported_name_by_idx.pop(pool_idx, None)
                if pool_idx in valid_target_set:
                    skipped.append((name, "前置代理被跳过，无法建立链式代理"))
                changed = True

    flow_lines, proxy_names, metadata_list = [], [], []
    for pool_idx, _node, raw_proxy, name in built_entries:
        if pool_idx not in exported_name_by_idx:
            continue
        proxy = sanitize_mihomo_proxy(raw_proxy, name, skip_verify=False)
        if pool_idx in dep_map:
            proxy['dialer-proxy'] = exported_name_by_idx[dep_map[pool_idx]]

        flow_line = _yaml_flow_json(proxy)
        metadata_parts = []
        xhttp_metadata = _encode_xhttp_yaml_metadata(raw_proxy.get('xhttp-opts') or {})
        if xhttp_metadata:
            metadata_parts.append(f"nodesCatch2-xhttp-extra-v1:{xhttp_metadata}")
        wireguard_metadata = _encode_wireguard_yaml_metadata(raw_proxy)
        if wireguard_metadata:
            metadata_parts.append(f"nodesCatch2-wireguard-address-v1:{wireguard_metadata}")
        meta_src = raw_proxy
        if pool_idx not in valid_target_set:
            meta_src = dict(raw_proxy)
            meta_src['x-dep-only'] = True
        custom_metadata = _encode_custom_yaml_metadata(meta_src)
        if custom_metadata:
            metadata_parts.append(f"nodesCatch2-custom-fields-v1:{custom_metadata}")

        flow_lines.append(flow_line)
        metadata_list.append(metadata_parts)
        if pool_idx in valid_target_set:
            proxy_names.append(name)

    lines = [
        "port: 7890",
        "socks-port: 7891",
        "allow-lan: false",
        "mode: Rule",
        "log-level: info",
        "external-controller: 127.0.0.1:9090",
        "proxies:",
    ]
    for flow_line, metadata_parts in zip(flow_lines, metadata_list):
        suffix = f"  # {' '.join(metadata_parts)}" if metadata_parts else ""
        lines.append(f"  - {flow_line}{suffix}")

    groups = [
        {
            'name': '🚀 节点选择',
            'type': 'select',
            'proxies': ['♻️ 自动选择', '🔮 负载均衡', '🔯 故障转移', 'DIRECT'] + proxy_names,
        },
        {
            'name': '♻️ 自动选择',
            'type': 'url-test',
            'url': 'http://www.gstatic.com/generate_204',
            'interval': 300,
            'tolerance': 50,
            'proxies': proxy_names,
        },
        {
            'name': '🔮 负载均衡',
            'type': 'load-balance',
            'strategy': 'consistent-hashing',
            'url': 'http://www.gstatic.com/generate_204',
            'interval': 180,
            'proxies': proxy_names,
        },
        {
            'name': '🔯 故障转移',
            'type': 'fallback',
            'url': 'http://www.gstatic.com/generate_204',
            'interval': 180,
            'proxies': proxy_names,
        },
        {
            'name': '🐟 漏网之鱼',
            'type': 'select',
            'proxies': ['🚀 节点选择', '♻️ 自动选择', '🔮 负载均衡', '🔯 故障转移', 'DIRECT'],
        },
    ]
    # Proxy names are always strings. PyYAML may emit numeric-looking names
    # (for example "0048") as plain scalars; Mihomo's YAML parser can then
    # coerce them to numbers and fail to resolve the group reference.
    class QuotedStringDumper(IndentDumper):
        pass

    QuotedStringDumper.add_representer(
        str,
        lambda dumper, value: dumper.represent_scalar(
            'tag:yaml.org,2002:str', value, style='"'
        ),
    )
    groups_yaml = yaml.dump(
        {'proxy-groups': groups},
        Dumper=QuotedStringDumper,
        default_flow_style=False,
        allow_unicode=True,
        sort_keys=False,
        indent=2,
        width=100000,
    ).rstrip()
    lines.append(groups_yaml)
    lines.append("rules:\n  - MATCH,🐟 漏网之鱼")
    content = '\n'.join(lines) + '\n'
    return (content, len(proxy_names), skipped) if return_stats else content

# ==================== 公共核心调度 Mixin ====================

_CORE_ENV_PROBE_CACHE = {}
_CORE_SB_VERSION_CACHE = {}
_CORE_XRAY_CAPS_CACHE = {}
_CORE_PROBE_LOCK = threading.RLock()


class CoreRunnerMixin:
    def _get_chain_lookup(self):
        all_nodes = getattr(self, 'nodes', None)
        if not all_nodes:
            return None
        key = (id(all_nodes), len(all_nodes))
        if getattr(self, '_chain_lookup_key', None) != key:
            self._chain_lookup_cache = _build_proxy_name_lookup(all_nodes)
            self._chain_lookup_key = key
        return self._chain_lookup_cache

    @staticmethod
    def _mihomo_static_unsupported_reason(node: dict):
        p = node.get('proxy_dict') if isinstance(node, dict) and isinstance(node.get('proxy_dict'), dict) else {}
        ntype = str(node.get('type') or p.get('type') or '').lower()
        net = str(p.get('network', 'tcp')).lower()
        supported_stream_nets = {'', 'tcp', 'raw', 'ws', 'grpc', 'h2', 'http', 'httpupgrade', 'xhttp', 'kcp', 'mkcp', 'quic'}
        if ntype in ('vmess', 'vless', 'trojan') and net not in supported_stream_nets:
            return f"mihomo 内核暂未适配 {net} 传输"
        if ntype == 'naive':
            return "Mihomo 内核不支持 Naive 协议，请换用 sing-box(1.13+ 含 with_naive_outbound) 测试"
        if net == 'quic':
            return "Mihomo 内核不支持 V2Ray QUIC 传输"
        if net in ('kcp', 'mkcp') and ntype != 'vmess':
            return "Mihomo 仅 VMess 支持 mKCP 传输，VLESS/Trojan 不支持"
        return ""

    def _build_mihomo_proxies_with_deps(self, items):
        """组装 Mihomo proxies 列表，自动注入传递 dialer-proxy 依赖并重写为 node_{idx}。"""
        all_nodes = getattr(self, 'nodes', None)
        lookup = self._get_chain_lookup()
        valid_items, dep_indices, dep_map, invalid_items = _resolve_chain_for_batch(items, all_nodes, lookup=lookup)
        if not valid_items:
            return [], [], invalid_items

        dep_built = {}
        dep_errors = {}
        for dep_idx in dep_indices:
            dep_node = all_nodes[dep_idx]
            try:
                clean = sanitize_mihomo_proxy(dep_node['proxy_dict'], f"node_{dep_idx}", self._default_insecure)
                if dep_idx in dep_map:
                    if dep_map[dep_idx] in dep_errors:
                        dep_errors[dep_idx] = dep_errors[dep_map[dep_idx]]
                        continue
                    clean['dialer-proxy'] = f"node_{dep_map[dep_idx]}"
                dep_built[dep_idx] = clean
            except (TypeError, ValueError) as exc:
                dep_errors[dep_idx] = (RESULT_CONFIG_INVALID, f"前置代理字段非法: {exc}")
            except Exception as exc:
                dep_errors[dep_idx] = (RESULT_ENV_FAILED, f"前置代理组装异常: {exc}")

        def find_dep_error(cur_idx):
            seen = set()
            while cur_idx in dep_map and cur_idx not in seen:
                seen.add(cur_idx)
                nxt = dep_map[cur_idx]
                if nxt in dep_errors:
                    return dep_errors[nxt]
                cur_idx = nxt
            return None

        proxies = []
        good_items = []
        used_deps = set()
        for idx, node in valid_items:
            dep_err = find_dep_error(idx)
            if dep_err is not None:
                invalid_items.append((idx, dep_err[0], dep_err[1]))
                continue
            try:
                clean = sanitize_mihomo_proxy(node['proxy_dict'], f"node_{idx}", self._default_insecure)
                if idx in dep_map:
                    clean['dialer-proxy'] = f"node_{dep_map[idx]}"
                proxies.append(clean)
                good_items.append((idx, node))
                cur = idx
                while cur in dep_map:
                    cur = dep_map[cur]
                    if cur in dep_built and cur not in used_deps:
                        used_deps.add(cur)
                        proxies.append(dep_built[cur])
            except (TypeError, ValueError) as exc:
                invalid_items.append((idx, RESULT_CONFIG_INVALID, f"节点字段非法: {exc}"))
            except Exception as exc:
                invalid_items.append((idx, RESULT_ENV_FAILED, f"配置组装异常: {exc}"))
        return good_items, proxies, invalid_items
        
    def _init_core_mixin(self, default_insecure: bool = True):
        self._default_insecure = default_insecure
        self._proc_lock = threading.Lock()
        self._active_procs = set()
        self._tls_local = threading.local()
        self._sessions_lock = threading.Lock()
        self._thread_sessions = set()
        self._env_probe_cache = _CORE_ENV_PROBE_CACHE
        self._sb_version_cache = _CORE_SB_VERSION_CACHE
        self._xray_caps_cache = _CORE_XRAY_CAPS_CACHE
        self._env_probe_lock = _CORE_PROBE_LOCK

    def _set_last_bound_err(self, msg: str) -> None:
        self._tls_local.last_bound_err = str(msg or '')

    def _get_last_bound_err(self) -> str:
        return str(getattr(self._tls_local, 'last_bound_err', '') or '')

    def _get_xray_caps(self, exe_path: str) -> dict:
        """探测 Xray 能力；只有明确证据才判 unsupported，未知结果不缓存。"""
        with self._env_probe_lock:
            try:
                st = os.stat(exe_path)
                sig = (st.st_mtime_ns, st.st_size)
            except OSError:
                sig = None
            key = (os.path.abspath(str(exe_path or '')), sig)
            if key in self._xray_caps_cache:
                return self._xray_caps_cache[key]

            caps = {
                'allow_insecure': 'unknown',
                'hysteria2': 'unknown',
                'mkcp_legacy': 'unknown',
                'h2': 'unknown',
                'xdrive': 'unknown',
            }
            probe_dir = None
            cancelled = False
            timed_out_seen = [False]

            def classify(rc, out, err, timed_out, was_cancelled):
                if timed_out:
                    timed_out_seen[0] = True
                if was_cancelled or timed_out:
                    return 'unknown'
                if rc == 0:
                    return 'supported'
                msg = ((out or '') + '\n' + (err or '')).lower()
                explicit = (
                    'unknown field', 'unrecognized field', 'unsupported', 'not supported',
                    'unknown transport', 'unknown protocol', 'invalid finalmask',
                    'finalmask is not supported', 'allowinsecure is not supported',
                    'has been removed', 'migrated to xhttp',
                )
                return 'unsupported' if any(term in msg for term in explicit) else 'unknown'

            try:
                probe_dir = tempfile.mkdtemp(prefix='xray_cap_')
                probes = (
                    ('allow_insecure', {
                        'log': {'loglevel': 'none'},
                        'inbounds': [{'listen': '127.0.0.1', 'port': get_free_port(), 'protocol': 'http', 'tag': 'in'}],
                        'outbounds': [{
                            'tag': 'out', 'protocol': 'vless',
                            'settings': {'vnext': [{'address': '127.0.0.1', 'port': 443,
                                'users': [{'id': '00000000-0000-0000-0000-000000000000', 'encryption': 'none'}]}]},
                            'streamSettings': {'network': 'tcp', 'security': 'tls',
                                'tlsSettings': {'serverName': 'example.com', 'allowInsecure': True}},
                        }],
                    }),
                    ('hysteria2', {
                        'log': {'loglevel': 'none'},
                        'inbounds': [{'listen': '127.0.0.1', 'port': get_free_port(), 'protocol': 'http', 'tag': 'in'}],
                        'outbounds': [{
                            'tag': 'out', 'protocol': 'hysteria',
                            'settings': {'version': 2, 'address': '127.0.0.1', 'port': 443},
                            'streamSettings': {'network': 'hysteria', 'hysteriaSettings': {'version': 2, 'auth': 'test'},
                                'security': 'tls', 'tlsSettings': {'serverName': 'example.com'},
                                'finalmask': {'udp': [{'type': 'salamander', 'settings': {'password': 'test'}}],
                                    'quicParams': {'congestion': 'bbr'}}},
                        }],
                    }),
                    ('mkcp_legacy', {
                        'log': {'loglevel': 'none'},
                        'inbounds': [{'listen': '127.0.0.1', 'port': get_free_port(), 'protocol': 'http', 'tag': 'in'}],
                        'outbounds': [{
                            'tag': 'out', 'protocol': 'vless',
                            'settings': {'vnext': [{'address': '127.0.0.1', 'port': 443,
                                'users': [{'id': '00000000-0000-0000-0000-000000000000', 'encryption': 'none'}]}]},
                            'streamSettings': {'network': 'kcp', 'kcpSettings': {
                                'mtu': 1350, 'tti': 50, 'uplinkCapacity': 12, 'downlinkCapacity': 100,
                                'cwndMultiplier': 1, 'maxSendingWindow': 2097152},
                                'finalmask': {'udp': [
                                    {'type': 'mkcp-legacy', 'settings': {'value': 'test'}},
                                    {'type': 'mkcp-legacy', 'settings': {'header': 'wechat'}}]}},
                        }],
                    }),
                    ('h2', {
                        'log': {'loglevel': 'none'},
                        'inbounds': [{'listen': '127.0.0.1', 'port': get_free_port(), 'protocol': 'http', 'tag': 'in'}],
                        'outbounds': [{
                            'tag': 'out', 'protocol': 'vless',
                            'settings': {'vnext': [{'address': '127.0.0.1', 'port': 443,
                                'users': [{'id': '00000000-0000-0000-0000-000000000000', 'encryption': 'none'}]}]},
                            'streamSettings': {'network': 'http', 'security': 'tls',
                                'tlsSettings': {'serverName': 'example.com'},
                                'httpSettings': {'path': '/'}},
                        }],
                    }),
                    ('xdrive', {
                        'log': {'loglevel': 'none'},
                        'inbounds': [{'listen': '127.0.0.1', 'port': get_free_port(), 'protocol': 'http', 'tag': 'in'}],
                        'outbounds': [{
                            'tag': 'out', 'protocol': 'vless',
                            'settings': {'vnext': [{'address': '127.0.0.1', 'port': 443,
                                'users': [{'id': '00000000-0000-0000-0000-000000000000',
                                           'encryption': _XDRIVE_PROBE_ENCRYPTION}]}]},
                            'streamSettings': {'network': 'xdrive', 'security': 'none',
                                'xdriveSettings': {'service': 'local',
                                                   'remoteFolder': os.path.join(probe_dir, 'xdrive')}},
                            'mux': {'enabled': True, 'concurrency': 1},
                        }],
                    }),
                )
                for name, cfg in probes:
                    if cancelled or self._stop_flag:
                        cancelled = True
                        break
                    path = os.path.join(probe_dir, f'cap_{name}.json')
                    with open(path, 'w', encoding='utf-8') as fp:
                        fp.write(_json_dumps_str(cfg))
                    rc, out, err, timed_out, cancelled = self._run_core_subprocess(
                        [exe_path, 'run', '-test', '-c', path], 8.0, probe_dir
                    )
                    caps[name] = classify(rc, out, err, timed_out, cancelled)
            except Exception:
                pass
            finally:
                if probe_dir:
                    shutil.rmtree(probe_dir, ignore_errors=True)
            if (
                not cancelled and not timed_out_seen[0]
                and any(v != 'unknown' for v in caps.values())
            ):
                # 至少有一个探针有明确结果时缓存（含个别 unknown），
                # 避免老旧内核每次测速都重跑全部探针；全部 unknown 视为暂态，不缓存。
                self._xray_caps_cache[key] = caps.copy()
            return caps

    def _get_singbox_caps(self, exe_path: str) -> dict:
        """检测 sing-box 版本与编译特性标签（1.11+ 路由/endpoints、1.12+ anytls、1.13+ naive、1.14+ snell）。"""
        try:
            st = os.stat(exe_path)
            sig = (st.st_mtime_ns, st.st_size)
        except OSError:
            sig = None
        key = (os.path.abspath(str(exe_path or '')), sig)
        with self._env_probe_lock:
            if key in self._sb_version_cache:
                return self._sb_version_cache[key]
        caps = {'modern': True, 'ver_112': True, 'naive': False, 'snell': False}
        parsed_ok = False
        try:
            cflags = 0x08000000 if sys.platform == 'win32' else 0
            res = subprocess.run(
                [exe_path, 'version'],
                capture_output=True, text=True, encoding='utf-8', errors='replace',
                timeout=5, creationflags=cflags
            )
            out = (res.stdout or '') + '\n' + (res.stderr or '')
            m = re.search(r'sing-box\s+version\s+(\d+)\.(\d+)', out)
            if m:
                ver = (int(m.group(1)), int(m.group(2)))
                caps['modern'] = ver >= (1, 11)
                caps['ver_112'] = ver >= (1, 12)
                caps['snell'] = ver >= (1, 14)
                caps['masque'] = ver >= (1, 15)
                caps['naive'] = (ver >= (1, 13)) and ('with_naive_outbound' in out)
                parsed_ok = True
        except Exception:
            pass
        if parsed_ok:
            with self._env_probe_lock:
                self._sb_version_cache[key] = caps
        return caps

    @staticmethod
    def _partition_singbox_build_items(items, invalid_items):
        """按节点索引拆分 sing-box 构建结果，避免单节点错误污染整批。"""
        errors = {idx: (state, tip) for idx, state, tip in invalid_items}
        good_items = []
        failed_items = []
        for idx, node in items:
            error = errors.get(idx)
            if error is None:
                good_items.append((idx, node))
            else:
                state, tip = error
                failed_items.append((idx, node, state, tip))
        return good_items, failed_items

    @staticmethod
    def _retain_ports_for_items(items, port_map):
        """只保留实际进入内核配置的节点端口，避免等待已剔除节点的监听端口。"""
        active_ids = {idx for idx, _node in items}
        for idx in tuple(port_map):
            if idx not in active_ids:
                port_map.pop(idx, None)

    @staticmethod
    def _report_singbox_build_failures(failed_items, report, is_stopped):
        """逐个回报 sing-box 构建失败；任务取消后立即停止发送后续失败信号。"""
        for idx, node, state, tip in failed_items:
            if is_stopped():
                break
            report(idx, node, state, tip)

    def _build_singbox_items(self, items, caps: dict):
        """组装 sing-box outbounds 与（1.11+ 的）endpoints，返回 (outbounds, endpoints, invalid_items)。"""
        outbounds, endpoints, invalid_items = [], [], []
        modern = bool(caps.get('modern', True))
        for idx, node in items:
            tag = f"node_{idx}"
            try:
                # WireGuard 与 MASQUE 均作为 sing-box 的 endpoints 挂载
                if modern and node.get('type') in ('wireguard', 'masque'):
                    ep = proxy_dict_to_singbox_endpoint(node['proxy_dict'], tag)
                    if not ep:
                        invalid_items.append((idx, RESULT_UNSUPPORTED, f"sing-box {node.get('type')} 缺少必要参数"))
                    else:
                        endpoints.append(ep)
                else:
                    ob = proxy_dict_to_singbox_outbound(node['proxy_dict'], tag, self._default_insecure, caps=caps)
                    if not ob:
                        invalid_items.append((idx, RESULT_UNSUPPORTED, f"sing-box 不支持协议或插件: {node.get('type', '')}"))
                    else:
                        outbounds.append(ob)
            except (TypeError, ValueError) as exc:
                invalid_items.append((idx, RESULT_CONFIG_INVALID, f"节点字段非法: {exc}"))
            except Exception as exc:
                invalid_items.append((idx, RESULT_ENV_FAILED, f"配置组装异常: {exc}"))
        return outbounds, endpoints, invalid_items

    def _get_thread_session(self) -> requests.Session:
        scope = getattr(self._tls_local, 'session_scope', None)
        if scope is not None:
            return scope.get()
        sess = getattr(self._tls_local, 'session', None)
        if sess is None:
            sess = create_local_session(16)
            self._tls_local.session = sess
            with self._sessions_lock:
                self._thread_sessions.add(sess)
        return sess

    def _close_thread_sessions(self):
        """在工作线程及其线程池全部结束后，统一关闭本任务创建的 requests 连接池。"""
        with self._sessions_lock:
            sessions = tuple(self._thread_sessions)
            self._thread_sessions.clear()
        for sess in sessions:
            try:
                sess.close()
            except Exception:
                pass

    def _register_proc(self, proc):
        with self._proc_lock:
            self._active_procs.add(proc)

    def _unregister_proc(self, proc):
        with self._proc_lock:
            self._active_procs.discard(proc)

    def _kill_proc(self, proc, wait_exit: bool = True):
        """终止进程；wait_exit=False 时发送终止信号并启动后台收尾线程，避免阻塞 UI 线程。"""
        if not proc:
            return
        if wait_exit:
            self._unregister_proc(proc)
        try:
            if proc.poll() is not None:
                self._unregister_proc(proc)
                return
            if sys.platform != 'win32':
                try:
                    os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
                except Exception:
                    proc.terminate()
            else:
                proc.terminate()
        except Exception:
            pass
        if not wait_exit:
            def _reap_async():
                try:
                    proc.wait(timeout=2)
                except Exception:
                    try:
                        if proc.poll() is None:
                            if sys.platform != 'win32':
                                os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
                            else:
                                proc.kill()
                            proc.wait(timeout=1)
                    except Exception:
                        pass
                finally:
                    self._unregister_proc(proc)

            threading.Thread(target=_reap_async, daemon=True).start()
            return
        try:
            proc.wait(timeout=2)
            return
        except Exception:
            pass
        try:
            if sys.platform != 'win32':
                os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
            else:
                proc.kill()
        except Exception:
            pass
        try:
            proc.wait(timeout=1)
        except Exception:
            pass

    def _kill_all_procs(self, wait_exit: bool = True):
        with self._proc_lock:
            procs = list(self._active_procs)
        for p in procs:
            self._kill_proc(p, wait_exit=wait_exit)

    def _format_core_err(self, stdout, stderr) -> str:
        raw = ((stderr or '') + '\n' + (stdout or '')).strip()
        return raw[-800:] if raw else "未知内核错误"

    @staticmethod
    def _read_log_tail(path: str, limit: int = 65536) -> str:
        try:
            with open(path, 'rb') as f:
                f.seek(0, os.SEEK_END)
                size = f.tell()
                f.seek(max(0, size - limit))
                data = f.read()
            return data.decode('utf-8', errors='replace')
        except OSError:
            return ''

    def _run_core_subprocess(self, cmd, timeout_s: float, log_dir: str):
        """运行内核命令并登记进程；返回 (rc, stdout, stderr, timed_out, cancelled)。"""
        cflags = 0x08000000 if sys.platform == 'win32' else 0
        out_file = None
        err_file = None
        out_path = ''
        err_path = ''
        proc = None
        try:
            out_file = tempfile.NamedTemporaryFile(prefix='core_out_', suffix='.log', dir=log_dir, delete=False)
            out_path = out_file.name
            err_file = tempfile.NamedTemporaryFile(prefix='core_err_', suffix='.log', dir=log_dir, delete=False)
            err_path = err_file.name
            try:
                proc = subprocess.Popen(
                    cmd,
                    stdout=out_file,
                    stderr=err_file,
                    creationflags=cflags,
                    start_new_session=(sys.platform != 'win32'),
                )
            except OSError as exc:
                return -1, '', f'内核启动失败: {exc}', False, False
            finally:
                if out_file is not None:
                    out_file.close()
                    out_file = None
                if err_file is not None:
                    err_file.close()
                    err_file = None
            self._register_proc(proc)
            deadline = time.perf_counter() + timeout_s
            timed_out = False
            cancelled = False
            while proc.poll() is None:
                if self._stop_flag:
                    cancelled = True
                    break
                remaining = deadline - time.perf_counter()
                if remaining <= 0:
                    timed_out = True
                    break
                try:
                    proc.wait(timeout=min(0.05, remaining))
                except subprocess.TimeoutExpired:
                    pass
            # stop() 会直接终止已登记进程，进程可能先于循环条件退出；
            # 此时仍应向上层报告“已取消”，而不是普通退出。
            if self._stop_flag:
                cancelled = True
            if timed_out or cancelled:
                self._kill_proc(proc)
            try:
                proc.wait(timeout=1)
            except Exception:
                pass
            return (
                proc.returncode if proc.returncode is not None else -1,
                self._read_log_tail(out_path),
                self._read_log_tail(err_path),
                timed_out,
                cancelled,
            )
        finally:
            if out_file is not None:
                try:
                    out_file.close()
                except OSError:
                    pass
            if err_file is not None:
                try:
                    err_file.close()
                except OSError:
                    pass
            if proc is not None:
                self._unregister_proc(proc)
            for path in (out_path, err_path):
                if not path:
                    continue
                try:
                    os.remove(path)
                except OSError:
                    pass

    def _build_probe_config(self, core_type, exe_path, probe_dir):
        if core_type == 'mihomo':
            p_mixed, p_listener = get_free_ports(2)
            cfg_path = os.path.join(probe_dir, 'probe.yaml')
            cfg = {
                'mixed-port': p_mixed, 'allow-lan': False, 'mode': 'rule', 'log-level': 'error',
                'proxies': [{'name': 'probe', 'type': 'socks5', 'server': '127.0.0.1', 'port': 1080}],
                'proxy-groups': [{'name': 'TEST', 'type': 'select', 'proxies': ['probe']}],
                'listeners': [{'name': 'in_probe', 'type': 'mixed', 'port': p_listener, 'proxy': 'probe'}],
                'rules': ['MATCH,TEST'],
            }
            with open(cfg_path, 'w', encoding='utf-8') as f:
                yaml.dump(cfg, f, Dumper=_YAML_CDUMPER, allow_unicode=True, sort_keys=False)
            return cfg_path, [exe_path, '-t', '-d', probe_dir, '-f', cfg_path]
        if core_type == 'singbox':
            p_in, p_api = get_free_ports(2)
            cfg_path = os.path.join(probe_dir, 'probe_sb.json')
            rule = {'inbound': ['in_probe'], 'outbound': 'probe'}
            if self._get_singbox_caps(exe_path)['modern']:
                rule['action'] = 'route'
            with open(cfg_path, 'w', encoding='utf-8') as f:
                f.write(_json_dumps_str({
                    'log': {'level': 'error'},
                    'inbounds': [{'type': 'mixed', 'tag': 'in_probe', 'listen': '127.0.0.1',
                                  'listen_port': p_in}],
                    'outbounds': [
                        {'type': 'socks', 'tag': 'probe', 'server': '127.0.0.1', 'server_port': 1080, 'version': '5'},
                        {'type': 'direct', 'tag': 'direct'},
                    ],
                    'route': {'rules': [rule]},
                    'experimental': {'clash_api': {'external_controller': f'127.0.0.1:{p_api}'}},
                }))
            return cfg_path, [exe_path, 'check', '-c', cfg_path]
        cfg_path = os.path.join(probe_dir, 'probe_xray.json')
        with open(cfg_path, 'w', encoding='utf-8') as f:
            f.write(_json_dumps_str({
                'log': {'loglevel': 'none'},
                'inbounds': [{'listen': '127.0.0.1', 'port': get_free_port(), 'protocol': 'http', 'tag': 'in_probe'}],
                'outbounds': [{'tag': 'probe', 'protocol': 'socks',
                               'settings': {'servers': [{'address': '127.0.0.1', 'port': 1080}]}}],
                'routing': {'domainStrategy': 'AsIs',
                            'rules': [{'type': 'field', 'inboundTag': ['in_probe'], 'outboundTag': 'probe'}]},
            }))
        return cfg_path, [exe_path, 'run', '-test', '-c', cfg_path]

    def _ensure_core_env(self, core_type, exe_path, temp_dir):
        """内核环境自检（线程安全）；失败时整任务直接归为环境失败，避免逐节点二分。"""
        with self._env_probe_lock:
            if not exe_path or not os.path.exists(exe_path):
                return (False, f"未找到内核文件: {exe_path}")
            try:
                st = os.stat(exe_path)
                sig = (st.st_mtime_ns, st.st_size)
            except OSError:
                sig = None
            key = (core_type, os.path.abspath(str(exe_path or '')), sig)
            if key in self._env_probe_cache:
                return self._env_probe_cache[key]
            probe_dir = os.path.join(temp_dir, 'env_probe')
            try:
                os.makedirs(probe_dir, exist_ok=True)
                _cfg_path, cmd = self._build_probe_config(core_type, exe_path, probe_dir)
            except OSError as exc:
                result = (False, f"环境自检配置写入失败: {exc}")
                return result
            rc, stdout, stderr, timed_out, cancelled = self._run_core_subprocess(cmd, 20.0, probe_dir)
            if cancelled:
                return (False, "环境自检已取消")
            if timed_out:
                result = (False, f"{core_type} 环境自检超时")
            elif rc != 0:
                result = (False, self._format_core_err(stdout, stderr))
            else:
                result = (True, '')
                if core_type == 'xray':
                    self._get_xray_caps(exe_path)
            if result[0]:
                self._env_probe_cache[key] = result
            return result

    def _run_core_check(self, core_type, exe_path, temp_dir, items):
        """返回 (status, detail, invalid_items)。"""
        invalid_items = []
        if core_type == 'mihomo':
            valid_items, proxies, invalid_items = self._build_mihomo_proxies_with_deps(items)
            if invalid_items:
                return 'invalid_items', '', invalid_items
            cfg_path = os.path.join(temp_dir, 'check.yaml')
            first_idx = valid_items[0][0]
            p_mixed, p_api, p_listener = get_free_ports(3)
            cfg = {
                'mixed-port': p_mixed, 'allow-lan': False, 'mode': 'rule', 'log-level': 'error',
                'external-controller': f'127.0.0.1:{p_api}', 'proxies': proxies,
                'proxy-groups': [{'name': 'TEST', 'type': 'select', 'proxies': [f"node_{idx}" for idx, _ in valid_items]}],
                'listeners': [{'name': f'in_{first_idx}', 'type': 'mixed', 'port': p_listener, 'proxy': f'node_{first_idx}'}],
                'rules': ['MATCH,TEST'],
            }
            try:
                with open(cfg_path, 'w', encoding='utf-8') as f:
                    yaml.dump(cfg, f, Dumper=_YAML_CDUMPER, allow_unicode=True, sort_keys=False)
            except OSError as exc:
                return 'env_failed', f"写入临时配置失败: {exc}", []
            cmd = [exe_path, '-t', '-d', temp_dir, '-f', cfg_path]

        elif core_type == 'singbox':
            caps = self._get_singbox_caps(exe_path)
            outbounds, endpoints, invalid_items = self._build_singbox_items(items, caps)
            if invalid_items:
                return 'invalid_items', '', invalid_items
            cfg_path = os.path.join(temp_dir, 'check_sb.json')
            first_idx = items[0][0]
            in_tag = f'in_{first_idx}'
            p_in, p_api = get_free_ports(2)
            rule = {'inbound': [in_tag], 'outbound': f'node_{first_idx}'}
            if caps['modern']:
                rule['action'] = 'route'
            cfg = {
                'log': {'level': 'error'},
                'inbounds': [{'type': 'mixed', 'tag': in_tag, 'listen': '127.0.0.1', 'listen_port': p_in}],
                'outbounds': outbounds + [
                    {'type': 'selector', 'tag': 'TEST', 'outbounds': [f"node_{idx}" for idx, _ in items]},
                    {'type': 'direct', 'tag': 'direct'},
                ],
                'route': {'rules': [rule]},
                'experimental': {'clash_api': {'external_controller': f'127.0.0.1:{p_api}'}},
            }
            if endpoints:
                cfg['endpoints'] = endpoints
            if caps.get('ver_112'):
                # 与 run/probe 配置保持一致，避免部分带域名节点在 check 与运行行为不一致。
                cfg['dns'] = {'servers': [{'type': 'local', 'tag': 'dns-local'}]}
                cfg['route']['default_domain_resolver'] = 'dns-local'
            try:
                with open(cfg_path, 'w', encoding='utf-8') as f:
                    f.write(_json_dumps_str(cfg))
            except OSError as exc:
                return 'env_failed', f"写入临时配置失败: {exc}", []
            cmd = [exe_path, 'check', '-c', cfg_path]

        else:  # xray
            xcaps = self._get_xray_caps(exe_path)
            outbounds = []
            for idx, node in items:
                try:
                    ob = proxy_dict_to_xray_outbound(
                        node['proxy_dict'],
                        f"node_{idx}",
                        self._default_insecure,
                        allow_insecure_field=(xcaps['allow_insecure'] == 'supported'),
                        mkcp_legacy=(xcaps['mkcp_legacy'] == 'supported'),
                    )
                except (TypeError, ValueError) as exc:
                    invalid_items.append((idx, RESULT_CONFIG_INVALID, f"节点字段非法: {exc}"))
                    continue
                except Exception as exc:
                    invalid_items.append((idx, RESULT_ENV_FAILED, f"配置组装异常: {exc}"))
                    continue
                if not ob:
                    invalid_items.append((idx, RESULT_UNSUPPORTED, f"Xray 不支持协议或插件: {node.get('type', '')}"))
                    continue
                outbounds.append(ob)
            if invalid_items:
                return 'invalid_items', '', invalid_items
            cfg_path = os.path.join(temp_dir, 'check_xray.json')
            first_idx = items[0][0]
            in_tag = f'in_{first_idx}'
            cfg = {
                'log': {'loglevel': 'warning'},
                'inbounds': [{'listen': '127.0.0.1', 'port': get_free_port(), 'protocol': 'http', 'tag': in_tag}],
                'outbounds': outbounds + [{'tag': 'direct', 'protocol': 'freedom'}],
                'routing': {'domainStrategy': 'AsIs',
                            'rules': [{'type': 'field', 'inboundTag': [in_tag], 'outboundTag': f'node_{first_idx}'}]},
            }
            try:
                with open(cfg_path, 'w', encoding='utf-8') as f:
                    f.write(_json_dumps_str(cfg))
            except OSError as exc:
                return 'env_failed', f"写入临时配置失败: {exc}", []
            cmd = [exe_path, 'run', '-test', '-c', cfg_path]

        rc, stdout, stderr, timed_out, cancelled = self._run_core_subprocess(cmd, 20.0, temp_dir)
        if cancelled:
            return 'cancelled', '', []
        if timed_out:
            return 'env_failed', f"{core_type} 配置校验超时", []
        if rc != 0:
            return 'config_invalid', self._format_core_err(stdout, stderr), []
        return 'ok', '', []

    def _filter_valid_nodes(self, core_type, exe_path, temp_dir, items, on_invalid, env_errors=None):
        # 多线程二分校验可能从不同分支重复报告同一节点；按原始节点索引保证回调只触发一次。
        callback_lock = threading.Lock()
        reported_ids = set()

        def report_invalid(idx, state, tip):
            with callback_lock:
                if idx in reported_ids:
                    return
                reported_ids.add(idx)
            on_invalid(idx, state, tip)

        if self._stop_flag or not items:
            return []
        pos_map = {idx: pos for pos, (idx, _node) in enumerate(items)}
        
        if core_type == 'xray':
            xray_caps = self._get_xray_caps(exe_path)
            supported = {'vmess', 'vless', 'trojan', 'ss', 'socks5', 'socks', 'wireguard', 'hysteria2', 'http', 'https', 'masque'}
            supported_nets = {'', 'tcp', 'raw', 'ws', 'grpc', 'h2', 'http', 'httpupgrade', 'xhttp', 'kcp', 'mkcp', 'xdrive'}
            xray_legacy_ss = {
                'aes-128-cfb', 'aes-192-cfb', 'aes-256-cfb', 'aes-192-gcm',
                'aes-128-ctr', 'aes-192-ctr', 'aes-256-ctr',
                'aes-128-ofb', 'aes-192-ofb', 'aes-256-ofb',
                'chacha20', 'chacha20-ietf', 'xchacha20',
                'rc4', 'rc4-md5', 'rc4-md5-6', 'salsa20',
                'bf-cfb', 'cast5-cfb', 'des-cfb', 'idea-cfb', 'seed-cfb',
                'camellia-128-cfb', 'camellia-192-cfb', 'camellia-256-cfb',
                'sm4-gcm', 'sm4-cfb', 'sm4-ctr', 'sm4-ofb', 'table',
            }
            clean = []
            for idx, node in items:
                p = node['proxy_dict']
                ntype = node['type']
                net = str(p.get('network', 'tcp')).lower()
                if ntype not in supported:
                    report_invalid(idx, RESULT_UNSUPPORTED,
                                   f"Xray 模式暂未适配 {ntype.upper()} 协议，请用 Mihomo/sing-box 测试")
                elif ntype == 'hysteria2' and xray_caps['hysteria2'] == 'unsupported':
                    report_invalid(idx, RESULT_UNSUPPORTED,
                                   "当前 Xray 内核版本不支持 Hysteria2（需 26.1.23+），请升级 Xray 或换用 Mihomo/sing-box 测试")
                elif ntype == 'hysteria2' and p.get('obfs') and str(p['obfs']).lower() != 'salamander':
                    report_invalid(idx, RESULT_UNSUPPORTED,
                                   f"Xray 模式暂不支持 {p.get('obfs')} 混淆的 Hysteria2，请用 Mihomo/sing-box 测试")
                elif net == 'xdrive' and ntype != 'vless':
                    report_invalid(idx, RESULT_UNSUPPORTED, "XDRIVE 传输仅支持 VLESS 协议")
                elif net == 'xdrive' and xray_caps.get('xdrive') == 'unsupported':
                    report_invalid(idx, RESULT_UNSUPPORTED,
                                   "当前 Xray 内核不支持 XDRIVE（需 26.10.10+），请升级 Xray 内核")
                elif net == 'xdrive' and str(p.get('encryption') or '').lower() in ('', 'none'):
                    report_invalid(idx, RESULT_CONFIG_INVALID,
                                   "XDRIVE 必须启用 VLESS encryption（不能为 none），请重新获取节点")
                elif net == 'xdrive' and not (
                    isinstance(p.get('xdrive-opts'), dict) and p['xdrive-opts'].get('service')
                ):
                    report_invalid(idx, RESULT_CONFIG_INVALID,
                                   "XDRIVE 缺少 service/remoteFolder 等 xdriveSettings 参数")
                elif ntype == 'ss' and p.get('plugin'):
                    report_invalid(idx, RESULT_UNSUPPORTED, "Xray 模式暂未适配带 plugin 的 SS 节点")
                elif ntype == 'ss' and str(p.get('cipher', '')).lower() in xray_legacy_ss:
                    report_invalid(idx, RESULT_UNSUPPORTED,
                                   f"Xray 不支持旧版 SS 加密 ({p.get('cipher')})，请用 Mihomo/sing-box 测试")
                elif p.get('reality-opts') and net not in ('', 'tcp', 'raw', 'xhttp', 'grpc'):
                    report_invalid(idx, RESULT_UNSUPPORTED,
                                   f"Xray 内核的 REALITY 仅支持 TCP/XHTTP/gRPC，不支持 {net.upper()} 传输")
                elif ntype != 'hysteria2' and net == 'h2' and xray_caps['h2'] == 'unsupported':
                    report_invalid(idx, RESULT_UNSUPPORTED,
                                   "当前 Xray 内核已移除 HTTP(h2) 传输，请换用 Mihomo/sing-box 测试")
                elif ntype != 'hysteria2' and net not in supported_nets:
                    report_invalid(idx, RESULT_UNSUPPORTED, f"Xray 模式暂未适配 {net} 传输")
                elif p.get('dialer-proxy'):
                    report_invalid(idx, RESULT_UNSUPPORTED, "Xray 模式暂未适配 dialer-proxy 链式代理，请用 Mihomo 内核测试")
                else:
                    clean.append((idx, node))
            items = clean
            if not items:
                return []
        else:
            sb_caps = self._get_singbox_caps(exe_path) if core_type == 'singbox' else None
            supported_stream_nets = {'', 'tcp', 'raw', 'ws', 'grpc', 'h2', 'http', 'httpupgrade', 'xhttp', 'kcp', 'mkcp', 'quic'}
            clean = []
            for idx, node in items:
                p = node['proxy_dict']
                ntype = node['type']
                net = str(p.get('network', 'tcp')).lower()
                if net == 'xdrive':
                    report_invalid(idx, RESULT_UNSUPPORTED,
                                   f"官方 {core_type} 内核不支持 XDRIVE，请切换 Xray(26.10.10+) 内核测试")
                elif ntype in ('vmess', 'vless', 'trojan') and net not in supported_stream_nets:
                    report_invalid(idx, RESULT_UNSUPPORTED, f"{core_type} 内核暂未适配 {net} 传输")
                elif core_type == 'mihomo':
                    if ntype == 'naive':
                        report_invalid(idx, RESULT_UNSUPPORTED,
                                       "Mihomo 内核不支持 Naive 协议，请换用 sing-box(1.13+ 含 with_naive_outbound) 测试")
                    elif net == 'quic':
                        report_invalid(idx, RESULT_UNSUPPORTED, "Mihomo 内核不支持 V2Ray QUIC 传输")
                    elif net in ('kcp', 'mkcp') and ntype != 'vmess':
                        report_invalid(idx, RESULT_UNSUPPORTED, "Mihomo 仅 VMess 支持 mKCP 传输，VLESS/Trojan 不支持")
                    else:
                        clean.append((idx, node))
                else:
                    if net in ('kcp', 'mkcp'):
                        report_invalid(idx, RESULT_UNSUPPORTED, "sing-box 内核不支持 mKCP 传输")
                    elif net == 'http':
                        report_invalid(idx, RESULT_UNSUPPORTED,
                                       "sing-box 不支持 Mihomo 的 TCP HTTP 伪装(network=http)，请换用 Mihomo 或 Xray 内核测试")
                    elif net == 'xhttp':
                        report_invalid(idx, RESULT_UNSUPPORTED,
                                       "sing-box 内核暂不支持 xhttp 传输，请换用 Mihomo(v1.19.22+) 或 Xray 内核测试")
                    elif ntype == 'vless' and p.get('encryption') and str(p['encryption']).lower() != 'none':
                        report_invalid(idx, RESULT_UNSUPPORTED,
                                       "sing-box 内核暂不支持 VLESS 原生加密，请换用 Mihomo(v1.19.34+) 或 Xray 内核测试")
                    elif ntype == 'anytls' and not sb_caps['ver_112']:
                        report_invalid(idx, RESULT_UNSUPPORTED,
                                       "当前 sing-box 版本不支持 AnyTLS（需 1.12.0+），或换用 Mihomo 测试")
                    elif ntype == 'hysteria2' and p.get('obfs'):
                        obfs_type = str(p['obfs']).strip().lower()
                        if obfs_type not in ('', 'none') and (
                            obfs_type not in ('salamander', 'gecko')
                            or not str(p.get('obfs-password') or '').strip()
                        ):
                            report_invalid(idx, RESULT_UNSUPPORTED,
                                           "sing-box 不支持该 Hysteria2 混淆类型或缺少混淆密码，请换用 Mihomo 测试")
                    elif ntype == 'snell' and not sb_caps['snell']:
                        report_invalid(idx, RESULT_UNSUPPORTED,
                                       "当前 sing-box 版本不支持 Snell（需 1.14.0+），或换用 Mihomo 测试")
                    elif ntype == 'naive' and not sb_caps['naive']:
                        report_invalid(idx, RESULT_UNSUPPORTED,
                                       "当前 sing-box 未启用 with_naive_outbound 或版本低于 1.13.0，不支持 Naive 协议")
                    elif ntype == 'masque' and (not sb_caps.get('masque', False) or p.get('private-key')):
                        report_invalid(idx, RESULT_UNSUPPORTED,
                                       "sing-box masque-client 不支持 WARP 密钥认证，请换用 Mihomo 测试" if p.get('private-key')
                                       else "当前 sing-box 版本过低，不支持 MASQUE 协议（需 1.15.0+）")
                    elif p.get('dialer-proxy'):
                        report_invalid(idx, RESULT_UNSUPPORTED, "sing-box 模式暂未适配 dialer-proxy 链式代理，请用 Mihomo 内核测试")
                    else:
                        clean.append((idx, node))
            items = clean
            if not items:
                return []

        # Mihomo 链式前置预检：先按去重后的前置节点单独校验，避免坏前置导致数百个二跳节点重复二分
        if core_type == 'mihomo':
            all_nodes = getattr(self, 'nodes', None)
            lookup = self._get_chain_lookup()
            chain_valid, dep_indices, dep_map, chain_invalid = _resolve_chain_for_batch(items, all_nodes, lookup=lookup)
            for bad_idx, st, tip in chain_invalid:
                report_invalid(bad_idx, st, tip)
            items = chain_valid
            if not items:
                return []

            if dep_indices:
                dep_fail_map = {}
                dep_check_items = []
                for d_idx in dep_indices:
                    d_node = all_nodes[d_idx]
                    reason = self._mihomo_static_unsupported_reason(d_node)
                    if reason:
                        dep_fail_map[d_idx] = (RESULT_UNSUPPORTED, f"前置代理({d_node.get('name', d_idx)})不支持: {reason}")
                    else:
                        dep_check_items.append((d_idx, d_node))

                if dep_check_items:
                    dep_dir = os.path.join(temp_dir, f'chk_deps_{items[0][0]}')
                    os.makedirs(dep_dir, exist_ok=True)

                    def on_dep_invalid(bad_d_idx, st, tip):
                        d_node = all_nodes[bad_d_idx] if 0 <= bad_d_idx < len(all_nodes) else {}
                        dep_fail_map[bad_d_idx] = (st, f"前置代理({d_node.get('name', bad_d_idx)})不可用: {tip}")

                    self._bisect_valid_nodes('mihomo', exe_path, dep_dir, dep_check_items, on_dep_invalid, env_errors)

                if dep_fail_map:
                    kept_items = []
                    for idx, node in items:
                        cur = idx
                        hit_err = None
                        seen_d = set()
                        while cur in dep_map and cur not in seen_d:
                            seen_d.add(cur)
                            cur = dep_map[cur]
                            if cur in dep_fail_map:
                                hit_err = dep_fail_map[cur]
                                break
                        if hit_err is not None:
                            report_invalid(idx, hit_err[0], hit_err[1])
                        else:
                            kept_items.append((idx, node))
                    items = kept_items
                    if not items:
                        return []

        # 快路径：整批一次校验通过直接返回
        status, detail, invalid_items = self._run_core_check(core_type, exe_path, temp_dir, items)
        if status == 'cancelled':
            return []
        if status == 'ok':
            return list(items)
        if status == 'env_failed':
            if env_errors is not None:
                env_errors.append(detail)
            for idx, _ in items:
                report_invalid(idx, RESULT_ENV_FAILED, detail)
            return []
        if invalid_items:
            bad_idx = set()
            for idx, state, tip in invalid_items:
                bad_idx.add(idx)
                report_invalid(idx, state, tip)
                if state == RESULT_ENV_FAILED and env_errors is not None:
                    env_errors.append(tip)
            items = [(idx, node) for idx, node in items if idx not in bad_idx]
            if not items:
                return []

        # 慢路径：拆成每 80 个一组，4 线程并行二分排查
        chunks = [items[i:i + 80] for i in range(0, len(items), 80)]
        valid = []
        pool = ThreadPoolExecutor(max_workers=min(4, len(chunks)))
        try:
            futs = {}
            for ci, chunk in enumerate(chunks):
                cdir = os.path.join(temp_dir, f'chk_chunk_{ci}_{chunk[0][0]}')
                os.makedirs(cdir, exist_ok=True)
                futs[pool.submit(self._bisect_valid_nodes, core_type, exe_path, cdir, chunk, report_invalid, env_errors)] = chunk
            for fut in as_completed(futs):
                chunk = futs[fut]
                if self._stop_flag:
                    break
                try:
                    valid.extend(fut.result())
                except Exception as exc:
                    if self._stop_flag:
                        break
                    err_msg = _format_worker_exception(exc, "节点校验异常: ")
                    if env_errors is not None:
                        env_errors.append(err_msg)
                    for idx, _ in chunk:
                        report_invalid(idx, RESULT_ENV_FAILED, err_msg)
        finally:
            pool.shutdown(wait=True, cancel_futures=True)
        valid.sort(key=lambda item: pos_map.get(item[0], 0))
        return valid

    def _bisect_valid_nodes(self, core_type, exe_path, temp_dir, items, on_invalid, env_errors=None):
        if self._stop_flag or not items:
            return []
        status, detail, invalid_items = self._run_core_check(core_type, exe_path, temp_dir, items)
        if status == 'cancelled':
            return []
        if status == 'ok':
            return list(items)
        if status == 'env_failed':
            if env_errors is not None:
                env_errors.append(detail)
            for idx, _ in items:
                on_invalid(idx, RESULT_ENV_FAILED, detail)
            return []
        if invalid_items:
            bad_idx = set()
            for idx, state, tip in invalid_items:
                bad_idx.add(idx)
                on_invalid(idx, state, tip)
                if state == RESULT_ENV_FAILED and env_errors is not None:
                    env_errors.append(tip)
            items = [(idx, node) for idx, node in items if idx not in bad_idx]
            if not items:
                return []
            return self._bisect_valid_nodes(core_type, exe_path, temp_dir, items, on_invalid, env_errors)
        if len(items) == 1:
            node = items[0][1]
            p = node.get('proxy_dict', {})
            net = str(p.get('network', '')).lower()
            enc = str(p.get('encryption', '')).lower()
            dlow = detail.lower()
            if core_type == 'mihomo' and net == 'xhttp' and 'xhttp' in dlow:
                on_invalid(items[0][0], RESULT_UNSUPPORTED,
                           f"当前 Mihomo 内核不支持 xhttp（需 v1.19.22+）或部分参数不被支持：\n{detail}")
            elif core_type == 'mihomo' and node.get('type') == 'vless' and enc and enc != 'none' and 'encryption' in dlow:
                on_invalid(items[0][0], RESULT_UNSUPPORTED,
                           f"当前 Mihomo 内核不支持 VLESS 原生加密（需新版 Mihomo 如 v1.19.34+），或换用 Xray 内核测试：\n{detail}")
            elif core_type == 'mihomo' and (
                ('unsupport' in dlow and 'proxy type' in dlow) or 'unknown proxy type' in dlow
            ):
                on_invalid(items[0][0], RESULT_UNSUPPORTED,
                           f"当前 Mihomo 内核不支持该协议：\n{detail}")
            elif core_type == 'singbox' and node.get('type') == 'naive' and 'cronet' in dlow:
                on_invalid(items[0][0], RESULT_ENV_FAILED,
                           f"缺少 libcronet 依赖库，请将 libcronet.dll 放到 sing-box.exe 同目录：\n{detail}")
            elif core_type == 'xray' and 'vless without tls or other encryption is prohibited' in dlow:
                on_invalid(items[0][0], RESULT_UNSUPPORTED,
                           f"当前 Xray 内核禁止公网使用无 TLS 且无加密的裸 VLESS，请换用 Mihomo/sing-box 测试：\n{detail}")
            elif core_type == 'xray' and (
                ('http transport' in dlow and 'removed' in dlow)
                or 'migrated to xhttp' in dlow
            ):
                on_invalid(items[0][0], RESULT_UNSUPPORTED,
                           f"当前 Xray 内核已移除 HTTP(h2) 传输，请换用 Mihomo/sing-box 测试：\n{detail}")
            elif core_type == 'xray' and 'unknown cipher method' in dlow:
                cipher = node.get('proxy_dict', {}).get('cipher', '')
                on_invalid(items[0][0], RESULT_UNSUPPORTED,
                           f"Xray 不支持该 SS 加密 ({cipher})，请用 Mihomo/sing-box 测试")
            elif core_type == 'xray' and 'reality only supports' in dlow:
                on_invalid(items[0][0], RESULT_UNSUPPORTED,
                           "Xray 内核的 REALITY 仅支持 TCP/XHTTP/gRPC 传输，不支持当前传输方式")
            else:
                on_invalid(items[0][0], RESULT_CONFIG_INVALID, detail)
            return []
        mid = len(items) // 2
        return (
            self._bisect_valid_nodes(core_type, exe_path, temp_dir, items[:mid], on_invalid, env_errors)
            + self._bisect_valid_nodes(core_type, exe_path, temp_dir, items[mid:], on_invalid, env_errors)
        )

    def _measure_stable_delay(self, measure_once):
        """第1次通了再测第2次求稳；死节点直接判超时，不浪费4倍时间。"""
        if self._stop_flag:
            return -1

        def take_sample():
            if self._stop_flag:
                return None
            try:
                value = measure_once()
                if isinstance(value, (int, float)) and value > 0:
                    return int(value)
            except Exception:
                pass
            return None

        first = take_sample()
        if first is None or self._stop_flag:
            return -1

        second = take_sample()
        if self._stop_flag:
            return first
        if second is None:
            return first

        if abs(first - second) > max(50, min(first, second) * 0.20):
            third = take_sample()
            if third is not None:
                vals = sorted([first, second, third])
                return vals[1]
        return (first + second + 1) // 2

    def _run_clash_api_delay_batch(self, core_type, exe_path, temp_dir, valid_batch,
                                   delay_url, timeout_ms, concurrency, on_result, on_batch_fail):
        cflags = 0x08000000 if sys.platform == 'win32' else 0

        # - Mihomo 下仅 masque/wireguard 走 listeners，其余（含 hysteria/anytls）走 Clash API + unified-delay，
        #   与 Clash Verge 行为一致，自动剥离冷启动与远端 TLS 握手耗时；
        # - sing-box 无 unified-delay，QUIC/AnyTLS 与 L3 隧道统一走 listeners + 5s 预热，避免首包超时误杀
        tunnel_types = ('masque', 'wireguard') if core_type == 'mihomo' else ('masque', 'wireguard', 'hysteria', 'hysteria2', 'tuic', 'anytls')
        def _need_tunnel_warmup(node):
            if node.get('type') in tunnel_types:
                return True
            p = node.get('proxy_dict') if isinstance(node, dict) else None
            return core_type == 'mihomo' and isinstance(p, dict) and bool(p.get('dialer-proxy'))

        tunnel_batch = [(idx, node) for idx, node in valid_batch if _need_tunnel_warmup(node)]
        normal_batch = [(idx, node) for idx, node in valid_batch if not _need_tunnel_warmup(node)]

        for start in range(0, len(tunnel_batch), 80):
            if self._stop_flag:
                break
            sub_batch = tunnel_batch[start:start + 80]
            sub_map = dict(sub_batch)
            ports = get_free_ports(len(sub_batch))
            port_map = {idx: port for (idx, _), port in zip(sub_batch, ports)}

            def on_tunnel_invalid(bad_idx, state, tip, m=sub_map):
                if bad_idx in m:
                    on_batch_fail([(bad_idx, m[bad_idx])], state, tip)

            proc = self._start_bound_core(core_type, exe_path, temp_dir, sub_batch, port_map, on_tunnel_invalid)
            if not proc:
                if not self._stop_flag and sub_batch:
                    on_batch_fail(sub_batch, RESULT_ENV_FAILED, self._get_last_bound_err() or f"{core_type} 隧道节点监听端口启动超时")
                continue
            try:
                expect_204 = 'generate_204' in str(delay_url or '').lower()

                def test_tunnel_one(idx, pm=port_map, sm=sub_map, expect_204=expect_204):
                    if self._stop_flag or idx not in pm:
                        return idx, -1, ""
                    port = pm[idx]
                    proxies = {'http': f'http://127.0.0.1:{port}', 'https': f'http://127.0.0.1:{port}'}
                    sess = self._get_thread_session()
                    warmup_timeout = max(timeout_ms / 1000.0, 5.0)
                    dl_timeout = max(timeout_ms / 1000.0, 3.0)
                    last_err = [""]

                    # 1. 预热建连（不计入延迟，消除冷启动握手误判）
                    try:
                        with sess.get(delay_url, proxies=proxies, timeout=warmup_timeout) as r:
                            bad = (r.status_code != 204) if expect_204 else (r.status_code >= 400)
                            if bad:
                                last_err[0] = f"预热 HTTP {r.status_code}"
                                return idx, -1, last_err[0]
                    except Exception as exc:
                        last_err[0] = f"预热失败: {exc}"
                        return idx, -1, last_err[0]

                    # 2. 复用长连接测纯往返延迟
                    def measure_once():
                        try:
                            t0 = time.perf_counter()
                            with sess.get(delay_url, proxies=proxies, timeout=dl_timeout) as r:
                                cost = int((time.perf_counter() - t0) * 1000)
                                ok = (r.status_code == 204) if expect_204 else (r.status_code < 400)
                                if ok:
                                    last_err[0] = ""
                                    return max(1, cost)
                                last_err[0] = f"HTTP {r.status_code}"
                                return -1
                        except Exception as exc:
                            last_err[0] = f"测延迟请求失败: {exc}"
                            return -1

                    delay = self._measure_stable_delay(measure_once)
                    if delay <= 0 and last_err[0]:
                        dp_name = str((sm[idx].get('proxy_dict') or {}).get('dialer-proxy') or '').strip()
                        if dp_name:
                            last_err[0] = f"[前置: {dp_name}] {last_err[0]}"
                    return idx, delay, ("" if delay > 0 else last_err[0])

                self._run_sliding_window_items(
                    sub_batch, min(concurrency, len(sub_batch)), test_tunnel_one, on_result
                )
            finally:
                self._kill_proc(proc)

        if not normal_batch or self._stop_flag:
            return
        valid_batch = normal_batch

        if core_type == 'mihomo':
            mixed_port, api_port = get_free_ports(2)
            cfg_path = os.path.join(temp_dir, 'config.yaml')
            proxies = [sanitize_mihomo_proxy(node['proxy_dict'], f"node_{idx}", self._default_insecure) for idx, node in valid_batch]
            cfg = {
                'mixed-port': mixed_port, 'allow-lan': False, 'mode': 'rule',
                'log-level': 'debug' if getattr(self, '_diagnostic_dir', None) else 'error',
                'unified-delay': True, 'tcp-concurrent': True,
                'external-controller': f'127.0.0.1:{api_port}', 'proxies': proxies,
                'proxy-groups': [{'name': 'TEST', 'type': 'select', 'proxies': [f"node_{idx}" for idx, _ in valid_batch]}],
                'rules': ['MATCH,TEST']
            }
            with open(cfg_path, 'w', encoding='utf-8') as f:
                yaml.dump(cfg, f, Dumper=_YAML_CDUMPER, allow_unicode=True, sort_keys=False)
            cmd = [exe_path, '-d', temp_dir, '-f', cfg_path]
        else:
            api_port = get_free_port()
            cfg_path = os.path.join(temp_dir, 'sb.json')
            caps = self._get_singbox_caps(exe_path)
            outbounds, endpoints, invalid_items = self._build_singbox_items(valid_batch, caps)
            if invalid_items:
                valid_batch, failed_items = self._partition_singbox_build_items(valid_batch, invalid_items)
                self._report_singbox_build_failures(
                    failed_items,
                    lambda idx, node, state, tip: on_batch_fail([(idx, node)], state, tip),
                    lambda: self._stop_flag,
                )
                if not valid_batch:
                    return
            outbounds.append({'type': 'selector', 'tag': 'TEST', 'outbounds': [f"node_{idx}" for idx, _ in valid_batch]})
            outbounds.append({'type': 'direct', 'tag': 'direct'})
            cfg = {
                'log': {'level': 'error'}, 'outbounds': outbounds,
                'experimental': {'clash_api': {'external_controller': f'127.0.0.1:{api_port}'}}
            }
            if caps.get('ver_112'):
                cfg['dns'] = {'servers': [{'type': 'local', 'tag': 'dns-local'}]}
                cfg['route'] = {'default_domain_resolver': 'dns-local'}
            if endpoints:
                cfg['endpoints'] = endpoints
            with open(cfg_path, 'w', encoding='utf-8') as f:
                f.write(_json_dumps_str(cfg))
            cmd = [exe_path, 'run', '-c', cfg_path]

        diagnostic_log = None
        if core_type == 'mihomo' and getattr(self, '_diagnostic_dir', None):
            try:
                os.makedirs(self._diagnostic_dir, exist_ok=True)
                diagnostic_prefix = f"mihomo-{self._diagnostic_label}-{api_port}"
                diagnostic_log = open(
                    os.path.join(self._diagnostic_dir, diagnostic_prefix + ".log"),
                    "w", encoding="utf-8", errors="replace",
                )
                shutil.copy2(
                    cfg_path,
                    os.path.join(self._diagnostic_dir, diagnostic_prefix + ".yaml"),
                )
            except OSError as exc:
                if diagnostic_log:
                    diagnostic_log.close()
                    diagnostic_log = None
                print(f"[Mihomo 诊断] 无法创建日志文件：{exc}", flush=True)

        try:
            proc = subprocess.Popen(
                cmd,
                stdout=diagnostic_log if diagnostic_log else subprocess.DEVNULL,
                stderr=subprocess.STDOUT if diagnostic_log else subprocess.DEVNULL,
                creationflags=cflags,
                start_new_session=(sys.platform != 'win32'),
            )
        except OSError as exc:
            if diagnostic_log:
                diagnostic_log.close()
            if not self._stop_flag:
                on_batch_fail(valid_batch, RESULT_ENV_FAILED, f"内核启动失败: {exc}")
            return

        self._register_proc(proc)
        try:
            api_base = f"http://127.0.0.1:{api_port}"
            if not wait_http_api_ready(self._get_thread_session(), api_base, proc, lambda: self._stop_flag, 10.0):
                if self._stop_flag:
                    return
                # Mihomo exits immediately when any single proxy makes the full
                # configuration invalid (for example malformed VLESS ML-KEM).
                # Isolate the offending node by recursively bisecting only when
                # the process actually exited; a live process with an unavailable
                # API remains an environment failure and must not trigger a storm.
                if core_type == 'mihomo' and proc.poll() is not None:
                    exit_code = proc.returncode
                    self._kill_proc(proc)
                    if len(valid_batch) > 1:
                        middle = len(valid_batch) // 2
                        print(
                            f"[Mihomo 启动隔离] 进程退出码 {exit_code}，"
                            f"{len(valid_batch)} 个节点拆分为 "
                            f"{middle}+{len(valid_batch) - middle}",
                            flush=True,
                        )
                        self._run_clash_api_delay_batch(
                            core_type, exe_path, temp_dir, valid_batch[:middle],
                            delay_url, timeout_ms, concurrency, on_result, on_batch_fail
                        )
                        if not self._stop_flag:
                            self._run_clash_api_delay_batch(
                                core_type, exe_path, temp_dir, valid_batch[middle:],
                                delay_url, timeout_ms, concurrency, on_result, on_batch_fail
                            )
                    else:
                        on_batch_fail(
                            valid_batch, RESULT_CONFIG_INVALID,
                            f"Mihomo 拒绝单节点配置（进程退出码 {exit_code}）"
                        )
                    return
                on_batch_fail(valid_batch, RESULT_ENV_FAILED, "内核或 API 启动超时")
                return

            node_type_map = {idx: str(node.get('type', '')).lower() for idx, node in valid_batch}
            expect_204 = 'generate_204' in str(delay_url or '').lower()

            def test_one(idx):
                if self._stop_flag:
                    return idx, -1, ""
                sess = self._get_thread_session()
                last_err = [""]
                # Hysteria/AnyTLS/TUIC 在 Mihomo unified-delay 下首轮冷启动+远端TLS通常需要 2.5~4.7s，
                # 单独放宽到至少 5.2s，避免在 2000ms 下被误杀；普通协议仍严格按用户 timeout_ms 淘汰
                req_timeout_ms = max(timeout_ms, 5200) if (
                    core_type == 'mihomo' and node_type_map.get(idx) in ('hysteria', 'hysteria2', 'tuic', 'anytls')
                ) else timeout_ms

                def measure_once():
                    try:
                        req_params = {'timeout': req_timeout_ms, 'url': delay_url}
                        if core_type == 'mihomo' and expect_204:
                            req_params['expected'] = '204'
                        r = sess.get(
                            f"{api_base}/proxies/node_{idx}/delay",
                            params=req_params,
                            timeout=(req_timeout_ms / 1000.0) + 2
                        )
                    except requests.exceptions.RequestException as exc:
                        last_err[0] = f"Clash API 请求异常: {exc}"
                        return -1
                    try:
                        if r.status_code != 200:
                            try:
                                msg = r.json().get('message') or r.text
                            except Exception:
                                msg = r.text
                            msg = str(msg or '').strip()[:300]
                            last_err[0] = f"HTTP {r.status_code}: {msg}" if msg else f"HTTP {r.status_code}"
                            return -1
                        delay = int(r.json().get('delay', -1))
                        if delay > 0:
                            last_err[0] = ""
                            return delay
                        last_err[0] = "内核返回无效延迟值"
                        return -1
                    finally:
                        r.close()

                # Mihomo 已开启 unified-delay: True，单次 API 调用内部已剔除握手耗时，
                # 与 Clash Verge 一样只调用 1 次即可，避免 2~3 轮重复握手导致总耗时翻倍
                delay = measure_once() if core_type == 'mihomo' else self._measure_stable_delay(measure_once)
                return idx, delay, ("" if delay > 0 else last_err[0])

            self._run_sliding_window_items(valid_batch, concurrency, test_one, on_result)
        finally:
            self._kill_proc(proc)
            if diagnostic_log:
                try:
                    diagnostic_log.flush()
                    diagnostic_log.close()
                except OSError:
                    pass

    def _run_xray_delay_batch(self, exe_path, temp_dir, valid_batch,
                              delay_url, timeout_ms, concurrency, on_result, on_batch_fail):
        xcaps = self._get_xray_caps(exe_path)
        ports = get_free_ports(len(valid_batch))
        inbounds, outbounds, rules, port_map = [], [], [], {}
        built_batch, skipped_batch, built_ports = [], [], []
        for (idx, node), port in zip(valid_batch, ports):
            try:
                ob = proxy_dict_to_xray_outbound(
                    node['proxy_dict'],
                    f"out_{idx}",
                    self._default_insecure,
                    allow_insecure_field=(xcaps['allow_insecure'] == 'supported'),
                    mkcp_legacy=(xcaps['mkcp_legacy'] == 'supported'),
                )
            except (TypeError, ValueError) as exc:
                on_result(idx, -1, f"节点字段非法: {exc}")
                continue
            except Exception as exc:
                on_result(idx, -1, f"配置组装异常: {exc}")
                continue
            if not ob:
                skipped_batch.append((idx, node))
                continue
            in_tag, out_tag = f"in_{idx}", f"out_{idx}"
            inbounds.append({'listen': '127.0.0.1', 'port': port, 'protocol': 'http', 'tag': in_tag})
            outbounds.append(ob)
            rules.append({'type': 'field', 'inboundTag': [in_tag], 'outboundTag': out_tag})
            port_map[idx] = port
            built_batch.append((idx, node))
            built_ports.append(port)

        if skipped_batch:
            on_batch_fail(skipped_batch, RESULT_UNSUPPORTED, "Xray 不支持该节点或缺少必要字段")
        if not built_batch:
            return

        cfg_path = os.path.join(temp_dir, 'xray.json')
        with open(cfg_path, 'w', encoding='utf-8') as f:
            f.write(_json_dumps_str({'log': {'loglevel': 'none'}, 'inbounds': inbounds, 'outbounds': outbounds,
                                     'routing': {'domainStrategy': 'AsIs', 'rules': rules}}))

        cflags = 0x08000000 if sys.platform == 'win32' else 0
        try:
            proc = subprocess.Popen(
                [exe_path, 'run', '-c', cfg_path],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=cflags,
                start_new_session=(sys.platform != 'win32'),
            )
        except OSError as exc:
            if not self._stop_flag:
                on_batch_fail(built_batch, RESULT_ENV_FAILED, f"Xray 启动失败: {exc}")
            return

        self._register_proc(proc)
        try:
            if not wait_all_ports_ready(built_ports, proc, lambda: self._stop_flag, 6.0):
                if not self._stop_flag:
                    on_batch_fail(built_batch, RESULT_ENV_FAILED, "Xray 端口监听启动超时")
                return

            proxy_dict_map = {idx: node.get('proxy_dict', {}) for idx, node in built_batch}
            expect_204 = 'generate_204' in str(delay_url or '').lower()

            def test_one(idx):
                if self._stop_flag:
                    return idx, -1, ""
                port = port_map[idx]
                proxies = {'http': f'http://127.0.0.1:{port}', 'https': f'http://127.0.0.1:{port}'}
                sess = self._get_thread_session()
                warmup_timeout = max(timeout_ms / 1000.0, 5.0)
                req_timeout = max(timeout_ms / 1000.0, 3.0)
                last_err = [""]

                def _insecure_hint():
                    p_dict = proxy_dict_map.get(idx, {})
                    ntype = str(p_dict.get('type', '')).lower()
                    if ntype in ('http', 'https'):
                        return "（提示：Xray 出站暂不支持对远端 HTTP 代理建立 CONNECT 隧道，测 HTTP 代理请使用 Mihomo）"
                    if (
                        xcaps.get('allow_insecure') == 'unsupported'
                        and p_dict.get('skip-cert-verify', self._default_insecure)
                        and not p_dict.get('x-pcs')
                    ):
                        return "（提示：Xray 出站握手失败；若节点为自签证书且无 pinSHA256 会被当前 Xray 拒绝，也可能是 UDP/QUIC 丢包或超时）"
                    return ""

                # 1. 先预热建连（不计入延迟，消除冷启动误判）
                try:
                    with sess.get(delay_url, proxies=proxies, timeout=warmup_timeout) as r:
                        bad = (r.status_code != 204) if expect_204 else (r.status_code >= 400)
                        if bad:
                            hint = _insecure_hint() if r.status_code in (502, 503) else ""
                            last_err[0] = f"预热 HTTP {r.status_code}{hint}"
                            return idx, -1, last_err[0]
                except Exception as exc:
                    last_err[0] = f"预热失败: {exc}{_insecure_hint()}"
                    return idx, -1, last_err[0]

                # 2. 复用连接池长连接测纯往返延迟
                def measure_once():
                    try:
                        t0 = time.perf_counter()
                        with sess.get(delay_url, proxies=proxies, timeout=req_timeout) as r:
                            cost = int((time.perf_counter() - t0) * 1000)
                            ok = (r.status_code == 204) if expect_204 else (r.status_code < 400)
                            if ok:
                                last_err[0] = ""
                                return max(1, cost)
                            last_err[0] = f"HTTP {r.status_code}"
                            return -1
                    except Exception as exc:
                        last_err[0] = f"测延迟请求失败: {exc}"
                        return -1

                delay = self._measure_stable_delay(measure_once)
                return idx, delay, ("" if delay > 0 else last_err[0])

            self._run_sliding_window_items(built_batch, concurrency, test_one, on_result)
        finally:
            self._kill_proc(proc)

    def _run_sliding_window_items(self, valid_batch, concurrency, test_one, on_result):
        concurrency = max(1, int(concurrency))
        scope = _ScopedSessionPool(16)
        pool = ThreadPoolExecutor(
            max_workers=concurrency,
            initializer=lambda sc: setattr(self._tls_local, 'session_scope', sc),
            initargs=(scope,),
        )
        in_flight = {}
        try:
            it = iter(valid_batch)
            for _ in range(concurrency * 2):
                item = next(it, None)
                if item is None or self._stop_flag:
                    break
                in_flight[pool.submit(test_one, item[0])] = item[0]

            while in_flight and not self._stop_flag:
                done_futs, _ = wait(in_flight.keys(), return_when=FIRST_COMPLETED)
                for fut in done_futs:
                    idx = in_flight.pop(fut)
                    if self._stop_flag:
                        break
                    err_tip = ""
                    try:
                        res = fut.result()
                        if isinstance(res, tuple) and len(res) >= 3:
                            idx, delay, err_tip = res[0], res[1], res[2]
                        else:
                            idx, delay = res[0], res[1]
                    except Exception as exc:
                        delay = -1
                        err_tip = str(exc)
                    on_result(idx, delay, err_tip)
                    nxt = next(it, None)
                    if nxt is not None and not self._stop_flag:
                        in_flight[pool.submit(test_one, nxt[0])] = nxt[0]
        finally:
            if self._stop_flag:
                for f in list(in_flight.keys()):
                    f.cancel()
            pool.shutdown(wait=True, cancel_futures=True)
            scope.close_all()

    def _start_bound_core(self, core_type, exe_path, temp_dir, valid_batch, port_map, on_invalid=None):
        cflags = 0x08000000 if sys.platform == 'win32' else 0
        self._set_last_bound_err("")
        last_tail = ""

        # 先准备一次性不会因端口变化而重算的数据（sing-box 若剔除无效节点会缩减 valid_batch）
        for attempt in range(3):
            if self._stop_flag or not valid_batch:
                return None

            # 第 2、3 次重试时重新分配空闲端口（原位更新 port_map，保证所有调用方共享新端口）
            if attempt > 0:
                new_ports = get_free_ports(len(valid_batch))
                port_map.clear()
                port_map.update({idx: port for (idx, _), port in zip(valid_batch, new_ports)})

            if core_type == 'mihomo':
                chain_valid, proxies, chain_invalid = self._build_mihomo_proxies_with_deps(valid_batch)
                if chain_invalid:
                    if on_invalid is not None:
                        for bad_idx, st, tip in chain_invalid:
                            on_invalid(bad_idx, st, tip)
                    valid_batch[:] = chain_valid
                    self._retain_ports_for_items(valid_batch, port_map)
                    if not valid_batch:
                        return None
                    _, proxies, _ = self._build_mihomo_proxies_with_deps(valid_batch)
                listeners = [
                    {'name': f"in_{idx}", 'type': 'mixed', 'port': port_map[idx], 'proxy': f"node_{idx}"}
                    for idx, _ in valid_batch
                ]
                cfg_path = os.path.join(temp_dir, 'run.yaml')
                with open(cfg_path, 'w', encoding='utf-8') as f:
                    yaml.dump({
                        'allow-lan': False, 'mode': 'rule', 'log-level': 'error',
                        'proxies': proxies, 'listeners': listeners, 'rules': ['MATCH,DIRECT']
                    }, f, Dumper=_YAML_CDUMPER, allow_unicode=True, sort_keys=False)
                cmd = [exe_path, '-d', temp_dir, '-f', cfg_path]

            elif core_type == 'singbox':
                caps = self._get_singbox_caps(exe_path)
                outbounds, endpoints, invalid_items = self._build_singbox_items(valid_batch, caps)
                if invalid_items:
                    valid_batch[:], failed_items = self._partition_singbox_build_items(valid_batch, invalid_items)
                    if on_invalid is not None:
                        self._report_singbox_build_failures(
                            failed_items,
                            lambda idx, _node, state, tip: on_invalid(idx, state, tip),
                            lambda: self._stop_flag,
                        )
                    self._retain_ports_for_items(valid_batch, port_map)
                    if not valid_batch:
                        return None
                inbounds, rules = [], []
                dns_servers = [{'type': 'local', 'tag': 'dns-local'}] if caps.get('ver_112') else []
                for idx, node in valid_batch:
                    in_tag, out_tag = f"in_{idx}", f"node_{idx}"
                    inbounds.append({'type': 'mixed', 'tag': in_tag, 'listen': '127.0.0.1', 'listen_port': port_map[idx]})
                    if caps.get('ver_112') and node.get('type') in ('wireguard', 'masque'):
                        dns_tag = f"dns_{idx}"
                        dns_servers.append({'type': 'udp', 'tag': dns_tag, 'server': '1.1.1.1', 'detour': out_tag})
                        rules.append({'inbound': [in_tag], 'action': 'resolve', 'server': dns_tag})
                    rule = {'inbound': [in_tag], 'outbound': out_tag}
                    if caps['modern']:
                        rule['action'] = 'route'
                    rules.append(rule)
                outbounds.append({'type': 'direct', 'tag': 'direct'})
                cfg_path = os.path.join(temp_dir, 'run_sb.json')
                cfg = {
                    'log': {'level': 'error'},
                    'inbounds': inbounds,
                    'outbounds': outbounds,
                    'route': {'rules': rules}
                }
                if caps.get('ver_112'):
                    cfg['dns'] = {'servers': dns_servers}
                    cfg['route']['default_domain_resolver'] = 'dns-local'
                if endpoints:
                    cfg['endpoints'] = endpoints
                with open(cfg_path, 'w', encoding='utf-8') as f:
                    f.write(_json_dumps_str(cfg))
                cmd = [exe_path, 'run', '-c', cfg_path]

            else:
                xcaps = self._get_xray_caps(exe_path)
                inbounds, outbounds, rules = [], [], []
                kept_xray, bad_xray = [], []
                for idx, node in valid_batch:
                    try:
                        ob = proxy_dict_to_xray_outbound(
                            node['proxy_dict'],
                            f"out_{idx}",
                            self._default_insecure,
                            allow_insecure_field=(xcaps['allow_insecure'] == 'supported'),
                            mkcp_legacy=(xcaps['mkcp_legacy'] == 'supported'),
                        )
                    except (TypeError, ValueError) as exc:
                        bad_xray.append((idx, RESULT_CONFIG_INVALID, f"节点字段非法: {exc}"))
                        continue
                    except Exception as exc:
                        bad_xray.append((idx, RESULT_ENV_FAILED, f"配置组装异常: {exc}"))
                        continue
                    if not ob:
                        bad_xray.append((idx, RESULT_UNSUPPORTED, f"Xray 不支持协议或插件: {node.get('type', '')}"))
                        continue
                    kept_xray.append((idx, node))
                    in_tag, out_tag = f"in_{idx}", f"out_{idx}"
                    inbounds.append({'listen': '127.0.0.1', 'port': port_map[idx], 'protocol': 'http', 'tag': in_tag})
                    outbounds.append(ob)
                    rules.append({'type': 'field', 'inboundTag': [in_tag], 'outboundTag': out_tag})
                if bad_xray:
                    if on_invalid is not None:
                        for bad_idx, bad_state, bad_tip in bad_xray:
                            on_invalid(bad_idx, bad_state, bad_tip)
                    valid_batch[:] = kept_xray
                    self._retain_ports_for_items(valid_batch, port_map)
                    if not valid_batch:
                        return None
                cfg_path = os.path.join(temp_dir, 'run_xray.json')
                with open(cfg_path, 'w', encoding='utf-8') as f:
                    f.write(_json_dumps_str({'log': {'loglevel': 'error'}, 'inbounds': inbounds, 'outbounds': outbounds,
                                             'routing': {'domainStrategy': 'AsIs', 'rules': rules}}))
                cmd = [exe_path, 'run', '-c', cfg_path]

            log_path = os.path.join(temp_dir, f'bound_core_{attempt}.log')
            proc = None
            try:
                log_fp = open(log_path, 'wb')
            except OSError:
                log_fp = None
            try:
                proc = subprocess.Popen(
                    cmd,
                    stdout=subprocess.DEVNULL,
                    stderr=(log_fp if log_fp is not None else subprocess.DEVNULL),
                    creationflags=cflags,
                    start_new_session=(sys.platform != 'win32'),
                )
            except OSError as exc:
                last_tail = f"进程拉起失败: {exc}"
                proc = None
            finally:
                if log_fp is not None:
                    log_fp.close()

            if proc is None:
                continue

            self._register_proc(proc)
            if wait_all_ports_ready(list(port_map.values()), proc, lambda: self._stop_flag, 6.0):
                return proc

            self._kill_proc(proc)
            tail = self._read_log_tail(log_path, 800).strip()
            if tail:
                last_tail = tail
            try:
                if os.path.exists(log_path):
                    os.remove(log_path)
            except OSError:
                pass

        if not self._stop_flag:
            self._set_last_bound_err(
                f"内核启动或端口监听失败：\n{last_tail}" if last_tail else "内核启动或端口监听超时"
            )
        return None
    
    def _measure_download_detail(self, port, download_url, timeout_ms):
        """建连 5~12 秒、读取 6~12 秒，并保留响应后独立 5.5 秒下载窗口与截断校验。"""
        proxies = {'http': f'http://127.0.0.1:{port}', 'https': f'http://127.0.0.1:{port}'}
        total_bytes = 0
        expected_bytes = None
        has_content_encoding = False
        hit_time_limit = False
        stream_error = ""
        t0 = time.perf_counter()
        t_first_byte = None
        connect_t = min(12.0, max(float(timeout_ms) / 1000.0, 5.0))
        read_t = min(12.0, max(float(timeout_ms) / 1000.0, 6.0))
        sess = self._get_thread_session()
        try:
            with sess.get(
                download_url, proxies=proxies, stream=True,
                timeout=(connect_t, read_t),
                headers={'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36'}
            ) as r:
                if r.status_code >= 400:
                    return -1.0, f"测速 HTTP {r.status_code}"
                cl = (r.headers.get('Content-Length') or '').strip()
                if cl.isdigit():
                    expected_bytes = int(cl)
                ce = (r.headers.get('Content-Encoding') or '').strip().lower()
                has_content_encoding = bool(ce and ce != 'identity')

                dl_deadline = time.perf_counter() + 5.5
                for chunk in r.iter_content(chunk_size=32768):
                    if self._stop_flag:
                        return -1.0, ""
                    if chunk:
                        if t_first_byte is None:
                            t_first_byte = time.perf_counter()
                        total_bytes += len(chunk)
                    if time.perf_counter() >= dl_deadline:
                        hit_time_limit = True
                        break
        except requests.exceptions.RequestException as exc:
            message = str(exc)
            if isinstance(exc, requests.exceptions.Timeout) or 'read timed out' in message.lower():
                stream_error = f"测速超时: {message}"
            else:
                stream_error = f"测速连接异常: {message}"
        except Exception as exc:
            stream_error = f"测速连接异常: {exc}"

        if self._stop_flag:
            return -1.0, ""
        if stream_error:
            return -1.0, (f"{stream_error}（已收 {total_bytes} 字节）" if total_bytes else stream_error)
        if (
            not hit_time_limit
            and not has_content_encoding
            and expected_bytes is not None
            and expected_bytes > 0
            and total_bytes < expected_bytes
        ):
            return -1.0, f"下载被截断 ({total_bytes}/{expected_bytes} 字节)"
        if total_bytes > 0 and t_first_byte is not None:
            now = time.perf_counter()
            dl_elapsed = now - t_first_byte
            elapsed = dl_elapsed if dl_elapsed >= 0.15 else max(now - t0, 0.05)
            return round((total_bytes / elapsed) / (1024 * 1024), 4), ""
        return -1.0, "测速响应为空 (0 字节)"

    def _check_ai(self, port) -> str:
        """检测 ChatGPT/Gemini 可访问性与地区限制；各阶段独立预算且读取受阶段墙钟死线约束。"""
        proxies = {
            'http': f'http://127.0.0.1:{port}',
            'https': f'http://127.0.0.1:{port}',
        }
        headers = _AI_HEADERS
        google_cookies = _AI_GOOGLE_COOKIES
        sess = self._get_thread_session()
        # 线程内 Session 会被多个节点复用，清掉上一节点留下的 Cookie，
        # 避免 Cloudflare/Google 风控 Cookie 造成跨节点误判。
        try:
            sess.cookies.clear()
        except Exception:
            pass
        base_timeout_s = float(getattr(self, 'timeout_ms', 3000) or 3000) / 1000.0
        # 各自独立阶段预算并同时设置上下限：3s->10s, 5s->12.5s, >=6s->封顶15s
        trace_budget = 3.0
        gpt_budget = min(15.0, max(10.0, base_timeout_s * 2.5))
        gemini_budget = min(15.0, max(10.0, base_timeout_s * 2.5))
        cf_loc = '?'

        def classify_response(status_code, final_url, raw_body, service):
            """返回 (状态, 简短原因)。状态 ok / blocked / challenge / login / unknown / error。"""
            final_url = (final_url or '').lower()
            raw_body = raw_body or ''
            body = raw_body.lower()
            status = int(status_code or 0)
            host = (urllib.parse.urlparse(final_url).hostname or '').lower()

            common_blocked = (
                'not available in your country',
                'not available in your region',
                "isn't available in your country",
                "isn’t available in your country",
                'is not available in your country',
                'unsupported_country',
                'unsupported country',
                'not supported in your country',
                'currently unavailable in your region',
                '地区不可用',
                '不支持您所在的国家',
                '不支持你所在的国家',
            )
            if any(word in body for word in common_blocked):
                return 'blocked', '地区限制'

            if ('google.com/sorry' in final_url or 'consent.google.com' in final_url
                    or 'cf-chl-' in body or 'just a moment...' in body or 'verify you are human' in body
                    or (status in (403, 429, 503) and 'challenge-platform' in body)):
                return 'challenge', '验证拦截'

            if service == 'GPT':
                allowed_hosts = ('chatgpt.com', 'auth.openai.com')
                if status in (401, 403, 429):
                    return 'error', f'HTTP{status}'
                if status != 200:
                    return 'error', f'HTTP{status or "错误"}'
                if not any(host == h or host.endswith('.' + h) for h in allowed_hosts):
                    return 'error', '跳转异常'
                if host == 'auth.openai.com' or '/auth/login' in final_url:
                    return 'login', '需登录'
                if not raw_body.strip():
                    return 'unknown', '网页内容为空'
                return 'ok', '网页可访问'

            if status in (401, 403, 429):
                return 'error', f'HTTP{status}'
            if status != 200:
                return 'error', f'HTTP{status or "错误"}'
            if 'gemini.google.com/faq' in final_url:
                return 'blocked', '地区/服务限制页'
            if host == 'accounts.google.com' or host.endswith('.accounts.google.com'):
                return 'login', '需Google登录'
            if host != 'gemini.google.com' and not host.endswith('.gemini.google.com'):
                return 'error', '跳转异常'

            region_match = _AI_REGION_RE.search(raw_body)
            if not region_match:
                return 'unknown', '地区信息未返回'

            region_code = region_match.group(1)
            if region_code in BLOCKED_REGION_CODES:
                return 'blocked', f'地区限制:{region_code}'

            return 'ok', f'地区:{region_code}'

        def timed_get(url, stage_deadline, cookies=None, max_connect=5.0, max_read=10.0, max_bytes=2 * 1024 * 1024):
            """在 stage_deadline 内发起请求并流式读取正文，防止响应体滴流拖穿阶段预算。"""
            rem = stage_deadline - time.perf_counter()
            if rem <= 0.3 or getattr(self, '_stop_flag', False):
                raise requests.exceptions.Timeout("阶段预算耗尽")
            c_t = min(max_connect, max(0.3, rem * 0.45))
            r_t = min(max_read, max(0.3, rem - c_t))
            with sess.get(
                url, proxies=proxies, headers=headers, cookies=cookies,
                timeout=(c_t, r_t), allow_redirects=True, stream=True,
            ) as resp:
                buf = bytearray()
                for chunk in resp.iter_content(chunk_size=16384):
                    if getattr(self, '_stop_flag', False):
                        raise requests.exceptions.Timeout("任务已停止")
                    if chunk:
                        buf.extend(chunk)
                        if len(buf) >= max_bytes:
                            break
                    if time.perf_counter() >= stage_deadline:
                        raise requests.exceptions.ReadTimeout("读取超出阶段预算")
                text = bytes(buf).decode(resp.encoding or 'utf-8', errors='replace')
                return resp.status_code, resp.url, text

        def request_probe(url, service, stage_deadline, cookies=None, max_connect=5.0, max_read=10.0):
            if stage_deadline - time.perf_counter() <= 0.3 or getattr(self, '_stop_flag', False):
                return 'error', '检测超时'
            try:
                status_code, final_url, raw_body = timed_get(
                    url, stage_deadline, cookies=cookies,
                    max_connect=max_connect, max_read=max_read,
                )
                return classify_response(status_code, final_url, raw_body, service)
            except requests.exceptions.ProxyError:
                return 'error', '代理连接/认证失败'
            except requests.exceptions.ReadTimeout:
                return 'error', '读取超时'
            except requests.exceptions.ConnectTimeout:
                return 'error', '连接超时'
            except requests.exceptions.Timeout:
                return 'error', '检测超时'
            except requests.exceptions.SSLError:
                return 'error', 'TLS失败'
            except requests.exceptions.ConnectionError:
                return 'error', '连接失败'
            except requests.exceptions.RequestException:
                return 'error', '请求异常'
            except Exception:
                return 'error', '检测异常'

        # 1. 探测 Cloudflare 出口地区（独立短预算 3 秒，不影响核心检测）
        trace_deadline = time.perf_counter() + trace_budget
        try:
            t_status, _t_url, t_body = timed_get(
                'https://chatgpt.com/cdn-cgi/trace', trace_deadline,
                max_connect=2.0, max_read=2.5, max_bytes=16384,
            )
            if t_status == 200:
                for line in t_body.splitlines():
                    if line.startswith('loc='):
                        value = line.split('=', 1)[1].strip().upper()
                        if re.fullmatch(r'[A-Z]{2}', value):
                            cf_loc = value
                        break
        except Exception:
            pass

        # 2. ChatGPT 检测（独立阶段预算 10~15 秒）
        gpt_deadline = time.perf_counter() + gpt_budget
        gpt_state, gpt_reason = request_probe(
            'https://chatgpt.com/', 'GPT', gpt_deadline,
            max_connect=5.0, max_read=10.0,
        )
        if gpt_state in ('challenge', 'error') and gpt_reason in ('验证拦截', 'HTTP403'):
            try:
                a_status, _a_url, a_body = timed_get(
                    'https://ios.chat.openai.com/public-api/mobile/server_status/v1',
                    gpt_deadline, max_connect=4.0, max_read=6.0, max_bytes=65536,
                )
                blocked_gpt_geo = _GPT_BLOCKED_GEO
                api_payload = None
                if a_status == 200:
                    try:
                        api_payload = json.loads(a_body)
                    except (ValueError, TypeError):
                        api_payload = None

                if isinstance(api_payload, dict):
                    api_error = api_payload.get('error')
                    error_type = (
                        api_error.get('error_type', '')
                        if isinstance(api_error, dict) else ''
                    )
                    if error_type == 'unsupported_country':
                        gpt_state, gpt_reason = 'blocked', '地区限制'
                    elif api_payload.get('status') == 'normal':
                        if not re.fullmatch(r'[A-Z]{2}', cf_loc):
                            gpt_state, gpt_reason = 'unknown', '出口地区未确认'
                        elif cf_loc in blocked_gpt_geo:
                            gpt_state, gpt_reason = 'blocked', f'地区限制:{cf_loc}'
                        else:
                            gpt_state, gpt_reason = 'ok', 'API状态正常'
            except Exception:
                pass

        # 3. Gemini 检测（从此刻重新起算独立预算 10~15 秒，绝不受前面 Trace/GPT 消耗影响）
        gemini_deadline = time.perf_counter() + gemini_budget
        gem_state, gem_reason = request_probe(
            'https://gemini.google.com', 'Gemini', gemini_deadline,
            cookies=google_cookies, max_connect=5.0, max_read=10.0,
        )

        gpt_label = f'GPT✓({gpt_reason})' if gpt_state == 'ok' else (
            f'GPT?({gpt_reason})' if gpt_state in ('login', 'unknown') else f'GPT✗({gpt_reason})'
        )
        gem_label = f'Gemini✓({gem_reason})' if gem_state == 'ok' else (
            f'Gemini?({gem_reason})' if gem_state in ('login', 'unknown') else f'Gemini✗({gem_reason})'
        )
        return f'{gpt_label} {gem_label} ({cf_loc})'
        
# ==================== 异步订阅下载线程 ====================

class UrlImportWorker(QThread):
    success_signal = Signal(str)
    error_signal = Signal(str)

    def __init__(self, url: str, proxy_url: str = ""):
        super().__init__()
        self.url = url
        self.proxy_url = proxy_url.strip()
        self._stop_flag = False

    def stop(self):
        self._stop_flag = True

    def run(self):
        proxies = {'http': self.proxy_url, 'https': self.proxy_url} if self.proxy_url else None
        try:
            text = fetch_text_limited(
                self.url, proxies=proxies, timeout=15,
                max_bytes=MAX_SUB_BYTES, stop_fn=lambda: self._stop_flag
            )
            if not self._stop_flag:
                self.success_signal.emit(text)
        except InterruptedError:
            pass
        except Exception as e:
            if self._stop_flag:
                return
            self.error_signal.emit(_format_worker_exception(e))


class ProviderImportWorker(QThread):
    step_signal = Signal(int, int, str)
    done_signal = Signal(list, int, int)

    def __init__(self, providers: list, default_insecure: bool = True, proxy_url: str = ""):
        super().__init__()
        self.providers = providers
        self.default_insecure = default_insecure
        self.proxy_url = proxy_url.strip()
        self._stop_flag = False
        self.error_details = []
        self.error_detail_overflow = 0
        self._error_lock = threading.Lock()

    def stop(self):
        self._stop_flag = True

    def _record_error(self, message: str):
        # fetch_one 在多个线程池线程中运行，需保护共享异常列表。
        with self._error_lock:
            # 限制异常明细驻留量，避免异常订阅集过多时无限增长。
            if len(self.error_details) < 100:
                self.error_details.append(message)
            else:
                self.error_detail_overflow += 1

    def run(self):
        all_nodes = []
        ok_cnt, fail_cnt = 0, 0
        total = len(self.providers)
        proxies = {'http': self.proxy_url, 'https': self.proxy_url} if self.proxy_url else None

        def fetch_one(prov):
            if self._stop_flag:
                return prov['name'], []
            text = fetch_text_limited(
                prov['url'], proxies=proxies, timeout=15,
                max_bytes=MAX_SUB_BYTES, stop_fn=lambda: self._stop_flag
            )
            nodes = parse_content_to_nodes(
                text, default_insecure=self.default_insecure, stop_fn=lambda: self._stop_flag
            )
            del text
            excl = prov.get('exclude', '')
            if excl:
                try:
                    pat = _compile_provider_exclude(excl)
                    write_index = 0
                    for node in nodes:
                        if not pat.search(node['name']):
                            nodes[write_index] = node
                            write_index += 1
                    del nodes[write_index:]
                except Exception as exc:
                    self._record_error(_format_provider_exception(prov.get('name'), exc, "排除规则异常"))
            prefix = prov.get('prefix', '')
            suffix = prov.get('suffix', '')
            if prefix or suffix:
                raw_names = {
                    str(n.get('proxy_dict', {}).get('name') or n.get('name') or '').strip()
                    for n in nodes
                }
                for n in nodes:
                    n['name'] = f"{prefix}{n['name']}{suffix}"
                    n['proxy_dict']['name'] = n['name']
                    dp = str(n['proxy_dict'].get('dialer-proxy') or '').strip()
                    if dp and dp in raw_names:
                        n['proxy_dict']['dialer-proxy'] = f"{prefix}{dp}{suffix}"
            prov_dialer = str(prov.get('dialer_proxy') or '').strip()
            parent_scope = str(prov.get('parent_scope') or '').strip()
            if parent_scope:
                # 同一 provider 的所有节点都应带上作用域，而不只是被注入 dialer 的节点。
                for n in nodes:
                    p = n['proxy_dict']
                    if not str(p.get('x-import-id') or '').strip():
                        p['x-import-id'] = parent_scope
            if prov_dialer:
                for n in nodes:
                    p = n['proxy_dict']
                    if not str(p.get('dialer-proxy') or '').strip():
                        p['dialer-proxy'] = prov_dialer
            return prov['name'], nodes

        try:
            done = 0
            # 订阅通常每份可达 20MB；限制为最多 4 个并发下载/解析任务，
            # 并滚动提交，避免为大量 provider 一次性创建全部 Future。
            max_workers = min(4, total) if total else 1
            provider_iter = iter(self.providers)
            pool = ThreadPoolExecutor(max_workers=max_workers)
            try:
                pending = {}

                def submit_next():
                    if self._stop_flag:
                        return False
                    prov = next(provider_iter, None)
                    if prov is None:
                        return False
                    pending[pool.submit(fetch_one, prov)] = prov['name']
                    return True

                for _ in range(max_workers):
                    if not submit_next():
                        break

                while pending and not self._stop_flag:
                    # 每当任意一个任务完成就立即补入下一个订阅，避免 as_completed
                    # 固定快照造成“必须等当前整批任务结束才补位”的并发空档。
                    # 带短超时轮询，保证用户停止时不被慢速订阅拖住十余秒。
                    completed, _ = wait(
                        tuple(pending), timeout=0.2, return_when=FIRST_COMPLETED
                    )
                    if not completed:
                        continue
                    for fut in completed:
                        pname = pending.pop(fut)
                        if self._stop_flag:
                            fut.cancel()
                            continue
                        done += 1
                        try:
                            _, nodes = fut.result()
                            if nodes:
                                all_nodes.extend(nodes)
                            ok_cnt += 1
                        except Exception as exc:
                            fail_cnt += 1
                            self._record_error(_format_provider_exception(pname, exc))
                        self.step_signal.emit(done, total, pname)
                        if not self._stop_flag:
                            submit_next()

                    if self._stop_flag:
                        for pending_fut in pending:
                            pending_fut.cancel()
                        break
            finally:
                pool.shutdown(wait=(not self._stop_flag), cancel_futures=True)
        finally:
            self.done_signal.emit(all_nodes, ok_cnt, fail_cnt)


class ImportParseWorker(QThread):
    """在后台线程读取并解析节点，支持分块取消。

    解析结果直接挂在实例属性上，信号只做通知。避免把 4 万级节点列表
    作为 Qt 信号参数传递时产生的 QVariant 转换开销。
    """

    done_signal = Signal()

    def __init__(self, *, text: str = "", file_path: str = "", default_insecure: bool = True):
        super().__init__()
        self.text = text
        self.file_path = file_path
        self.default_insecure = default_insecure
        self.parsed = []
        self.providers = []
        self.stats = {}
        self.error = ''
        self._stop_flag = False

    def stop(self):
        self._stop_flag = True

    def run(self):
        try:
            text = self.text
            if self.file_path:
                if os.path.getsize(self.file_path) > 30 * 1024 * 1024:
                    self.error = "文件过大（超过 30MB），已拒绝加载。"
                    self.done_signal.emit()
                    return
                with open(self.file_path, 'rb') as f:
                    text = _decode_subscription_bytes(f.read())
            if self._stop_flag:
                return

            text = (text or '').lstrip('\ufeff')
            if not _CLASH_TOP_KEY_RE.search(text) and not SHARE_SCHEME_RE.search(text):
                compact = re.sub(r'\s+', '', text)
                if compact and re.fullmatch(r'[A-Za-z0-9_+/=-]+', compact):
                    decoded = base64_decode(compact).lstrip('\ufeff')
                    if _CLASH_TOP_KEY_RE.search(decoded) or SHARE_SCHEME_RE.search(decoded):
                        # 已解码出有效内容，直接复用，避免 parse_content_to_nodes 再解码一次。
                        text = decoded
            if self._stop_flag:
                return

            parsed, providers = [], []
            set_parse_stats({})
            if _CLASH_TOP_KEY_RE.search(text):
                parsed, providers = parse_clash_yaml_data(text)
                if not parsed and not providers and not get_parse_stats().get('yaml_error') and SHARE_SCHEME_RE.search(text):
                    parsed = parse_content_to_nodes(
                        text, default_insecure=self.default_insecure, stop_fn=lambda: self._stop_flag
                    )
            else:
                parsed = parse_content_to_nodes(
                    text, default_insecure=self.default_insecure, stop_fn=lambda: self._stop_flag
                )
            stats = dict(get_parse_stats() or {})
            if not self._stop_flag:
                self.parsed = parsed
                self.providers = providers
                self.stats = stats
                self.done_signal.emit()
        except InterruptedError:
            pass
        except Exception as e:
            if not self._stop_flag:
                self.error = _format_worker_exception(e, "解析失败：")
                self.done_signal.emit()
        finally:
            # 解析完成后及时释放大文本，避免 worker 长期持有几十 MB 订阅内容。
            self.text = ''


class SessionSaveWorker(QThread):
    done_signal = Signal(bool, int, int, str)

    def __init__(self, session_file: str, data: dict, gen: int):
        super().__init__()
        self.session_file = session_file
        self.data = data
        self.gen = gen
        self.success = False
        self.error_text = ""

    def run(self):
        tmp_file = self.session_file + '.tmp'
        bak_file = self.session_file + '.bak'
        node_count = len(self.data.get('nodes') or ()) if isinstance(self.data, dict) else 0
        try:
            # 先校验旧文件再序列化，避免 data + payload + old_data 三份大对象同时驻留。
            old_is_dict = False
            if os.path.exists(self.session_file):
                old_data = None
                try:
                    with open(self.session_file, 'rb') as rf:
                        old_data = _json_loads(rf.read())
                    old_is_dict = isinstance(old_data, dict)
                except Exception:
                    pass
                finally:
                    old_data = None
            if _orjson is None:
                # 标准库路径直接流式写文本文件，避免先构造整串 str 再 encode 的双份缓冲。
                with open(tmp_file, 'w', encoding='utf-8') as f:
                    json.dump(self.data, f, ensure_ascii=False, separators=(',', ':'))
                    f.flush()
                    os.fsync(f.fileno())
            else:
                payload = _json_dumps_bytes(self.data)
                with open(tmp_file, 'wb') as f:
                    f.write(payload)
                    f.flush()
                    os.fsync(f.fileno())
                payload = None
            if old_is_dict:
                shutil.copy2(self.session_file, bak_file)
            self.data = None
            os.replace(tmp_file, self.session_file)
            self.success = True
            self.done_signal.emit(True, node_count, self.gen, "")
        except Exception as e:
            if os.path.exists(tmp_file):
                try:
                    os.remove(tmp_file)
                except OSError:
                    pass
            # 保存失败后立即释放节点快照，避免 worker 长期占用整份会话内存。
            self.data = None
            self.error_text = f"{type(e).__name__}: {e}"
            self.done_signal.emit(False, 0, self.gen, self.error_text)

# ==================== 参数设置弹窗 ====================

class SettingsDialog(QDialog):
    def __init__(self, app_dir: str, cfg: dict, parent=None):
        super().__init__(parent)
        self.app_dir = app_dir
        self.setWindowTitle("参数与内核设置")
        self.resize(620, 260)

        layout = QVBoxLayout(self)
        form = QFormLayout()

        # 代理设置（仅用于订阅导入和拉取 proxy-providers）
        proxy_row = QHBoxLayout()
        self.chk_use_proxy = QCheckBox("拉取订阅 / proxy-providers 时使用代理")
        self.chk_use_proxy.setChecked(cfg['use_import_proxy'])
        self.edit_proxy_url = QLineEdit(cfg['import_proxy_url'])
        self.edit_proxy_url.setPlaceholderText("例如 http://127.0.0.1:7897 或 http://127.0.0.1:7890")
        proxy_row.addWidget(self.chk_use_proxy)
        proxy_row.addWidget(self.edit_proxy_url, stretch=1)
        form.addRow("软件代理:", proxy_row)

        # 测延迟内核路径
        delay_path_row = QHBoxLayout()
        self.edit_delay_path = QLineEdit(cfg['delay_core_path'])
        btn_b1 = QPushButton("浏览...")
        btn_b1.clicked.connect(lambda: self._browse(self.edit_delay_path))
        delay_path_row.addWidget(self.edit_delay_path, stretch=1)
        delay_path_row.addWidget(btn_b1)
        form.addRow("测延迟内核路径:", delay_path_row)

        # 测下载/AI内核路径
        dl_path_row = QHBoxLayout()
        self.edit_dl_path = QLineEdit(cfg['dl_core_path'])
        btn_b2 = QPushButton("浏览...")
        btn_b2.clicked.connect(lambda: self._browse(self.edit_dl_path))
        dl_path_row.addWidget(self.edit_dl_path, stretch=1)
        dl_path_row.addWidget(btn_b2)
        form.addRow("测下载/AI内核路径:", dl_path_row)

        # 测延迟 URL 与 下载 URL
        self.edit_delay_url = QLineEdit(cfg['delay_url'])
        self.edit_dl_url = QLineEdit(cfg['dl_url'])
        form.addRow("延迟测试 URL:", self.edit_delay_url)
        form.addRow("下载测速 URL:", self.edit_dl_url)

        layout.addLayout(form)

        tip = QLabel("注：软件代理仅用于下载远程订阅，节点测速/AI检测会直连本地测试内核，互不干扰。")
        tip.setStyleSheet("color: #666666; font-size: 12px;")
        layout.addWidget(tip)

        btn_bar = QHBoxLayout()
        btn_bar.addStretch()
        btn_ok = QPushButton("确定")
        btn_cancel = QPushButton("取消")
        btn_ok.setStyleSheet("font-weight: bold; padding: 4px 16px;")
        btn_ok.clicked.connect(self.accept)
        btn_cancel.clicked.connect(self.reject)
        btn_bar.addWidget(btn_ok)
        btn_bar.addWidget(btn_cancel)
        layout.addLayout(btn_bar)

    def _browse(self, line_edit: QLineEdit):
        path, _ = QFileDialog.getOpenFileName(self, "选择内核可执行文件", self.app_dir, "Executable (*.exe);;All (*.*)")
        if path:
            line_edit.setText(path)

    def get_values(self) -> dict:
        proxy_url = self.edit_proxy_url.text().strip()
        if proxy_url and '://' not in proxy_url:
            # 用户常只填 127.0.0.1:7890，自动补协议避免 requests 报无效代理 URL。
            proxy_url = 'http://' + proxy_url
        return {
            'use_import_proxy': self.chk_use_proxy.isChecked(),
            'import_proxy_url': proxy_url,
            'delay_core_path': self.edit_delay_path.text().strip(),
            'dl_core_path': self.edit_dl_path.text().strip(),
            'delay_url': self.edit_delay_url.text().strip(),
            'dl_url': self.edit_dl_url.text().strip(),
        }


# ==================== 单独延迟测速线程 ====================

class _StepThrottle:
    """限制跨线程进度信号频率，完成态强制发送，避免 UI 信号洪水。"""
    __slots__ = ('interval', '_last', '_lock')

    def __init__(self, interval: float = 0.05):
        self.interval = interval
        self._last = 0.0
        self._lock = threading.Lock()

    def allow(self, force: bool = False) -> bool:
        now = time.monotonic()
        with self._lock:
            if force or now - self._last >= self.interval:
                self._last = now
                return True
            return False


class DelayTestWorker(QThread, CoreRunnerMixin):
    progress_signal = Signal(int, int, str)
    step_signal = Signal(int, int, int)
    done_signal = Signal(str)

    def __init__(self, core_type, exe_path, nodes, ordered_indices, test_url, timeout_ms, concurrency, default_insecure=True, diagnostic_dir=None, diagnostic_label="run"):
        super().__init__()
        self._init_core_mixin(default_insecure)
        self._diagnostic_dir = os.path.abspath(diagnostic_dir) if diagnostic_dir else None
        self._diagnostic_label = re.sub(r"[^A-Za-z0-9_.-]+", "_", str(diagnostic_label or "run"))[:48]
        self.core_type = core_type
        self.exe_path = exe_path
        self.nodes = nodes
        self.ordered_indices = ordered_indices
        self.test_url = test_url
        self.timeout_ms = timeout_ms
        self.concurrency = max(1, int(concurrency))
        self._stop_flag = False
        self._step_throttle = _StepThrottle()

    def stop(self):
        self._stop_flag = True
        self._kill_all_procs(wait_exit=False)

    def _emit_step(self, done_cnt, total, valid_cnt):
        if self._step_throttle.allow(force=done_cnt >= total):
            self.step_signal.emit(done_cnt, total, valid_cnt)

    def run(self):
        temp_dir = tempfile.mkdtemp(prefix='node_delay_')
        total = len(self.ordered_indices)
        done_cnt = [0]
        valid_cnt = [0]
        env_fail_cnt = [0]
        env_errors = []
        lock = threading.Lock()
        reported_invalid_ids = set()
        batch_size = 1000 if self.core_type in ('mihomo', 'singbox') else 100
        all_items = [(idx, self.nodes[idx]) for idx in self.ordered_indices]
        result_msg = "延迟测试完成！"

        def mark_invalid(bad_idx, state, tip):
            # 同一节点可能经由不同环境/批次失败路径重复回报，只计入一次。
            with lock:
                if bad_idx in reported_invalid_ids:
                    return
                reported_invalid_ids.add(bad_idx)
                done_cnt[0] += 1
                if state == RESULT_ENV_FAILED:
                    env_fail_cnt[0] += 1
                d, v = done_cnt[0], valid_cnt[0]
            self.progress_signal.emit(bad_idx, state, tip)
            self._emit_step(d, total, v)

        def on_result(idx, delay, err_tip=""):
            self.progress_signal.emit(idx, delay, err_tip)
            with lock:
                done_cnt[0] += 1
                if delay > 0:
                    valid_cnt[0] += 1
                d, v = done_cnt[0], valid_cnt[0]
            self._emit_step(d, total, v)

        def on_batch_fail(batch, state, err_msg):
            for idx, _ in batch:
                mark_invalid(idx, state, err_msg)

        try:
            env_ok, env_detail = self._ensure_core_env(self.core_type, self.exe_path, temp_dir)
            if not env_ok:
                if self._stop_flag:
                    result_msg = "延迟测试已停止"
                    return
                for idx, _ in all_items:
                    mark_invalid(idx, RESULT_ENV_FAILED, env_detail)
                result_msg = f"环境自检失败：{env_detail[-200:]}"
                return
            for start in range(0, total, batch_size):
                if self._stop_flag:
                    break
                raw_batch = all_items[start:start + batch_size]
                valid_batch = self._filter_valid_nodes(
                    self.core_type, self.exe_path, temp_dir, raw_batch, mark_invalid, env_errors
                )
                if not valid_batch or self._stop_flag:
                    continue
                if self.core_type in ('mihomo', 'singbox'):
                    self._run_clash_api_delay_batch(
                        self.core_type, self.exe_path, temp_dir, valid_batch,
                        self.test_url, self.timeout_ms, self.concurrency, on_result, on_batch_fail
                    )
                else:
                    self._run_xray_delay_batch(
                        self.exe_path, temp_dir, valid_batch,
                        self.test_url, self.timeout_ms, self.concurrency, on_result, on_batch_fail
                    )
                if total >= 3000 and start + batch_size < total and not self._stop_flag:
                    for _ in range(3):
                        if self._stop_flag:
                            break
                        time.sleep(0.1)
            if self._stop_flag:
                result_msg = "延迟测试已停止"
            elif env_errors and env_fail_cnt[0] >= total and total > 0:
                result_msg = f"内核报错: {str(env_errors[-1])[-200:]}"
            elif env_fail_cnt[0] > 0:
                result_msg = f"延迟测试完成（{env_fail_cnt[0]} 个节点环境失败）"
        except Exception as e:
            result_msg = _format_worker_exception(e, "测速出错: ")
        finally:
            try:
                self._kill_all_procs(wait_exit=True)
                self._close_thread_sessions()
                shutil.rmtree(temp_dir, ignore_errors=True)
            finally:
                # 清理完成后再通知主线程，避免旧线程仍在运行时被覆盖并触发 QThread 崩溃。
                self.done_signal.emit(result_msg)


# ==================== 单独下载测速 / AI 检测线程 ====================

class SpeedAndAIWorker(QThread, CoreRunnerMixin):
    speed_signal = Signal(int, float, str)
    ai_signal = Signal(int, str, str)
    step_signal = Signal(int, int, int)
    done_signal = Signal(str)

    def __init__(self, mode, core_type, exe_path, nodes, ordered_indices, download_url, timeout_ms, dl_concurrency, default_insecure=True):
        super().__init__()
        self._init_core_mixin(default_insecure)
        self.mode = mode
        self.core_type = core_type
        self.exe_path = exe_path
        self.nodes = nodes
        self.ordered_indices = ordered_indices
        self.download_url = download_url
        self.timeout_ms = timeout_ms
        self.dl_concurrency = max(1, int(dl_concurrency))
        self._stop_flag = False
        self._step_throttle = _StepThrottle()

    def stop(self):
        self._stop_flag = True
        self._kill_all_procs(wait_exit=False)

    def _emit_step(self, done_cnt, total, valid_cnt):
        if self._step_throttle.allow(force=done_cnt >= total):
            self.step_signal.emit(done_cnt, total, valid_cnt)

    def run(self):
        temp_dir = tempfile.mkdtemp(prefix='node_task_')
        workers = max(1, int(self.dl_concurrency if self.mode == 'speed' else 10))
        total = len(self.ordered_indices)
        done_cnt = [0]
        ok_cnt = [0]
        env_errors = []
        lock = threading.Lock()
        reported_invalid_ids = set()
        batch_size = min(100, max(80, workers * 2))
        all_items = [(idx, self.nodes[idx]) for idx in self.ordered_indices]
        result_msg = "下载速度测试完成！" if self.mode == 'speed' else "AI 检测完成！"

        def mark_invalid(bad_idx, state, tip):
            with lock:
                if bad_idx in reported_invalid_ids:
                    return
                reported_invalid_ids.add(bad_idx)
                done_cnt[0] += 1
                d, o = done_cnt[0], ok_cnt[0]
            if self.mode == 'speed':
                self.speed_signal.emit(bad_idx, float(state), tip)
            else:
                self.ai_signal.emit(bad_idx, result_state_label(state), tip)
            self._emit_step(d, total, o)

        try:
            env_ok, env_detail = self._ensure_core_env(self.core_type, self.exe_path, temp_dir)
            if not env_ok:
                if self._stop_flag:
                    result_msg = "任务已停止"
                    return
                for idx, _ in all_items:
                    mark_invalid(idx, RESULT_ENV_FAILED, env_detail)
                result_msg = f"环境自检失败：{env_detail[-200:]}"
                return
            for start in range(0, total, batch_size):
                if self._stop_flag:
                    break
                raw_batch = all_items[start:start + batch_size]
                valid_batch = self._filter_valid_nodes(
                    self.core_type, self.exe_path, temp_dir, raw_batch, mark_invalid, env_errors
                )
                if not valid_batch or self._stop_flag:
                    continue

                ports = get_free_ports(len(valid_batch))
                port_map = {idx: port for (idx, _), port in zip(valid_batch, ports)}

                proc = self._start_bound_core(self.core_type, self.exe_path, temp_dir, valid_batch, port_map, mark_invalid)
                if not proc:
                    if not self._stop_flag:
                        err_detail = self._get_last_bound_err() or "内核启动或端口监听超时"
                        for idx, _ in valid_batch:
                            mark_invalid(idx, RESULT_ENV_FAILED, err_detail)
                    continue

                scope = _ScopedSessionPool(16)
                pool = ThreadPoolExecutor(
                    max_workers=workers,
                    initializer=lambda sc: setattr(self._tls_local, 'session_scope', sc),
                    initargs=(scope,),
                )
                in_flight = {}
                try:
                    it = iter(valid_batch)

                    def submit_item(item_idx, pool=pool, port_map=port_map):
                        if self.mode == 'speed':
                            return pool.submit(self._measure_download_detail, port_map[item_idx], self.download_url, self.timeout_ms)
                        return pool.submit(self._check_ai, port_map[item_idx])

                    for _ in range(workers * 2):
                        item = next(it, None)
                        if item is None or self._stop_flag:
                            break
                        in_flight[submit_item(item[0])] = item[0]

                    while in_flight and not self._stop_flag:
                        done_futs, _ = wait(in_flight.keys(), return_when=FIRST_COMPLETED)
                        for fut in done_futs:
                            idx = in_flight.pop(fut)
                            if self._stop_flag:
                                break
                            err_tip = ""
                            try:
                                if self.mode == 'speed':
                                    res, err_tip = fut.result()
                                else:
                                    res = fut.result()
                            except Exception as exc:
                                if self.mode == 'speed':
                                    res, err_tip = -1.0, f"测速异常: {exc}"
                                else:
                                    res = '检测异常'
                            with lock:
                                done_cnt[0] += 1
                                if self.mode == 'speed':
                                    if res > 0:
                                        ok_cnt[0] += 1
                                else:
                                    if '✓' in res:
                                        ok_cnt[0] += 1
                                d, o = done_cnt[0], ok_cnt[0]

                            if self.mode == 'speed':
                                self.speed_signal.emit(idx, res, err_tip)
                            else:
                                self.ai_signal.emit(idx, res, "")
                            self._emit_step(d, total, o)

                            nxt = next(it, None)
                            if nxt is not None and not self._stop_flag:
                                in_flight[submit_item(nxt[0])] = nxt[0]
                finally:
                    if self._stop_flag:
                        for f in list(in_flight.keys()):
                            f.cancel()
                    self._kill_proc(proc)
                    pool.shutdown(wait=True, cancel_futures=True)
                    scope.close_all()

            if self._stop_flag:
                result_msg = "任务已停止"
        except Exception as e:
            result_msg = _format_worker_exception(e, "任务出错: ")
        finally:
            try:
                self._kill_all_procs(wait_exit=True)
                self._close_thread_sessions()
                shutil.rmtree(temp_dir, ignore_errors=True)
            finally:
                # 清理完成后再通知主线程，避免旧线程仍在运行时被覆盖并触发 QThread 崩溃。
                self.done_signal.emit(result_msg)


# ==================== 一键自动流水线检测线程 ====================

class AutoPipelineWorker(QThread, CoreRunnerMixin):
    delay_signal = Signal(int, int, str)
    speed_signal = Signal(int, float, str)
    ai_signal = Signal(int, str, str)
    auto_step_signal = Signal(int, int, int, int, int, int, int, int)
    done_signal = Signal(str)

    def __init__(self, delay_core, delay_exe, dl_core, dl_exe, nodes, ordered_indices,
                 delay_url, dl_url, timeout_ms, delay_threads, dl_threads, default_insecure=True):
        super().__init__()
        self._init_core_mixin(default_insecure)
        self.delay_core = delay_core
        self.delay_exe = delay_exe
        self.dl_core = dl_core
        self.dl_exe = dl_exe
        self.nodes = nodes
        self.ordered_indices = ordered_indices
        self.delay_url = delay_url
        self.dl_url = dl_url
        self.timeout_ms = timeout_ms
        self.delay_threads = max(1, int(delay_threads))
        self.dl_threads = max(1, int(dl_threads))
        self._stop_flag = False
        self._finished = False
        self._stats_throttle = _StepThrottle()
        self.fatal_error = ""

        self.lock = threading.Lock()
        self.stats = {
            'delay_done': 0, 'total': len(ordered_indices), 'delay_ok': 0,
            'speed_done': 0, 'speed_ok': 0,
            'ai_done': 0, 'gpt_ok': 0, 'gem_ok': 0,
        }
        self.speed_queue = queue.Queue()

    def stop(self):
        self._stop_flag = True
        self._kill_all_procs(wait_exit=False)
        self.speed_queue.put(None)

    def _emit_stats(self):
        if self._finished:
            return
        with self.lock:
            s = dict(self.stats)
        # 三阶段都收尾时强制发送一次最终统计；其余时间限制在约 20 FPS。
        force = (
            s['delay_done'] >= s['total']
            and s['speed_done'] >= s['delay_ok']
            and s['ai_done'] >= s['speed_ok']
        ) or (
            # 两阶段模式下延迟阶段收尾时立即刷新一次，避免最后几个节点被节流吞掉。
            s['delay_done'] >= s['total'] and s['speed_done'] == 0
        )
        if not self._stats_throttle.allow(force=force):
            return
        self.auto_step_signal.emit(
            s['delay_done'], s['total'], s['delay_ok'],
            s['speed_done'], s['speed_ok'],
            s['ai_done'], s['gpt_ok'], s['gem_ok']
        )

    def _safe_emit(self, signal, *args):
        """任务已结束或已停止时丢弃晚到信号，避免旧 consumer 覆盖新任务数据。"""
        if self._finished or self._stop_flag:
            return
        signal.emit(*args)

    def _set_fatal_error(self, stage, error):
        message = f"{stage}阶段异常：{_format_worker_exception(error)}"
        with self.lock:
            if not self.fatal_error:
                self.fatal_error = message

    def run(self):
        # 节点数 >= 1500 时自动采用“先全量测延迟 -> 再测速与AI”两阶段调度，
        # 避免数万节点延迟探测与多线程50MB大文件下载同时抢占带宽和路由器NAT表。
        two_phase = len(self.ordered_indices) >= 1500
        consumer_thread = threading.Thread(
            target=self._run_speed_ai_consumer, name='AutoPipelineConsumer', daemon=True
        )
        if not two_phase:
            consumer_thread.start()
        consumer_alive = not two_phase
        try:
            self._run_delay_producer()
        except Exception as e:
            self._set_fatal_error('延迟检测', e)
            self._stop_flag = True
            self._kill_all_procs(wait_exit=False)
        finally:
            self.speed_queue.put(None)
            if two_phase and not self._stop_flag and not self.fatal_error:
                # 给路由器 NAT 和本地端口表 1 秒喘息，再无缝转入测速与 AI 阶段
                for _ in range(10):
                    if self._stop_flag:
                        break
                    time.sleep(0.1)
                if not self._stop_flag:
                    consumer_thread.start()
                    consumer_alive = True
            try:
                if consumer_alive:
                    join_timeout = 5.0 if self._stop_flag else None
                    consumer_thread.join(timeout=join_timeout)
                    if consumer_thread.is_alive():
                        self._stop_flag = True
                        self._kill_all_procs(wait_exit=False)
                        consumer_thread.join(timeout=2.0)
                    consumer_alive = consumer_thread.is_alive()
            finally:
                self._kill_all_procs(wait_exit=not consumer_alive)
                if not consumer_alive:
                    self._close_thread_sessions()

        self._finished = True
        if self.fatal_error:
            self.done_signal.emit(f"一键自动检测失败：{self.fatal_error}")
        elif self._stop_flag:
            self.done_signal.emit("一键自动检测已停止")
        else:
            self.done_signal.emit("一键自动检测完成！")

    def _run_delay_producer(self):
        temp_dir = tempfile.mkdtemp(prefix='auto_delay_')
        batch_size = 1000 if self.delay_core in ('mihomo', 'singbox') else 100
        all_items = [(idx, self.nodes[idx]) for idx in self.ordered_indices]
        env_errors = []
        reported_invalid_ids = set()

        def mark_invalid(bad_idx, state, tip):
            with self.lock:
                if bad_idx in reported_invalid_ids:
                    return
                reported_invalid_ids.add(bad_idx)
                self.stats['delay_done'] += 1
            self._safe_emit(self.delay_signal, bad_idx, state, tip)
            self._emit_stats()

        def on_result(idx, delay, err_tip=""):
            self._safe_emit(self.delay_signal, idx, delay, err_tip)
            with self.lock:
                self.stats['delay_done'] += 1
                if delay > 0:
                    self.stats['delay_ok'] += 1
            if delay > 0 and not self._stop_flag:
                self.speed_queue.put(idx)
            self._emit_stats()

        def on_batch_fail(batch, state, err_msg):
            for idx, _ in batch:
                mark_invalid(idx, state, err_msg)

        try:
            env_ok, env_detail = self._ensure_core_env(self.delay_core, self.delay_exe, temp_dir)
            if not env_ok:
                if not self._stop_flag:
                    for idx, _ in all_items:
                        mark_invalid(idx, RESULT_ENV_FAILED, env_detail)
                    self._set_fatal_error('延迟检测', env_detail)
                return
            for start in range(0, len(all_items), batch_size):
                if self._stop_flag:
                    break
                raw_batch = all_items[start:start + batch_size]
                valid_batch = self._filter_valid_nodes(
                    self.delay_core, self.delay_exe, temp_dir, raw_batch, mark_invalid, env_errors
                )
                if not valid_batch or self._stop_flag:
                    continue
                if self.delay_core in ('mihomo', 'singbox'):
                    self._run_clash_api_delay_batch(
                        self.delay_core, self.delay_exe, temp_dir, valid_batch,
                        self.delay_url, self.timeout_ms, self.delay_threads, on_result, on_batch_fail
                    )
                else:
                    self._run_xray_delay_batch(
                        self.delay_exe, temp_dir, valid_batch,
                        self.delay_url, self.timeout_ms, self.delay_threads, on_result, on_batch_fail
                    )
                if len(all_items) >= 3000 and start + batch_size < len(all_items) and not self._stop_flag:
                    for _ in range(3):
                        if self._stop_flag:
                            break
                        time.sleep(0.1)
        finally:
            shutil.rmtree(temp_dir, ignore_errors=True)

    def _collect_micro_batch(self, max_items=20):
        """动态平滑收集：有多少拿多少，最多拿 max_items，绝不死等凑整。"""
        indices = []
        first = None
        while not self._stop_flag:
            try:
                first = self.speed_queue.get(timeout=0.3)
                break
            except queue.Empty:
                continue
        if self._stop_flag or first is None:
            return [], True

        indices.append(first)
        # 短暂窗口（最多0.3秒）：如果队列里还有刚测通的就顺手带上，没有就立刻发车！
        deadline = time.perf_counter() + 0.3
        while len(indices) < max_items and not self._stop_flag:
            rem = deadline - time.perf_counter()
            if rem <= 0:
                break
            try:
                nxt = self.speed_queue.get(timeout=min(rem, 0.05))
                if nxt is None:
                    return indices, True
                indices.append(nxt)
            except queue.Empty:
                break
        return indices, False

    def _run_speed_ai_consumer(self):
        temp_dir = None
        dl_workers = max(1, int(self.dl_threads))
        env_errors = []
        batch_counter = 0

        def mark_dl_invalid(bad_idx, state, tip):
            self._safe_emit(self.speed_signal, bad_idx, float(state), tip)
            with self.lock:
                self.stats['speed_done'] += 1
            self._emit_stats()

        try:
            temp_dir = tempfile.mkdtemp(prefix='auto_dl_ai_')
            env_ok, env_detail = self._ensure_core_env(self.dl_core, self.dl_exe, temp_dir)
            if not env_ok:
                while True:
                    batch_indices, got_end = self._collect_micro_batch(200)
                    for idx in batch_indices:
                        mark_dl_invalid(idx, RESULT_ENV_FAILED, env_detail)
                    if got_end or self._stop_flag:
                        break
                if not self._stop_flag:
                    self._set_fatal_error('下载/AI 检测', env_detail)
                return

            # 动态批次大小：与下载并发数相当（15~20个一组），既保证滑动窗口的高吞吐，又绝不死等
            max_batch = max(10, min(30, dl_workers * 2))

            while not self._stop_flag:
                batch_indices, got_end = self._collect_micro_batch(max_batch)
                if batch_indices and not self._stop_flag:
                    batch_counter += 1
                    # 关键修复：每一批分配完全独立的临时子目录，彻底消灭 run.yaml 并发覆盖文件冲突！
                    batch_dir = os.path.join(temp_dir, f'batch_{batch_counter}')
                    os.makedirs(batch_dir, exist_ok=True)

                    raw_batch = [(idx, self.nodes[idx]) for idx in batch_indices]
                    valid_batch = self._filter_valid_nodes(
                        self.dl_core, self.dl_exe, batch_dir, raw_batch, mark_dl_invalid, env_errors
                    )

                    if valid_batch and not self._stop_flag:
                        ports = get_free_ports(len(valid_batch))
                        port_map = {idx: port for (idx, _), port in zip(valid_batch, ports)}
                        proc = self._start_bound_core(self.dl_core, self.dl_exe, batch_dir, valid_batch, port_map, mark_dl_invalid)
                        if proc:
                            try:
                                self._process_batch_speed_then_ai(valid_batch, port_map, dl_workers)
                            finally:
                                self._kill_proc(proc)
                                shutil.rmtree(batch_dir, ignore_errors=True)
                        else:
                            err_detail = self._get_last_bound_err() or "下载内核启动或端口监听超时"
                            for idx, _ in valid_batch:
                                mark_dl_invalid(idx, RESULT_ENV_FAILED, err_detail)
                            shutil.rmtree(batch_dir, ignore_errors=True)
                    else:
                        shutil.rmtree(batch_dir, ignore_errors=True)

                if got_end:
                    break
        except Exception as e:
            self._set_fatal_error('下载/AI 检测', e)
            self._stop_flag = True
            self._kill_all_procs(wait_exit=False)
        finally:
            if temp_dir:
                shutil.rmtree(temp_dir, ignore_errors=True)

    def _process_batch_speed_then_ai(self, valid_batch, port_map, dl_workers):
        dl_workers = max(1, int(dl_workers))
        speed_scope = _ScopedSessionPool(16)
        ai_scope = _ScopedSessionPool(16)
        speed_pool = ThreadPoolExecutor(
            max_workers=dl_workers,
            initializer=lambda sc: setattr(self._tls_local, 'session_scope', sc),
            initargs=(speed_scope,),
        )
        ai_pool = ThreadPoolExecutor(
            max_workers=10,
            initializer=lambda sc: setattr(self._tls_local, 'session_scope', sc),
            initargs=(ai_scope,),
        )
        speed_futs = {}
        ai_futs = {}
        try:
            it = iter(valid_batch)
            # 填满测速并发槽位
            for _ in range(dl_workers * 2):
                item = next(it, None)
                if item is None or self._stop_flag:
                    break
                idx = item[0]
                speed_futs[speed_pool.submit(self._measure_download_detail, port_map[idx], self.dl_url, self.timeout_ms)] = idx

            # 测速与AI解耦：本批测速跑完后，再统一收尾剩余AI任务
            while speed_futs and not self._stop_flag:
                done_futs, _ = wait(speed_futs.keys(), return_when=FIRST_COMPLETED)
                for fut in done_futs:
                    if self._stop_flag:
                        break
                    idx = speed_futs.pop(fut)
                    err_tip = ""
                    try:
                        mb_s, err_tip = fut.result()
                    except Exception as exc:
                        mb_s, err_tip = -1.0, f"测速异常: {exc}"
                    self._safe_emit(self.speed_signal, idx, mb_s, err_tip)
                    with self.lock:
                        self.stats['speed_done'] += 1
                        if mb_s > 0:
                            self.stats['speed_ok'] += 1
                    self._emit_stats()

                    if mb_s > 0 and not self._stop_flag:
                        ai_futs[ai_pool.submit(self._check_ai, port_map[idx])] = idx

                    nxt = next(it, None)
                    if nxt is not None and not self._stop_flag:
                        n_idx = nxt[0]
                        speed_futs[speed_pool.submit(self._measure_download_detail, port_map[n_idx], self.dl_url, self.timeout_ms)] = n_idx

            # 等待本批所有 AI 检测安全落地（由于单节点各阶段有独立预算控制，绝不会卡死）
            while ai_futs and not self._stop_flag:
                done_ai, _ = wait(ai_futs.keys(), return_when=FIRST_COMPLETED)
                for f in done_ai:
                    idx = ai_futs.pop(f)
                    try:
                        res_str = f.result()
                    except Exception:
                        res_str = '检测异常'
                    self._safe_emit(self.ai_signal, idx, res_str, "")
                    with self.lock:
                        self.stats['ai_done'] += 1
                        if 'GPT✓' in res_str:
                            self.stats['gpt_ok'] += 1
                        if 'Gemini✓' in res_str:
                            self.stats['gem_ok'] += 1
                    self._emit_stats()
        finally:
            if self._stop_flag:
                for f in list(speed_futs.keys()) + list(ai_futs.keys()):
                    f.cancel()
                self._kill_all_procs(wait_exit=False)
            speed_pool.shutdown(wait=True, cancel_futures=True)
            speed_scope.close_all()
            # 停止时先强杀本地内核使阻塞请求返回，再等待 AI 线程真正退出，
            # 最后才关闭 Session，避免工作线程仍在读写已关闭的连接池。
            ai_pool.shutdown(wait=True, cancel_futures=True)
            ai_scope.close_all()


# ==================== 详情弹窗（带复制按钮） ====================

class DetailDialog(QDialog):
    def __init__(self, title: str, content: str, parent=None):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.resize(620, 480)
        layout = QVBoxLayout(self)

        self.text_edit = QPlainTextEdit()
        self.text_edit.setPlainText(content)
        self.text_edit.setReadOnly(True)
        # 完整分享链接可能很长，自动换行，避免只能横向滚动查看。
        self.text_edit.setLineWrapMode(QPlainTextEdit.WidgetWidth)
        layout.addWidget(self.text_edit)

        btn_bar = QHBoxLayout()
        btn_bar.addStretch()
        btn_copy = QPushButton("复制全部内容")
        btn_close = QPushButton("关闭")
        btn_copy.clicked.connect(self.copy_all)
        btn_close.clicked.connect(self.accept)
        btn_bar.addWidget(btn_copy)
        btn_bar.addWidget(btn_close)
        layout.addLayout(btn_bar)

    def copy_all(self):
        QApplication.clipboard().setText(self.text_edit.toPlainText())
        QMessageBox.information(self, "提示", "已复制到剪贴板！")


# ==================== 自定义单元格与防误触数字框 ====================


class NodeTableModel(QAbstractTableModel):
    """节点表格模型。底层节点保留原始顺序，order 仅维护当前视觉顺序。"""
    HEADERS = (
        "协议", "节点名称", "服务器地址", "端口",
        "延迟 (ms)", "下载速度", "AI 解锁 (GPT/Gemini)"
    )

    def __init__(self, window):
        super().__init__(window)
        self.window = window
        self.all_order = list(range(len(window.nodes)))
        self.order = list(self.all_order)
        self._row_by_node = {node_index: row for row, node_index in enumerate(self.order)}

    def rowCount(self, parent=_NULL_INDEX):
        return 0 if parent.isValid() else len(self.order)

    def columnCount(self, parent=_NULL_INDEX):
        return 0 if parent.isValid() else len(self.HEADERS)

    def node_index(self, row):
        return self.order[row] if 0 <= row < len(self.order) else None

    def row_for_node(self, node_index):
        return self._row_by_node.get(node_index)

    @staticmethod
    def _delay_data(value):
        if value is None or isinstance(value, bool):
            return 999997, "未测速", None
        try:
            number = int(value)
        except (TypeError, ValueError):
            return 999997, "未测速", None
        states = {
            RESULT_CONFIG_INVALID: (999999, "配置无效", Qt.gray),
            RESULT_ENV_FAILED: (999996, "环境失败", Qt.darkYellow),
            RESULT_DEP_MISSING: (999994, "缺少前置", Qt.darkMagenta),
            RESULT_UNSUPPORTED: (999995, "内核不支持", Qt.darkCyan),
        }
        if number in states:
            return states[number]
        if number < 0:
            return 999998, "超时", Qt.red
        return number, f"{number} ms", Qt.darkGreen

    @staticmethod
    def _speed_data(value):
        if value is None or isinstance(value, bool):
            return -1, "", None
        try:
            number = float(value)
        except (TypeError, ValueError):
            return -1, "", None
        if number != number or abs(number) == float("inf"):
            return -1, "", None
        states = {
            RESULT_CONFIG_INVALID: (-3, "配置无效", Qt.gray),
            RESULT_ENV_FAILED: (-4, "环境失败", Qt.darkYellow),
            RESULT_UNSUPPORTED: (-5, "内核不支持", Qt.darkCyan),
            RESULT_DEP_MISSING: (-6, "缺少前置", Qt.darkMagenta),
        }
        if number in states:
            return states[number]
        if number < 0:
            return -2, "失败", Qt.red
        display = f"{number * 1024:.1f} KB/s" if number < 1.0 else f"{number:.2f} MB/s"
        return number, display, Qt.darkBlue

    def data(self, index, role=Qt.DisplayRole):
        if not index.isValid() or not (0 <= index.row() < len(self.order)):
            return None
        node_index = self.order[index.row()]
        if not (0 <= node_index < len(self.window.nodes)):
            return None
        node = self.window.nodes[node_index]
        column = index.column()

        if role == Qt.UserRole:
            return node_index
        if role == Qt.ToolTipRole:
            if column in (0, 1, 2):
                proxy_dict = node.get("proxy_dict") if isinstance(node.get("proxy_dict"), dict) else {}
                dialer = str(proxy_dict.get("dialer-proxy") or "").strip()
                if dialer:
                    return f"链式代理前置 (dialer-proxy): {dialer}"
            if column == 4:
                return str(node.get("delay_err") or node.get("err_tip") or "") or None
            if column == 5:
                return str(node.get("speed_err") or "") or None
            if column == 6:
                return str(node.get("ai_err") or "") or None
            return None
        if role == Qt.ForegroundRole:
            if column == 4:
                color = self._delay_data(node.get("delay"))[2]
            elif column == 5:
                color = self._speed_data(node.get("speed"))[2]
            elif column == 6:
                ai = str(node.get("ai") or "")
                color = (Qt.darkGreen if "GPT✓" in ai and "Gemini✓" in ai
                         else Qt.darkBlue if "✓" in ai else Qt.red if ai else None)
            else:
                color = None
            return _brush_for(color) if color is not None else None
        if role != Qt.DisplayRole:
            return None

        if column == 0:
            proto_str = str(node.get("type", "")).upper()
            proxy_dict = node.get("proxy_dict") if isinstance(node.get("proxy_dict"), dict) else {}
            dialer = str(proxy_dict.get("dialer-proxy") or "").strip()
            if dialer:
                return f"{proto_str}(链)"
            if proxy_dict.get("x-dep-only"):
                return f"{proto_str}(前置)"
            return proto_str
        if column == 1:
            return str(node.get("name", ""))
        if column == 2:
            srv_str = str(node.get("server", ""))
            proxy_dict = node.get("proxy_dict") if isinstance(node.get("proxy_dict"), dict) else {}
            dialer = str(proxy_dict.get("dialer-proxy") or "").strip()
            return f"{srv_str} (经 {dialer})" if dialer else srv_str
        if column == 3:
            try:
                return str(int(node.get("port", 0) or 0))
            except (TypeError, ValueError):
                return "0"
        if column == 4:
            return self._delay_data(node.get("delay"))[1]
        if column == 5:
            return self._speed_data(node.get("speed"))[1]
        if column == 6:
            return str(node.get("ai", ""))
        return None

    def headerData(self, section, orientation, role=Qt.DisplayRole):
        if role != Qt.DisplayRole:
            return None
        if orientation == Qt.Horizontal:
            return self.HEADERS[section] if 0 <= section < len(self.HEADERS) else None
        return str(section + 1)

    def reset_nodes(self):
        self.beginResetModel()
        self.all_order = list(range(len(self.window.nodes)))
        self.order = list(self.all_order)
        self._row_by_node = {node_index: row for row, node_index in enumerate(self.order)}
        self.endResetModel()

    def set_filtered_order(self, visible_indices):
        if visible_indices == self.order:
            return False
        self.beginResetModel()
        self.order = list(visible_indices)
        self._row_by_node = {node_index: row for row, node_index in enumerate(self.order)}
        self.endResetModel()
        return True

    def notify_nodes(self, node_indices, columns):
        """批量刷新节点：把可见行按连续区间合并，减少高并发下的 dataChanged 次数。"""
        rows = sorted({
            row for row in (self.row_for_node(idx) for idx in node_indices)
            if row is not None
        })
        cols = sorted({int(c) for c in columns if 0 <= int(c) < len(self.HEADERS)})
        if not rows or not cols:
            return
        roles = [Qt.DisplayRole, Qt.ForegroundRole, Qt.ToolTipRole]
        start = prev = rows[0]
        for row in rows[1:]:
            if row == prev + 1:
                prev = row
                continue
            self.dataChanged.emit(
                self.index(start, cols[0]), self.index(prev, cols[-1]), roles
            )
            start = prev = row
        self.dataChanged.emit(
            self.index(start, cols[0]), self.index(prev, cols[-1]), roles
        )

    def sort(self, column, order=Qt.AscendingOrder):
        if not (0 <= column < len(self.HEADERS)):
            return

        def sort_key(node_index):
            node = self.window.nodes[node_index]
            if column == 0:
                return str(node.get("type", "")).upper()
            if column == 1:
                return str(node.get("name", "")).casefold()
            if column == 2:
                return str(node.get("server", "")).casefold()
            if column == 3:
                try:
                    return (0, int(node.get("port", 0) or 0))
                except (TypeError, ValueError):
                    return (1, 0)
            if column == 4:
                return self._delay_data(node.get("delay"))[0]
            if column == 5:
                return self._speed_data(node.get("speed"))[0]
            return str(node.get("ai", "")).casefold()

        # 排序作用于全量顺序；可见顺序由 apply_filters 重新构建。
        self.all_order.sort(key=sort_key, reverse=(order == Qt.DescendingOrder))


class NoWheelSpinBox(QSpinBox):
    def wheelEvent(self, event):
        event.ignore()

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key_Up, Qt.Key_Down):
            event.ignore()
            return
        super().keyPressEvent(event)
        
class ClickableLabel(QLabel):
    doubleClicked = Signal()

    def mouseDoubleClickEvent(self, event):
        super().mouseDoubleClickEvent(event)
        self.doubleClicked.emit()
        
class EqualPadButton(QPushButton):
    def __init__(self, text: str = "", parent=None):
        super().__init__(text, parent)
        self._base_w = None
        self._target_w = None

    def baseHintWidth(self) -> int:
        if self._base_w is None:
            self._base_w = super().sizeHint().width()
        return self._base_w

    def setTargetWidth(self, w: int):
        if self._target_w != w:
            self._target_w = w
            self.updateGeometry()

    def minimumSizeHint(self):
        sh = super().minimumSizeHint()
        return sh.__class__(self.baseHintWidth(), sh.height())

    def sizeHint(self):
        sh = super().sizeHint()
        w = self._target_w if self._target_w is not None else self.baseHintWidth()
        return sh.__class__(max(w, self.baseHintWidth()), sh.height())

# ==================== 主窗口 ====================

def _detect_app_dir() -> str:
    """定位配置/内核所在目录，兼容源码、PyInstaller 与 Nuitka onefile。"""
    if "__compiled__" in globals():
        exe_dir = os.path.dirname(os.path.abspath(sys.executable))
        if "NUITKA_ONEFILE_PARENT" in os.environ or "onefile_" in exe_dir.lower():
            return os.path.dirname(os.path.abspath(sys.argv[0]))
        return exe_dir
    if getattr(sys, 'frozen', False):
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.dirname(os.path.abspath(__file__))


def _dir_writable(path: str) -> bool:
    try:
        fd, probe = tempfile.mkstemp(prefix='.nc_write_', dir=path)
        os.close(fd)
        os.remove(probe)
        return True
    except OSError:
        return False


def _resolve_session_file(app_dir: str) -> str:
    """优先使用程序目录；目录不可写时回退到用户配置目录，避免安装版无法保存。"""
    primary = os.path.join(app_dir, 'session_data.json')
    if _dir_writable(app_dir):
        return primary
    base = (
        os.environ.get('APPDATA')
        or os.environ.get('XDG_CONFIG_HOME')
        or os.path.join(os.path.expanduser('~'), '.config')
    )
    fallback_dir = os.path.join(base, 'NodesCatch2')
    try:
        os.makedirs(fallback_dir, exist_ok=True)
    except OSError:
        return primary
    return os.path.join(fallback_dir, 'session_data.json')


_CRASH_LOG_MAX_BYTES = 1024 * 1024


def _crash_log_path() -> str:
    """崩溃日志优先写程序目录；目录只读时退回系统临时目录。"""
    try:
        app_dir = _detect_app_dir()
        if _dir_writable(app_dir):
            return os.path.join(app_dir, 'NodesCatch2_error.log')
    except OSError:
        pass
    return os.path.join(tempfile.gettempdir(), 'NodesCatch2_error.log')


def _append_crash_log(text: str) -> str:
    """追加崩溃日志，超过上限时轮转一份 .1；返回实际写入路径。"""
    path = _crash_log_path()
    try:
        if os.path.exists(path) and os.path.getsize(path) > _CRASH_LOG_MAX_BYTES:
            os.replace(path, path + '.1')
        with open(path, 'a', encoding='utf-8') as f:
            f.write(text if text.endswith('\n') else text + '\n')
    except OSError:
        return ''
    return path


def _format_exception_text(exc_type, exc, tb) -> str:
    stamp = time.strftime('%Y-%m-%d %H:%M:%S')
    detail = ''.join(traceback.format_exception(exc_type, exc, tb)).rstrip()
    return f"\n[{stamp}] {exc_type.__name__}: {exc}\n{detail}\n"


def _install_exception_hooks():
    """把未捕获异常写入日志；主线程异常额外弹窗，避免打包后静默失败。"""
    def handle(exc_type, exc, tb):
        log_path = _append_crash_log(_format_exception_text(exc_type, exc, tb))
        try:
            if QApplication.instance() is not None:
                hint = f"\n\n详细日志已写入：\n{log_path}" if log_path else ""
                QMessageBox.critical(None, "程序异常", f"{exc_type.__name__}: {exc}{hint}")
        except Exception:
            pass
        try:
            sys.__excepthook__(exc_type, exc, tb)
        except Exception:
            # 打包为无控制台程序时 sys.stderr 可能为 None，默认钩子自身可能失败。
            pass

    sys.excepthook = handle

    def thread_hook(args):
        # 子线程无法安全操作 GUI，只记录日志，异常仍交给默认处理器输出。
        _append_crash_log(_format_exception_text(args.exc_type, args.exc_value, args.exc_traceback))
        try:
            sys.__excepthook__(args.exc_type, args.exc_value, args.exc_traceback)
        except Exception:
            pass

    threading.excepthook = thread_hook


class NodeCatchWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.base_title = "NodesCatch Pro (Mihomo / sing-box / Xray)"
        self.resize(1520, 740)
        # 允许窗口在 1366×768 等窄屏上缩小；顶部两行使用短标签保持两行布局。
        self.setMinimumSize(1320, 600)
        self._centered_once = False
        self.nodes = []
        self.worker = None
        self.url_worker = None
        self.provider_worker = None
        self.import_worker = None
        self.save_worker = None
        self._save_generation = 0
        self._resave_pending = False
        self._url_importing = False
        self.current_mode = 'delay'
        self.is_dirty = False
        self.sort_col = -1
        self.sort_order = Qt.AscendingOrder
        self._last_progress_text = ""
        self._filter_timer = QTimer(self)
        self._filter_timer.setSingleShot(True)
        self._filter_timer.setInterval(180)
        self._filter_timer.timeout.connect(self.apply_filters)
        self._status_timer = QTimer(self)
        self._status_timer.setSingleShot(True)
        self._status_timer.timeout.connect(self._restore_status_summary)
        self._task_started_at = None
        self._task_final_elapsed = None
        self._elapsed_timer = QTimer(self)
        self._elapsed_timer.setInterval(200)
        self._elapsed_timer.timeout.connect(self._update_elapsed_display)
        self._pending_node_updates = {}
        self._update_flush_timer = QTimer(self)
        self._update_flush_timer.setSingleShot(True)
        self._update_flush_timer.setInterval(50)
        self._update_flush_timer.timeout.connect(self._flush_node_updates)

        self.app_dir = _detect_app_dir()

        self._custom_delay_paths = {}
        self._custom_dl_paths = {}
        self.delay_core_path = self.default_core_path('mihomo')
        self.dl_core_path = self.default_core_path('mihomo')
        self.delay_url = "https://www.gstatic.com/generate_204"
        self.dl_url = "https://dl.google.com/linux/direct/google-chrome-stable_current_amd64.deb"
        self.use_import_proxy = False
        self.import_proxy_url = "http://127.0.0.1:7788"

        self.session_file = _resolve_session_file(self.app_dir)
        self.init_ui()
        self.init_shortcuts()
        self.load_session()
        self.set_dirty(False)

    def _task_running(self) -> bool:
        return (
            self._url_importing
            or (self.worker is not None and self.worker.isRunning())
            or (self.provider_worker is not None and self.provider_worker.isRunning())
            or (self.import_worker is not None and self.import_worker.isRunning())
        )

    def set_dirty(self, dirty: bool):
        if dirty:
            self._save_generation += 1
        self.is_dirty = dirty
        self.setWindowTitle(f"{self.base_title} *" if dirty else self.base_title)

    def get_visible_node_indices(self):
        if not hasattr(self, 'table_model') or not self.nodes:
            return []
        return list(self.table_model.order)

    def get_visible_nodes(self):
        return [self.nodes[idx] for idx in self.get_visible_node_indices()]

    def get_summary_text(self) -> str:
        total = len(self.nodes)
        indices = self.get_visible_node_indices()
        vis_cnt = len(indices)
        d_cnt = s_cnt = gpt_cnt = gem_cnt = env_cnt = unsup_cnt = 0
        for idx in indices:
            n = self.nodes[idx]
            delay = n.get('delay')
            speed = n.get('speed')
            ai = str(n.get('ai', ''))
            if isinstance(delay, (int, float)) and not isinstance(delay, bool) and delay > 0:
                d_cnt += 1
            if isinstance(speed, (int, float)) and not isinstance(speed, bool) and speed > 0:
                s_cnt += 1
            if 'GPT✓' in ai:
                gpt_cnt += 1
            if 'Gemini✓' in ai:
                gem_cnt += 1
            if delay == RESULT_ENV_FAILED or speed == RESULT_ENV_FAILED:
                env_cnt += 1
            if delay == RESULT_UNSUPPORTED or speed == RESULT_UNSUPPORTED:
                unsup_cnt += 1
        head = f"当前筛选:{vis_cnt}/{total}" if vis_cnt != total else f"总:{total}"
        return (
            f"{head} | 延迟有效:{d_cnt} | 速度有效:{s_cnt} | "
            f"GPT:{gpt_cnt} | Gemini:{gem_cnt} | 环境失败:{env_cnt} | 内核不支持:{unsup_cnt}"
        )

    def show_temp_status(self, msg: str, timeout_ms: int = 3000):
        self.lbl_status.setText(msg)
        self._status_timer.stop()
        self._status_timer.start(timeout_ms)

    def _restore_status_summary(self):
        if self._task_running() and self._last_progress_text:
            self.lbl_status.setText(self._last_progress_text)
        else:
            self.lbl_status.setText(self.get_summary_text())

    def _start_task_clock(self):
        self._task_started_at = time.monotonic()
        self._task_final_elapsed = None
        self._elapsed_timer.start()
        self._update_elapsed_display()

    def _stop_task_clock(self):
        if self._task_started_at is None:
            return
        self._task_final_elapsed = max(0.0, time.monotonic() - self._task_started_at)
        self._task_started_at = None
        self._elapsed_timer.stop()
        self._update_elapsed_display()

    def _update_elapsed_display(self):
        if self._task_started_at is None:
            elapsed = self._task_final_elapsed
        else:
            elapsed = time.monotonic() - self._task_started_at
        if elapsed is None:
            self.lbl_elapsed.setText("本次测试用时: --")
        else:
            self.lbl_elapsed.setText(f"本次测试用时: {format_elapsed_time(elapsed)}")

    def _queue_node_update(self, node_idx: int, column: int):
        self._pending_node_updates.setdefault(node_idx, set()).add(column)
        if not self._update_flush_timer.isActive():
            self._update_flush_timer.start()

    def _flush_node_updates(self):
        self._update_flush_timer.stop()
        if not self._pending_node_updates:
            return
        pending = self._pending_node_updates
        self._pending_node_updates = {}
        by_column = {}
        for node_idx, columns in pending.items():
            for column in columns:
                by_column.setdefault(column, []).append(node_idx)
        for column, indices in by_column.items():
            self.table_model.notify_nodes(indices, [column])

    def showEvent(self, event):
        super().showEvent(event)
        if not self._centered_once:
            self._centered_once = True
            QTimer.singleShot(0, self._on_first_show)

    def _on_first_show(self):
        self._center_on_screen()
        self._update_row1_button_widths()

    def eventFilter(self, obj, event):
        if (
            obj is getattr(self, '_port_line_edit', None)
            and event.type() == QEvent.MouseButtonPress
            and event.button() == Qt.MouseButton.LeftButton
        ):
            try:
                if not self.combo_filter_port.view().isVisible():
                    self.combo_filter_port.showPopup()
            except RuntimeError:
                pass
        return super().eventFilter(obj, event)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._update_row1_button_widths()

    def _update_row1_button_widths(self):
        if not hasattr(self, '_row1_buttons'):
            return
        central = self.centralWidget()
        if not central or not central.layout():
            return
        margins = central.layout().contentsMargins()
        avail = central.width() - margins.left() - margins.right()
        if avail <= 0:
            return
        base = [b.baseHintWidth() for b in self._row1_buttons]
        overhead = self.chk_insecure.sizeHint().width() + self._row1_bar.spacing() * len(self._row1_buttons)
        extra = max(0, avail - overhead - sum(base))
        add_each, rem = divmod(extra, len(self._row1_buttons))
        for i, b in enumerate(self._row1_buttons):
            b.setTargetWidth(base[i] + add_each + (1 if i < rem else 0))

    def _center_on_screen(self):
        screen = self.screen() or QApplication.primaryScreen()
        if not screen:
            return
        avail = screen.availableGeometry()
        w = min(max(self.width(), self.minimumSizeHint().width()), avail.width())
        h = min(max(self.height(), self.minimumSizeHint().height()), avail.height())
        if w != self.width() or h != self.height():
            self.resize(w, h)
        x = avail.x() + max(0, (avail.width() - w) // 2)
        y = avail.y() + max(0, (avail.height() - h) // 2)
        self.move(x, y)

    def init_ui(self):
        central = QWidget()
        self.setCentralWidget(central)
        layout = QVBoxLayout(central)

        # 第 1 排：管理按钮 + 跳过证书验证 + 测试按钮；使用短标签保证 1366 宽度下仍为单行。
        self._row1_bar = QHBoxLayout()
        self._row1_bar.setSpacing(4)

        self.btn_paste = EqualPadButton("粘贴导入")
        self.btn_paste.setToolTip("从剪贴板导入节点 (Ctrl+V)")
        self.btn_url = EqualPadButton("订阅导入")
        self.btn_url.setToolTip("从 http/https 订阅链接导入")
        self.btn_file = EqualPadButton("文件导入")
        self.btn_file.setToolTip("从本地 txt/yaml 文件导入")
        self.btn_dedup = EqualPadButton("去重")
        self.btn_clean = EqualPadButton("清理失效")
        self.btn_clean.setToolTip("删除超时或配置无效的节点")
        self.btn_clear = EqualPadButton("清空")
        self.btn_export_copy = EqualPadButton("复制可用")
        self.btn_export_file = EqualPadButton("导出文件")
        self.btn_save = EqualPadButton("保存配置")
        self.btn_save.setToolTip("保存当前配置与节点内容 (Ctrl+S)")
        self.btn_settings = EqualPadButton("⚙ 设置")
        self.btn_settings.setToolTip("参数与内核设置")

        row1_btn_style = "padding: 4px 8px;"
        self.list_edit_buttons = [self.btn_paste, self.btn_url, self.btn_file, self.btn_dedup, self.btn_clean, self.btn_clear]
        mgmt_buttons = self.list_edit_buttons + [self.btn_export_copy, self.btn_export_file, self.btn_save, self.btn_settings]
        for b in mgmt_buttons:
            b.setStyleSheet(row1_btn_style)
            b.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
            self._row1_bar.addWidget(b, 0)
        self.btn_save.setStyleSheet(row1_btn_style + " font-weight: bold; color: #0b5ed7;")

        self.btn_paste.clicked.connect(self.import_clipboard)
        self.btn_url.clicked.connect(self.import_url)
        self.btn_file.clicked.connect(self.import_file)
        self.btn_dedup.clicked.connect(self.deduplicate)
        self.btn_clean.clicked.connect(self.remove_invalid)
        self.btn_clear.clicked.connect(self.clear_all)
        self.btn_export_copy.clicked.connect(self.export_clipboard)
        self.btn_export_file.clicked.connect(self.export_file)
        self.btn_save.clicked.connect(self.save_session)
        self.btn_settings.clicked.connect(self.open_settings)

        self.chk_insecure = QCheckBox("跳过验证")
        self.chk_insecure.setToolTip("跳过证书验证")
        self.chk_insecure.setChecked(True)
        self.chk_insecure.setStyleSheet("padding: 0 4px;")
        self.chk_insecure.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Preferred)
        self.chk_insecure.stateChanged.connect(lambda: self.set_dirty(True))
        self._row1_bar.addWidget(self.chk_insecure, 0)

        self.btn_delay = EqualPadButton("延迟测试")
        self.btn_speed = EqualPadButton("下载测速")
        self.btn_speed.setToolTip("下载速度测试")
        self.btn_ai = EqualPadButton("AI 检测")
        self.btn_ai.setToolTip("检测 GPT / Gemini 可用性")
        self.btn_auto = EqualPadButton("一键检测")
        self.btn_auto.setToolTip("一键自动检测（延迟 → 测速 → AI）")

        self.btn_delay.setStyleSheet(row1_btn_style)
        self.btn_speed.setStyleSheet(row1_btn_style)
        self.btn_ai.setStyleSheet(row1_btn_style)
        self.btn_auto.setStyleSheet(row1_btn_style + " font-weight: bold; color: #198754;")

        self.btn_delay.clicked.connect(lambda: self.start_task('delay'))
        self.btn_speed.clicked.connect(lambda: self.start_task('speed'))
        self.btn_ai.clicked.connect(lambda: self.start_task('ai'))
        self.btn_auto.clicked.connect(lambda: self.start_task('auto'))

        test_buttons = [self.btn_delay, self.btn_speed, self.btn_ai, self.btn_auto]
        for b in test_buttons:
            b.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
            self._row1_bar.addWidget(b, 0)

        self._row1_buttons = mgmt_buttons + test_buttons
        layout.addLayout(self._row1_bar)

        # 第 2 排：延迟/测速内核 + 超时/并发 + 筛选控件，固定单行并通过紧凑宽度控制适配窄屏。
        self._row2_bar = QHBoxLayout()
        self._row2_bar.setSpacing(5)
        row2_bar = self._row2_bar

        def add_compact_group(label_text, widget, min_w, max_w, stretch=0, respect_hint=True):
            group = QWidget()
            group_layout = QHBoxLayout(group)
            group_layout.setContentsMargins(0, 0, 0, 0)
            group_layout.setSpacing(2)

            label = QLabel(label_text)
            label.setAlignment(Qt.AlignVCenter | Qt.AlignRight)
            label.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Preferred)
            label_w = label.sizeHint().width()
            label.setMinimumWidth(label_w)
            group_layout.addWidget(label, 0)

            if isinstance(widget, QComboBox):
                # 仅按最短内容长度计算宽度，避免 “sing-box” 等文本把整行撑宽。
                widget.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
                widget.setMinimumContentsLength(3)
            if respect_hint and isinstance(widget, QComboBox):
                actual_min = max(min_w, widget.sizeHint().width() + 4)
            else:
                actual_min = min_w
            actual_max = max(actual_min, max_w)
            widget.setMinimumWidth(actual_min)
            widget.setMaximumWidth(actual_max)
            widget.setSizePolicy(QSizePolicy.Expanding if stretch > 0 else QSizePolicy.Fixed, QSizePolicy.Preferred)
            group_layout.addWidget(widget, 1 if stretch > 0 else 0)

            group.setMinimumWidth(label_w + 3 + actual_min)
            group.setMaximumWidth(label_w + 3 + actual_max)
            # 非拉伸组固定宽度，换行后不会被 QHBoxLayout 拉开成大段空白。
            group.setSizePolicy(
                QSizePolicy.Expanding if stretch > 0 else QSizePolicy.Fixed,
                QSizePolicy.Preferred,
            )
            row2_bar.addWidget(group, stretch)
            return group

        self.combo_delay_core = QComboBox()
        self.combo_delay_core.addItems(["Mihomo", "sing-box", "Xray"])
        self.combo_delay_core.setToolTip("延迟测试使用的内核")
        self.combo_delay_core.currentIndexChanged.connect(self.on_delay_core_changed)
        self._grp_delay_core = add_compact_group("延迟:", self.combo_delay_core, min_w=80, max_w=92, stretch=0, respect_hint=False)
        row2_bar.addSpacing(6)

        self.combo_dl_core = QComboBox()
        self.combo_dl_core.addItems(["Mihomo", "sing-box", "Xray"])
        self.combo_dl_core.setToolTip("测速/AI 检测使用的内核")
        self.combo_dl_core.currentIndexChanged.connect(self.on_dl_core_changed)
        self._grp_dl_core = add_compact_group("测速:", self.combo_dl_core, min_w=80, max_w=92, stretch=0, respect_hint=False)
        row2_bar.addSpacing(6)

        self.spin_timeout = NoWheelSpinBox()
        self.spin_timeout.setButtonSymbols(QSpinBox.ButtonSymbols.NoButtons)
        self.spin_timeout.setAlignment(Qt.AlignCenter)
        self.spin_timeout.setRange(500, 15000)
        self.spin_timeout.setValue(3000)
        self.spin_timeout.setToolTip("延迟测试超时时间（毫秒）")
        self.spin_timeout.valueChanged.connect(lambda: self.set_dirty(True))
        self._grp_timeout = add_compact_group("超时:", self.spin_timeout, min_w=52, max_w=64, stretch=0)

        self.spin_threads = NoWheelSpinBox()
        self.spin_threads.setButtonSymbols(QSpinBox.ButtonSymbols.NoButtons)
        self.spin_threads.setAlignment(Qt.AlignCenter)
        self.spin_threads.setRange(1, 200)
        self.spin_threads.setValue(100)
        self.spin_threads.setToolTip("延迟测试并发数")
        self.spin_threads.valueChanged.connect(lambda: self.set_dirty(True))
        self._grp_threads = add_compact_group("并发:", self.spin_threads, min_w=44, max_w=56, stretch=0)

        self.spin_dl_threads = NoWheelSpinBox()
        self.spin_dl_threads.setButtonSymbols(QSpinBox.ButtonSymbols.NoButtons)
        self.spin_dl_threads.setAlignment(Qt.AlignCenter)
        self.spin_dl_threads.setRange(1, 200)
        self.spin_dl_threads.setValue(15)
        self.spin_dl_threads.setToolTip("下载测速并发数")
        self.spin_dl_threads.valueChanged.connect(lambda: self.set_dirty(True))
        self._grp_dl_threads = add_compact_group("下载:", self.spin_dl_threads, min_w=44, max_w=56, stretch=0)

        row2_bar.addSpacing(4)

        self.combo_filter_proto = QComboBox()
        self.combo_filter_proto.addItem("全部协议")
        self.combo_filter_proto.view().setMinimumWidth(135)
        self.combo_filter_proto.currentIndexChanged.connect(self.schedule_apply_filters)
        self._grp_proto = add_compact_group("协议:", self.combo_filter_proto, min_w=70, max_w=95, stretch=0, respect_hint=False)

        self.edit_filter_name = QLineEdit()
        self.edit_filter_name.textChanged.connect(self.schedule_apply_filters)
        self._grp_name = add_compact_group("名称:", self.edit_filter_name, min_w=48, max_w=120, stretch=3)

        self.edit_filter_server = QLineEdit()
        self.edit_filter_server.textChanged.connect(self.schedule_apply_filters)
        self._grp_server = add_compact_group("地址:", self.edit_filter_server, min_w=56, max_w=120, stretch=3)

        self.combo_filter_port = QComboBox()
        self.combo_filter_port.setEditable(True)
        self.combo_filter_port.setInsertPolicy(QComboBox.NoInsert)
        self.combo_filter_port.addItem("全部")
        self.combo_filter_port.setEditText("")
        self.combo_filter_port.setToolTip("可下拉选择或手动输入端口号，多个用逗号分隔")
        self._port_line_edit = self.combo_filter_port.lineEdit()
        self._port_line_edit.installEventFilter(self)
        self.combo_filter_port.editTextChanged.connect(self.schedule_apply_filters)
        self._grp_port = add_compact_group("端口:", self.combo_filter_port, min_w=76, max_w=80, stretch=1, respect_hint=False)

        self.combo_filter_status = QComboBox()
        self.combo_filter_status.addItems([
            "全部状态", "延迟有效", "速度有效", "GPT✓", "Gemini✓", "GPT/Gem✓", "未测速", "失效/不支持"
        ])
        self.combo_filter_status.view().setMinimumWidth(120)
        self.combo_filter_status.setToolTip("按测试状态 / AI 解锁情况筛选")
        self.combo_filter_status.currentIndexChanged.connect(self.schedule_apply_filters)
        self._grp_status = add_compact_group("状态:", self.combo_filter_status, min_w=98, max_w=112, stretch=0, respect_hint=False)

        self.btn_filter_reset = QPushButton("重置筛选")
        self.btn_filter_reset.setStyleSheet("padding: 3px 8px;")
        self.btn_filter_reset.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        self.btn_filter_reset.clicked.connect(self.reset_filters)
        row2_bar.addWidget(self.btn_filter_reset, 0)

        self.lbl_filter_count = QLabel("显示: 0/0")
        self.lbl_filter_count.setStyleSheet("color: #555555;")
        self.lbl_filter_count.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Preferred)
        row2_bar.addWidget(self.lbl_filter_count, 0)

        layout.addLayout(row2_bar)

        # 节点表格
        self.table_model = NodeTableModel(self)
        self.table = QTableView()
        self.table.setModel(self.table_model)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSortingEnabled(False)
        self.table.setWordWrap(False)
        self.table.setContextMenuPolicy(Qt.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self.show_context_menu)

        header = self.table.horizontalHeader()
        header.setSectionsClickable(True)
        header.setSortIndicatorShown(False)
        header.setHighlightSections(False)
        header.sectionClicked.connect(self.on_header_clicked)
        header.setSectionResizeMode(QHeaderView.Interactive)
        header.setStretchLastSection(True)
        header.setMinimumSectionSize(45)
        header.sectionResized.connect(self.on_table_column_resized)

        # 垂直表头行高固定为紧凑高度，关闭选区高亮扫描避免 Ctrl+A 全选卡顿
        v_header = self.table.verticalHeader()
        v_header.setSectionResizeMode(QHeaderView.Fixed)
        v_header.setDefaultSectionSize(26)
        v_header.setHighlightSections(False)

        self._restoring_column_widths = False
        self.table.setColumnWidth(0, 85)
        self.table.setColumnWidth(1, 220)
        self.table.setColumnWidth(2, 180)
        self.table.setColumnWidth(3, 70)
        self.table.setColumnWidth(4, 95)
        self.table.setColumnWidth(5, 100)
        self.table.setColumnWidth(6, 175)

        self.table.setStyleSheet("""
            QTableView {
                selection-background-color: #b3d7ff;
            }
            QTableView::item:selected {
                background-color: #b3d7ff;
            }
            QTableView::item:selected:!active {
                background-color: #cfe4ff;
            }
        """)
        layout.addWidget(self.table)

        # 底部状态栏
        bottom_bar = QHBoxLayout()
        self.lbl_status = ClickableLabel("就绪 | 当前节点数: 0")
        # 允许长状态文本被压缩，避免它把整个窗口的最小宽度撑大。
        self.lbl_status.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.lbl_status.setMinimumWidth(120)
        self.lbl_status.setToolTip("双击此处可查看详细导入诊断报告")
        self.lbl_status.doubleClicked.connect(self.show_import_report)
        
        self.progress = QProgressBar()
        self.progress.setValue(0)
        self.lbl_elapsed = QLabel("本次测试用时: --")
        self.lbl_elapsed.setMinimumWidth(170)
        self.lbl_elapsed.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        bottom_bar.addWidget(self.lbl_status, stretch=3)
        bottom_bar.addWidget(self.lbl_elapsed)
        bottom_bar.addWidget(self.progress, stretch=1)
        layout.addLayout(bottom_bar)
        
    def init_shortcuts(self):
        QShortcut(QKeySequence.Paste, self).activated.connect(self.import_clipboard)
        sc_copy = QShortcut(QKeySequence.Copy, self.table)
        sc_copy.setContext(Qt.WidgetWithChildrenShortcut)
        sc_copy.activated.connect(self.copy_selected_links)
        sc_del = QShortcut(QKeySequence.Delete, self.table)
        sc_del.setContext(Qt.WidgetWithChildrenShortcut)
        sc_del.activated.connect(self.delete_selected_rows)
        QShortcut(QKeySequence.Save, self).activated.connect(self.save_session)
        QShortcut(QKeySequence.Find, self).activated.connect(self._focus_name_filter)
        self.table.doubleClicked.connect(lambda _index: self.show_selected_detail())

    def _focus_name_filter(self):
        self.edit_filter_name.setFocus()
        self.edit_filter_name.selectAll()

    def open_settings(self):
        cfg = {
            'use_import_proxy': self.use_import_proxy,
            'import_proxy_url': self.import_proxy_url,
            'delay_core_path': self.delay_core_path,
            'dl_core_path': self.dl_core_path,
            'delay_url': self.delay_url,
            'dl_url': self.dl_url,
        }
        dlg = SettingsDialog(self.app_dir, cfg, self)
        if dlg.exec() == QDialog.Accepted:
            new_cfg = dlg.get_values()
            self.use_import_proxy = new_cfg['use_import_proxy']
            self.import_proxy_url = new_cfg['import_proxy_url']
            delay_core = self.idx_to_core(self.combo_delay_core.currentIndex())
            dl_core = self.idx_to_core(self.combo_dl_core.currentIndex())
            if new_cfg['delay_core_path']:
                self.delay_core_path = new_cfg['delay_core_path']
                self._custom_delay_paths[delay_core] = self.delay_core_path
            else:
                self._custom_delay_paths.pop(delay_core, None)
                self.delay_core_path = self.default_core_path(delay_core)
            if new_cfg['dl_core_path']:
                self.dl_core_path = new_cfg['dl_core_path']
                self._custom_dl_paths[dl_core] = self.dl_core_path
            else:
                self._custom_dl_paths.pop(dl_core, None)
                self.dl_core_path = self.default_core_path(dl_core)
            self.delay_url = new_cfg['delay_url'] or self.delay_url
            self.dl_url = new_cfg['dl_url'] or self.dl_url
            self.set_dirty(True)
            proxy_tip = f"代理已开启({self.import_proxy_url})" if self.use_import_proxy else "代理已关闭"
            self.show_temp_status(f"参数设置已更新（{proxy_tip}，记得点击“保存配置”）", 4000)

    def default_core_path(self, core_type: str) -> str:
        mapping = {'mihomo': 'mihomo.exe', 'singbox': 'sing-box.exe', 'xray': 'xray.exe'}
        name = mapping[core_type]
        if sys.platform != 'win32':
            name = name.replace('.exe', '')
        return os.path.join(self.app_dir, name)

    def idx_to_core(self, idx: int) -> str:
        cores = ('mihomo', 'singbox', 'xray')
        return cores[idx] if 0 <= idx < len(cores) else 'mihomo'

    def on_delay_core_changed(self):
        core = self.idx_to_core(self.combo_delay_core.currentIndex())
        self.delay_core_path = self._custom_delay_paths.get(core) or self.default_core_path(core)
        self.set_dirty(True)

    def on_dl_core_changed(self):
        core = self.idx_to_core(self.combo_dl_core.currentIndex())
        self.dl_core_path = self._custom_dl_paths.get(core) or self.default_core_path(core)
        self.set_dirty(True)

    def on_table_column_resized(self, logical_index: int, old_size: int, new_size: int):
        if not self._restoring_column_widths and old_size != new_size:
            self.set_dirty(True)

    def restore_column_widths(self, widths):
        """恢复前 6 列的用户宽度；最后一列继续自动填充剩余空间。"""
        if not isinstance(widths, list):
            return
        header = self.table.horizontalHeader()
        self._restoring_column_widths = True
        try:
            for index, value in enumerate(widths[:6]):
                try:
                    width = max(header.minimumSectionSize(), min(int(value), 2000))
                except (TypeError, ValueError):
                    continue
                self.table.setColumnWidth(index, width)
        finally:
            self._restoring_column_widths = False

    def get_visual_ordered_nodes(self):
        total = len(self.nodes)
        if not hasattr(self, 'table_model') or len(self.table_model.all_order) != total:
            return list(self.nodes)
        return [self.nodes[idx] for idx in self.table_model.all_order if 0 <= idx < total]

    def _snapshot_table_state(self):
        sel_ids = set(self.get_selected_node_indices())
        cur_idx = self.table.currentIndex()
        cur_node_id = self.table_model.node_index(cur_idx.row()) if cur_idx.isValid() else None
        cur_col = cur_idx.column() if cur_idx.isValid() else 0
        v_val = self.table.verticalScrollBar().value()
        return sel_ids, cur_node_id, cur_col, v_val

    def _restore_table_state(self, sel_ids, cur_node_id, cur_col, v_val):
        sel_model = self.table.selectionModel()
        if sel_model is None:
            return
        last_col = max(0, self.table_model.columnCount() - 1)
        if sel_ids:
            rows = sorted(
                r for r in (self.table_model.row_for_node(nid) for nid in sel_ids)
                if r is not None
            )
            if rows:
                selection = QItemSelection()
                start = prev = rows[0]
                for r in rows[1:]:
                    if r == prev + 1:
                        prev = r
                    else:
                        selection.select(self.table_model.index(start, 0), self.table_model.index(prev, last_col))
                        start = prev = r
                selection.select(self.table_model.index(start, 0), self.table_model.index(prev, last_col))
                sel_model.select(selection, QItemSelectionModel.ClearAndSelect)
        if cur_node_id is not None:
            new_row = self.table_model.row_for_node(cur_node_id)
            if new_row is not None:
                sel_model.setCurrentIndex(
                    self.table_model.index(new_row, max(0, min(cur_col, last_col))),
                    QItemSelectionModel.NoUpdate,
                )
        vbar = self.table.verticalScrollBar()
        vbar.setValue(min(v_val, vbar.maximum()))

    def save_session(self, _checked: bool = False, *, wait_done: bool = False) -> bool:
        # 主线程只做轻量字典浅拷贝快照（3万节点约10~15ms），序列化与落盘全交后台线程，彻底消除UI卡顿。
        if self.save_worker is not None and self.save_worker.isRunning():
            if wait_done:
                if not self.save_worker.wait(15000):
                    QMessageBox.warning(self, "保存提示", "上次后台保存尚未完成，请稍后再试。")
                    return False
                if self.save_worker.success and self._save_generation == self.save_worker.gen:
                    self.set_dirty(False)
                    return True
            else:
                self._resave_pending = True
                self.show_temp_status("正在保存上一份会话，完成后将自动保存最新更改...", 2500)
                return True

        try:
            ordered_nodes = [dict(n) for n in self.get_visual_ordered_nodes()]
            gen = self._save_generation
            data = {
                'version': SESSION_VERSION,
                'settings': {
                    'delay_core_idx': self.combo_delay_core.currentIndex(),
                    'delay_core_path': self.delay_core_path,
                    'dl_core_idx': self.combo_dl_core.currentIndex(),
                    'dl_core_path': self.dl_core_path,
                    'use_import_proxy': self.use_import_proxy,
                    'import_proxy_url': self.import_proxy_url,
                    'insecure': self.chk_insecure.isChecked(),
                    'timeout': self.spin_timeout.value(),
                    'threads': self.spin_threads.value(),
                    'dl_threads': self.spin_dl_threads.value(),
                    'delay_url': self.delay_url,
                    'dl_url': self.dl_url,
                    'table_column_widths': [self.table.columnWidth(i) for i in range(6)],
                    'filter_proto': self.combo_filter_proto.currentText(),
                    'filter_name': self.edit_filter_name.text(),
                    'filter_server': self.edit_filter_server.text(),
                    'filter_port': self.combo_filter_port.currentText(),
                    'filter_status': self.combo_filter_status.currentText(),
                    'sort_col': self.sort_col,
                    'sort_order': int(self.sort_order.value if hasattr(self.sort_order, 'value') else self.sort_order),
                },
                'nodes': ordered_nodes
            }
        except Exception as e:
            error_text = f"{type(e).__name__}: {e}"
            self.lbl_status.setText(f"保存失败：{error_text}")
            QMessageBox.critical(self, "保存失败", error_text)
            return False

        self._resave_pending = False
        self.btn_save.setEnabled(False)
        self.btn_save.setText("保存中...")
        self.show_temp_status(f"正在后台保存 {len(ordered_nodes)} 个节点...", 3000)

        worker = SessionSaveWorker(self.session_file, data, gen)
        worker.done_signal.connect(self._on_save_done)
        self.save_worker = worker
        worker.start()

        if wait_done:
            if not worker.wait(30000):
                self.btn_save.setEnabled(True)
                self.btn_save.setText("保存配置")
                QMessageBox.critical(self, "保存失败", "后台保存超时，请重试。")
                return False
            self.btn_save.setEnabled(True)
            self.btn_save.setText("保存配置")
            if worker.success:
                if self._save_generation == gen:
                    self.set_dirty(False)
                return True
            QMessageBox.critical(self, "保存失败", worker.error_text or "未知保存错误")
            return False
        return True

    def _on_save_done(self, ok: bool, count: int, gen: int, err: str):
        # 旧保存线程的晚到信号不能影响当前保存的按钮/状态，也不能误清新 worker。
        current = self.save_worker
        sender = self.sender()
        if sender is not None and current is not sender:
            if sender.isFinished():
                sender.deleteLater()
            else:
                sender.finished.connect(sender.deleteLater)
            return
        self.btn_save.setEnabled(True)
        self.btn_save.setText("保存配置")
        # 必须在触发补存之前释放本轮 worker：done_signal 刚发出时后台线程可能尚未
        # 退出，save_session() 会因 isRunning() 为真而再次把补存挂起，导致丢保存。
        worker = self.save_worker
        if worker is not None and getattr(worker, 'gen', None) == gen:
            worker.wait(200)
            self.save_worker = None
            if worker.isFinished():
                worker.deleteLater()
            else:
                worker.finished.connect(worker.deleteLater)
        if ok:
            if self._save_generation == gen:
                self.set_dirty(False)
            self.show_temp_status(f"已保存配置和 {count} 个节点到 session_data.json", 3000)
            if self._resave_pending:
                self._resave_pending = False
                if self.is_dirty:
                    self.save_session()
        else:
            self._resave_pending = False
            self.lbl_status.setText(f"保存失败：{err}")
            QMessageBox.critical(self, "保存失败", err)

    def load_session(self):
        bak_file = self.session_file + '.bak'
        if not os.path.exists(self.session_file) and not os.path.exists(bak_file):
            return
        self.combo_delay_core.blockSignals(True)
        self.combo_dl_core.blockSignals(True)
        recovered_from_bak = False
        try:
            data = None
            if os.path.exists(self.session_file):
                try:
                    with open(self.session_file, 'rb') as f:
                        data = _json_loads(f.read())
                except Exception:
                    if not os.path.exists(bak_file):
                        raise
            if data is None and os.path.exists(bak_file):
                with open(bak_file, 'rb') as f:
                    data = _json_loads(f.read())
                recovered_from_bak = True
            if not isinstance(data, dict):
                raise ValueError("会话文件最外层必须是 JSON 对象")

            s = data.get('settings', {})
            if not isinstance(s, dict):
                s = {}
            saved_column_widths = s.get('table_column_widths', [])
            if not isinstance(saved_column_widths, list):
                saved_column_widths = []

            # 设置项逐项恢复：单个字段损坏不影响其他设置和节点恢复。
            settings_errors = []

            def restore_setting(key, setter):
                if key not in s:
                    return
                try:
                    setter(s[key])
                except (TypeError, ValueError, OverflowError) as exc:
                    settings_errors.append(f"{key}: {exc}")

            def setting_int(value):
                return _parse_session_int(value)

            def setting_bool(value):
                if not isinstance(value, bool):
                    raise ValueError("必须是 true 或 false")
                return value

            def setting_text(value):
                if not isinstance(value, str):
                    raise ValueError("必须是字符串")
                return value

            def restore_core_index(combo, value):
                idx = setting_int(value)
                if not 0 <= idx < combo.count():
                    raise ValueError("超出可选范围")
                combo.setCurrentIndex(idx)

            restore_setting('delay_core_idx', lambda v: restore_core_index(self.combo_delay_core, v))
            restore_setting('delay_core_path', lambda v: setattr(self, 'delay_core_path', setting_text(v).strip()) if setting_text(v).strip() else None)
            if 'delay_core_path' in s and self.delay_core_path and not any(x.startswith('delay_core_path:') for x in settings_errors):
                self._custom_delay_paths[self.idx_to_core(self.combo_delay_core.currentIndex())] = self.delay_core_path
            restore_setting('dl_core_idx', lambda v: restore_core_index(self.combo_dl_core, v))
            restore_setting('dl_core_path', lambda v: setattr(self, 'dl_core_path', setting_text(v).strip()) if setting_text(v).strip() else None)
            if 'dl_core_path' in s and self.dl_core_path and not any(x.startswith('dl_core_path:') for x in settings_errors):
                self._custom_dl_paths[self.idx_to_core(self.combo_dl_core.currentIndex())] = self.dl_core_path
            restore_setting('use_import_proxy', lambda v: setattr(self, 'use_import_proxy', setting_bool(v)))
            restore_setting('import_proxy_url', lambda v: setattr(self, 'import_proxy_url', setting_text(v)))
            restore_setting('insecure', lambda v: self.chk_insecure.setChecked(setting_bool(v)))
            restore_setting('timeout', lambda v: self.spin_timeout.setValue(setting_int(v)))
            restore_setting('threads', lambda v: self.spin_threads.setValue(setting_int(v)))
            restore_setting('dl_threads', lambda v: self.spin_dl_threads.setValue(setting_int(v)))
            restore_setting('delay_url', lambda v: setattr(self, 'delay_url', setting_text(v)))
            restore_setting('dl_url', lambda v: setattr(self, 'dl_url', setting_text(v)))
            settings_error = (
                "（已忽略无效设置：" + "；".join(settings_errors) + "）"
                if settings_errors else ''
            )

            raw_nodes = data.get('nodes', [])
            if not isinstance(raw_nodes, list):
                raw_nodes = []
            try:
                saved_version = int(data.get('version', 3) or 3)
            except (TypeError, ValueError):
                saved_version = 3
            legacy_result = saved_version < SESSION_VERSION
            valid_nodes = []
            skipped = 0
            migrated = 0
            for n in raw_nodes:
                if not (isinstance(n, dict) and isinstance(n.get('proxy_dict'), dict)):
                    skipped += 1
                    continue
                orig_net = str(n['proxy_dict'].get('network', '') or '')
                _, net_was_dirty = _clean_net_name(orig_net, default='') if orig_net else ('', False)
                proxy, field_errors = coerce_proxy_fields(n['proxy_dict'])
                required_errors, _ = _split_proxy_field_errors(field_errors)
                if required_errors:
                    skipped += 1
                    continue
                n['proxy_dict'] = proxy
                n['type'] = str(proxy.get('type', 'unknown'))
                n['name'] = str(n.get('name') or proxy.get('name') or f"{proxy.get('server', '')}:{proxy.get('port', 0)}")
                n['server'] = str(proxy.get('server', ''))
                n['port'] = int(proxy.get('port', 0) or 0)

                raw_delay = n.get('delay')
                if raw_delay is None or isinstance(raw_delay, bool):
                    n['delay'] = None
                else:
                    try:
                        d_num = float(raw_delay)
                        n['delay'] = None if (d_num != d_num or abs(d_num) == float('inf')) else int(d_num)
                    except (TypeError, ValueError):
                        n['delay'] = None

                raw_speed = n.get('speed')
                if raw_speed is None or isinstance(raw_speed, bool):
                    n['speed'] = None
                else:
                    try:
                        s_num = float(raw_speed)
                        n['speed'] = None if (s_num != s_num or abs(s_num) == float('inf')) else s_num
                    except (TypeError, ValueError):
                        n['speed'] = None

                n['ai'] = str(n.get('ai') or '')
                n['err_tip'] = str(n.get('err_tip') or '')
                n['delay_err'] = str(n.get('delay_err') or n.get('err_tip') or '')
                n['speed_err'] = str(n.get('speed_err') or '')
                n['ai_err'] = str(n.get('ai_err') or '')
                n['raw_link'] = '' if net_was_dirty else str(n.get('raw_link') or '')
                if legacy_result and n.get('delay') == RESULT_CONFIG_INVALID:
                    n['delay'] = RESULT_ENV_FAILED
                    tip = str(n.get('err_tip') or '')
                    n['err_tip'] = ('旧版本结果，建议重测：' + tip).strip('：')
                    # 表格 Tooltip 优先读取 delay_err，迁移时必须同步，否则仍显示旧错误。
                    n['delay_err'] = n['err_tip']
                    migrated += 1
                if legacy_result and n.get('speed') == RESULT_CONFIG_INVALID:
                    n['speed'] = float(RESULT_ENV_FAILED)
                    n['speed_err'] = '旧版本结果，建议重测'
                    migrated += 1
                valid_nodes.append(n)
            self.nodes = valid_nodes
            self.refresh_table()

            # 恢复筛选条件。先刷新协议/端口选项，再设置值，避免控件选项尚未生成。
            def restore_filter_text(key, setter):
                value = s.get(key)
                if isinstance(value, str):
                    setter(value)

            # 恢复筛选条件时阻塞信号，避免连续触发防抖定时器和二次整表重建。
            filter_widgets = (
                self.combo_filter_proto, self.edit_filter_name, self.edit_filter_server,
                self.combo_filter_port, self.combo_filter_status,
            )
            for widget in filter_widgets:
                widget.blockSignals(True)
            try:
                restore_filter_text(
                    'filter_proto',
                    lambda value: self.combo_filter_proto.setCurrentIndex(
                        max(0, self.combo_filter_proto.findText(value))
                    )
                )
                restore_filter_text('filter_name', self.edit_filter_name.setText)
                restore_filter_text('filter_server', self.edit_filter_server.setText)
                restore_filter_text('filter_port', self.combo_filter_port.setEditText)
                restore_filter_text(
                    'filter_status',
                    lambda value: self.combo_filter_status.setCurrentIndex(
                        max(0, self.combo_filter_status.findText(value))
                    )
                )
            finally:
                for widget in filter_widgets:
                    widget.blockSignals(False)

            # 节点已按保存时的视觉顺序写入文件，恢复排序指示即可，不重复排序。
            try:
                saved_sort_col = int(s.get('sort_col', -1))
                saved_sort_order = int(s.get('sort_order', int(Qt.AscendingOrder)))
                if 0 <= saved_sort_col < self.table_model.columnCount() and saved_sort_order in (
                    int(Qt.AscendingOrder), int(Qt.DescendingOrder)
                ):
                    self.sort_col = saved_sort_col
                    self.sort_order = Qt.SortOrder(saved_sort_order)
                    header = self.table.horizontalHeader()
                    header.setSortIndicator(saved_sort_col, self.sort_order)
                    header.setSortIndicatorShown(True)
            except (TypeError, ValueError, OverflowError):
                self.sort_col = -1
                self.sort_order = Qt.AscendingOrder

            self.apply_filters()
            if saved_column_widths:
                QTimer.singleShot(0, lambda widths=saved_column_widths: self.restore_column_widths(widths))
            extra = settings_error
            if migrated:
                extra += f"（已迁移 {migrated} 条旧版本失败结果）"
            if skipped:
                extra += f"（跳过 {skipped} 条字段非法的节点）"
            if recovered_from_bak:
                extra = "（主会话文件损坏，已从 .bak 自动恢复）" + extra
            self.show_temp_status(f"已恢复上次保存的配置和 {len(self.nodes)} 个节点{extra}", 3000)
        except Exception as e:
            QMessageBox.warning(self, "恢复配置失败", f"读取 session_data.json 出错，已跳过：\n{e}")
        finally:
            self.combo_delay_core.blockSignals(False)
            self.combo_dl_core.blockSignals(False)

    def on_header_clicked(self, col: int):
        if self._task_running():
            return
        if self.sort_col == col:
            self.sort_order = (
                Qt.DescendingOrder if self.sort_order == Qt.AscendingOrder else Qt.AscendingOrder
            )
        else:
            self.sort_col = col
            self.sort_order = Qt.AscendingOrder

        sel_ids, cur_node_id, cur_col, _ = self._snapshot_table_state()
        self.table_model.sort(col, self.sort_order)
        header = self.table.horizontalHeader()
        header.setSortIndicator(col, self.sort_order)
        header.setSortIndicatorShown(True)
        self.apply_filters(preserve_state=(sel_ids, cur_node_id, cur_col, 0))
        self.set_dirty(True)

    def update_filter_options(self):
        cur_proto = self.combo_filter_proto.currentText()
        protos = sorted({str(n.get('type', '')).upper() for n in self.nodes if n.get('type')})
        desired_protos = ["全部协议"] + protos
        current_protos = [self.combo_filter_proto.itemText(i) for i in range(self.combo_filter_proto.count())]
        if current_protos != desired_protos:
            self.combo_filter_proto.blockSignals(True)
            try:
                self.combo_filter_proto.clear()
                self.combo_filter_proto.addItems(desired_protos)
                idx = self.combo_filter_proto.findText(cur_proto)
                self.combo_filter_proto.setCurrentIndex(idx if idx >= 0 else 0)
            finally:
                self.combo_filter_proto.blockSignals(False)

        cur_port = self.combo_filter_port.currentText().strip()
        port_counts = {}
        for n in self.nodes:
            try:
                pv = int(n.get('port', 0) or 0)
            except (TypeError, ValueError):
                pv = 0
            if pv > 0:
                port_counts[pv] = port_counts.get(pv, 0) + 1
        sorted_ports = [str(p) for p, _cnt in sorted(port_counts.items(), key=lambda kv: (-kv[1], kv[0]))[:100]]
        desired_ports = ["全部"] + sorted_ports
        current_ports = [self.combo_filter_port.itemText(i) for i in range(self.combo_filter_port.count())]
        if current_ports != desired_ports:
            self.combo_filter_port.blockSignals(True)
            try:
                self.combo_filter_port.clear()
                self.combo_filter_port.addItems(desired_ports)
                if cur_port and cur_port != "全部":
                    self.combo_filter_port.setEditText(cur_port)
                else:
                    self.combo_filter_port.setCurrentIndex(0)
                    if not cur_port:
                        self.combo_filter_port.setEditText("")
            finally:
                self.combo_filter_port.blockSignals(False)

    def _node_matches_filter(self, n: dict, proto_f: str, name_f: str, server_f: str, ports_f: set, status_f: str) -> bool:
        if proto_f and proto_f != "全部协议":
            if str(n.get('type', '')).upper() != proto_f:
                return False
        if name_f and name_f not in str(n.get('name', '')).lower():
            return False
        if server_f and server_f not in str(n.get('server', '')).lower():
            return False
        if ports_f:
            try:
                p_str = str(int(n.get('port', 0) or 0))
            except (TypeError, ValueError):
                p_str = "0"
            if p_str not in ports_f:
                return False
        if status_f and status_f != "全部状态":
            delay = n.get('delay')
            speed = n.get('speed')
            ai = str(n.get('ai', '') or '')
            d_ok = isinstance(delay, (int, float)) and not isinstance(delay, bool) and delay > 0
            s_ok = isinstance(speed, (int, float)) and not isinstance(speed, bool) and speed > 0
            d_bad = isinstance(delay, (int, float)) and not isinstance(delay, bool) and delay < 0
            s_bad = isinstance(speed, (int, float)) and not isinstance(speed, bool) and speed < 0

            if status_f == "延迟有效":
                return d_ok
            elif status_f == "速度有效":
                return s_ok
            elif status_f == "GPT✓":
                return bool(ai) and ('GPT✓' in ai)
            elif status_f == "Gemini✓":
                return bool(ai) and ('Gemini✓' in ai)
            elif status_f in ("GPT/Gem✓", "GPT+Gemini双✓"):
                return bool(ai) and ('GPT✓' in ai) and ('Gemini✓' in ai)
            elif status_f == "未测速":
                return (delay is None and speed is None and not ai)
            elif status_f == "失效/不支持":
                ai_bad = bool(ai) and '✓' not in ai and (
                    '✗' in ai or '不支持' in ai or '环境失败' in ai or '检测异常' in ai
                )
                return (d_bad or s_bad or ai_bad)
            else:
                return True
        return True

    def schedule_apply_filters(self, *_args):
        """合并连续输入事件，避免每敲一个字符就扫描整张大表。"""
        self._filter_timer.start()

    def apply_filters(self, preserve_state=None):
        if self._filter_timer.isActive():
            self._filter_timer.stop()
        proto_f = self.combo_filter_proto.currentText().strip()
        name_f = self.edit_filter_name.text().strip().lower()
        server_f = self.edit_filter_server.text().strip().lower()
        raw_port = self.combo_filter_port.currentText().strip()
        ports_f = set()
        if raw_port and raw_port not in ("全部", "全部端口"):
            ports_f = {x.strip() for x in re.split(r'[,，\s]+', raw_port) if x.strip()}
        status_f = self.combo_filter_status.currentText().strip()

        total = len(self.table_model.all_order)
        if proto_f == "全部协议" and not name_f and not server_f and not ports_f and status_f == "全部状态":
            visible_indices = list(self.table_model.all_order)
        else:
            nodes = self.nodes
            visible_indices = [
                idx for idx in self.table_model.all_order
                if 0 <= idx < len(nodes) and self._node_matches_filter(nodes[idx], proto_f, name_f, server_f, ports_f, status_f)
            ]

        if preserve_state is None and visible_indices == self.table_model.order:
            # 顺序未变化时跳过几万行选区快照，避免 Ctrl+A 后空扫描。
            changed = False
        else:
            state = preserve_state if preserve_state is not None else self._snapshot_table_state()
            changed = self.table_model.set_filtered_order(visible_indices)
            if changed:
                self._restore_table_state(*state)

        visible = len(visible_indices)

        # 根据当前可见的最大序号位数精确自适应宽度，左右留出适量呼吸感，永不截断
        fm = self.table.verticalHeader().fontMetrics()
        max_num_str = str(max(visible, 99))
        text_w = fm.horizontalAdvance(max_num_str) if hasattr(fm, 'horizontalAdvance') else fm.width(max_num_str)
        needed_w = max(36, text_w + 14)
        v_hdr = self.table.verticalHeader()
        v_hdr.setFixedWidth(needed_w)

        self.lbl_filter_count.setText(f"显示: {visible}/{total}")
        if not self._task_running():
            self._status_timer.stop()
            self.lbl_status.setText(self.get_summary_text())

    def reset_filters(self):
        self._filter_timer.stop()
        widgets = (
            self.combo_filter_proto, self.edit_filter_name, self.edit_filter_server,
            self.combo_filter_port, self.combo_filter_status
        )
        for w in widgets:
            w.blockSignals(True)
        try:
            self.combo_filter_proto.setCurrentIndex(0)
            self.edit_filter_name.clear()
            self.edit_filter_server.clear()
            self.combo_filter_port.setCurrentIndex(0)
            self.combo_filter_port.setEditText("")
            self.combo_filter_status.setCurrentIndex(0)
        finally:
            for w in widgets:
                w.blockSignals(False)
        self.apply_filters()
    def refresh_table(self):
        self._flush_node_updates()
        self._filter_timer.stop()
        self.table_model.reset_nodes()
        self.sort_col = -1
        self.table.horizontalHeader().setSortIndicatorShown(False)
        self.update_filter_options()
        self.apply_filters()

    def _reload_nodes_preserving_sort(self, new_nodes):
        """替换节点列表并刷新表格，同时恢复用户当前的排序状态。"""
        sort_col, sort_order = self.sort_col, self.sort_order
        self.nodes = new_nodes
        self.refresh_table()
        if 0 <= sort_col < self.table_model.columnCount():
            # refresh_table 会清空排序，这里恢复排序与指示器。
            self.table_model.sort(sort_col, sort_order)
            self.sort_col = sort_col
            self.sort_order = sort_order
            header = self.table.horizontalHeader()
            header.setSortIndicator(sort_col, sort_order)
            header.setSortIndicatorShown(True)
            self.apply_filters()

    def _active_import_proxy(self) -> str:
        return self.import_proxy_url if self.use_import_proxy else ""

    def show_import_report(self):
        stats = get_parse_stats() or {}
        samples = stats.get('failed_samples') or []
        unsupported = stats.get('unsupported_protocols') or {}
        failed = stats.get('failed_protocols') or {}
        warning_samples = stats.get('warning_samples') or []
        warning_protocols = stats.get('warning_protocols') or {}

        lines = ["【节点导入诊断报告】\n"]
        if unsupported:
            lines.append("未支持协议统计：" + ", ".join(f"{k}({v})" for k, v in sorted(unsupported.items())))
        if failed:
            lines.append("解析失败统计：" + ", ".join(f"{k}({v})" for k, v in sorted(failed.items())))
        if warning_protocols:
            lines.append("参数警告统计：" + ", ".join(f"{k}({v})" for k, v in sorted(warning_protocols.items())))
        lines.append(
            f"\n共记录 {len(samples)} 条失败样本（每种协议最多展示 10 条，避免单一协议占满列表）：\n"
            + "-" * 55
        )

        # 按协议分组展示，保证 SS/Trojan/VLESS/VMess 等失败类型都能看到样本。
        grouped_samples = {}
        for item in samples:
            protocol = str(item.get('protocol', 'unknown')).lower()
            grouped_samples.setdefault(protocol, []).append(item)

        sample_index = 0
        for protocol in sorted(grouped_samples):
            protocol_samples = grouped_samples[protocol]
            total_failed = failed.get(protocol, 0) + unsupported.get(protocol, 0)
            lines.append(
                f"\n【{protocol.upper()}】失败 {total_failed} 条，展示样本 {len(protocol_samples)} 条"
            )
            for item in protocol_samples:
                sample_index += 1
                lines.append(
                    f"{sample_index}. 失败原因: {item.get('reason', '未知')}"
                )
                lines.append(f"   链接片段: {item.get('link', '')}\n")

        if warning_samples:
            lines.append("\n" + "-" * 55 + "\n【成功导入但存在参数疑点的节点】")
            warning_index = 0
            for item in warning_samples:
                warning_index += 1
                lines.append(f"\n{warning_index}. [{str(item.get('protocol', 'unknown')).upper()}] {item.get('reason', '参数疑点')}")
                lines.append(f"   原始链接: {item.get('link', '')}")

        dlg = DetailDialog("导入未识别/失败详情", "\n".join(lines), self)
        dlg.exec()

    def _start_import_parse(self, *, text: str = "", file_path: str = ""):
        if self._task_running():
            QMessageBox.warning(self, "提示", "任务或订阅下载进行中，请稍候再导入节点。")
            return
        for b in self.list_edit_buttons:
            b.setEnabled(False)
        # 新的导入会覆盖上一轮诊断结果，先清掉旧的订阅异常悬浮提示。
        self.lbl_status.setToolTip("")
        # 不使用 setRange(0, 0) 的忙碌动画，减少主线程持续重绘。
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        self.lbl_status.setText("正在后台读取并解析节点，请稍候...")
        worker = ImportParseWorker(
            text=text, file_path=file_path, default_insecure=self.chk_insecure.isChecked()
        )
        self.import_worker = worker
        # 绑定具体 worker：连续快速导入时，旧任务的 done 信号不会被误当成新任务处理。
        worker.done_signal.connect(lambda w=worker: self._on_import_parse_done(w))
        worker.start()

    def _on_import_parse_done(self, worker=None):
        if worker is None:
            worker = self.import_worker
        if worker:
            worker.wait(200)
        parsed = worker.parsed if worker else []
        providers = worker.providers if worker else []
        stats = worker.stats if worker else {}
        err = worker.error if worker else ''
        if worker:
            # 结果已取到主线程，及时释放 worker 对大列表的引用。
            worker.parsed = []
            worker.providers = []
        is_latest = worker is self.import_worker
        newer_running = (
            self.import_worker is not None
            and self.import_worker is not worker
            and self.import_worker.isRunning()
        )
        # 结果已取到主线程，释放 import worker（含统计对象与 QThread 本体）。
        if worker is self.import_worker:
            self.import_worker = None
        if worker:
            if worker.isFinished():
                worker.deleteLater()
            else:
                worker.finished.connect(worker.deleteLater)
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        running = (
            (self.worker is not None and self.worker.isRunning())
            or self._url_importing
            or newer_running
        )
        for b in self.list_edit_buttons:
            b.setEnabled(not running)

        if err:
            # 新导入已接管时，旧任务的错误不再弹窗打断当前流程。
            if is_latest:
                self.lbl_status.setText("导入失败")
                QMessageBox.critical(self, "导入失败", err)
            return

        if is_latest or not newer_running:
            set_parse_stats(stats or {})
        if parsed:
            self.nodes.extend(parsed)
            self.refresh_table()
            self.set_dirty(True)
            details = []
            unsupported = stats.get('unsupported_protocols') or {}
            failed = stats.get('failed_protocols') or {}
            warning_protocols = stats.get('warning_protocols') or {}
            if unsupported:
                details.append('未支持 ' + '、'.join(f'{k}({v})' for k, v in sorted(unsupported.items())))
            if failed:
                details.append('解析失败 ' + '、'.join(f'{k}({v})' for k, v in sorted(failed.items())))
            if warning_protocols:
                details.append('参数警告 ' + '、'.join(f'{k}({v})' for k, v in sorted(warning_protocols.items())))
            if stats.get('invalid') and not failed:
                details.append(f"无效配置 {stats['invalid']} 条")
            raw_count = stats.get('raw_records')
            audit = f"识别 {len(parsed)}/{raw_count}" if raw_count is not None else f"成功导入 {len(parsed)} 个节点"
            suffix = ('；' + '；'.join(details)) if details else ''
            if failed or unsupported or warning_protocols:
                suffix += " (可双击状态栏查看详情)"
                self.lbl_status.setToolTip("双击底部状态栏查看详细导入诊断报告")
            else:
                self.lbl_status.setToolTip("")
            # 新导入仍在进行时只合并节点，不覆盖“正在后台读取”的状态提示。
            if not newer_running:
                status_msg = f"{audit}{suffix} | 总计: {len(self.nodes)}"
                self.lbl_status.setText(status_msg)
                self._last_progress_text = status_msg

        if providers and is_latest:
            for b in self.list_edit_buttons:
                b.setEnabled(False)
            self.lbl_status.setText(f"检测到 {len(providers)} 个 proxy-providers，正在并发拉取...")
            self.progress.setMaximum(len(providers))
            self.progress.setValue(0)
            self.provider_worker = ProviderImportWorker(
                providers, default_insecure=self.chk_insecure.isChecked(), proxy_url=self._active_import_proxy()
            )
            self.provider_worker.step_signal.connect(
                lambda d, t, name: (
                    self.progress.setValue(d),
                    self.lbl_status.setText(f"正在拉取订阅集 ({d}/{t}): {name}")
                )
            )
            self.provider_worker.done_signal.connect(self._on_providers_done)
            self.provider_worker.start()
            return

        if not parsed and is_latest and not newer_running:
            unsupported = stats.get('unsupported_protocols') or {}
            failed = stats.get('failed_protocols') or {}
            report = []
            if unsupported:
                report.append('未支持协议：' + '、'.join(f'{k}（{v}）' for k, v in sorted(unsupported.items())))
            if failed:
                report.append('解析失败：' + '、'.join(f'{k}（{v}）' for k, v in sorted(failed.items())))
            if stats.get('yaml_error'):
                report.append('YAML解析错误：' + str(stats['yaml_error']))
            if stats.get('invalid') and not failed and not stats.get('yaml_error'):
                report.append(f"无效配置：{stats['invalid']} 条")
            detail = ('\n' + '\n'.join(report)) if report else ''
            QMessageBox.warning(self, "导入结果", "未识别到有效的节点链接或配置。" + detail)
            status_msg = f"未识别到有效节点 | 总计: {len(self.nodes)}"
            self.lbl_status.setText(status_msg)
            self._last_progress_text = status_msg

    def add_nodes_from_text(self, text: str):
        self._start_import_parse(text=text)

    def _on_providers_done(self, new_nodes: list, ok_cnt: int, fail_cnt: int):
        if self.provider_worker:
            self.provider_worker.wait(200)
        running = (self.worker is not None and self.worker.isRunning()) or self._url_importing
        for b in self.list_edit_buttons:
            b.setEnabled(not running)
        if new_nodes:
            self.nodes.extend(new_nodes)
            self.refresh_table()
            self.set_dirty(True)
            status = (
                f"订阅集拉取完成（成功 {ok_cnt} / 失败 {fail_cnt}），新增 {len(new_nodes)} 个节点 | 总计: {len(self.nodes)}"
            )
        else:
            status = f"订阅集拉取完成（成功 {ok_cnt} / 失败 {fail_cnt}），未获取到有效节点"
            if ok_cnt and not fail_cnt:
                QMessageBox.information(self, "提示", "订阅集拉取成功，但内容中没有可用节点（可能被排除规则全部过滤）。")
            elif fail_cnt and not ok_cnt:
                QMessageBox.warning(self, "提示", "所有 proxy-providers 拉取失败（请在“参数设置”中开启代理后重试），详情见状态栏。")
            else:
                QMessageBox.warning(self, "提示", f"{fail_cnt} 个订阅集拉取失败，成功的订阅集也没有可用节点，详情见状态栏。")

        worker = self.provider_worker
        error_details = list(getattr(worker, 'error_details', []) or [])
        overflow = int(getattr(worker, 'error_detail_overflow', 0) or 0)
        if error_details or overflow:
            preview = error_details[:10]
            if len(error_details) > 10:
                preview.append(f"另有 {len(error_details) - 10} 条异常明细未显示")
            if overflow:
                preview.append(f"另有 {overflow} 条异常明细因数量限制未保存")
            self.lbl_status.setToolTip("订阅集异常详情：\n" + "\n".join(preview))
            status += f" | 异常详情 {len(error_details) + overflow} 项（鼠标悬停状态栏查看）"
        else:
            # 仅清除上一轮订阅异常提示，保留静态导入诊断的悬浮说明。
            if self.lbl_status.toolTip().startswith("订阅集异常详情："):
                self.lbl_status.setToolTip("")
        self.lbl_status.setText(status)
        # 释放 provider worker（错误明细已复制到主线程）。
        if worker is self.provider_worker:
            self.provider_worker = None
        if worker:
            if worker.isFinished():
                worker.deleteLater()
            else:
                worker.finished.connect(worker.deleteLater)

    def import_clipboard(self):
        if self._task_running():
            QMessageBox.warning(self, "提示", "测试或订阅下载进行中，请稍后再导入节点。")
            return
        text = QApplication.clipboard().text()
        if text.strip():
            self.add_nodes_from_text(text)
        else:
            self.show_temp_status("剪贴板为空，未发现可导入的文本", 2200)

    def import_url(self):
        if self._task_running():
            QMessageBox.warning(self, "提示", "测试或订阅下载进行中，请稍后再导入节点。")
            return
        url, ok = QInputDialog.getText(self, "订阅导入", "请输入订阅链接 (http/https):")
        if ok and url.strip():
            self._url_importing = True
            for b in self.list_edit_buttons:
                b.setEnabled(False)
            self.btn_url.setText("下载中...")
            self.lbl_status.setText("正在后台下载订阅，请稍候...")
            self.url_worker = UrlImportWorker(url.strip(), proxy_url=self._active_import_proxy())
            self.url_worker.success_signal.connect(self._on_url_import_ok)
            self.url_worker.error_signal.connect(self._on_url_import_err)
            self.url_worker.start()

    def _on_url_import_ok(self, content: str):
        worker = self.url_worker
        if worker:
            worker.wait(200)
        self.url_worker = None
        if worker:
            if worker.isFinished():
                worker.deleteLater()
            else:
                worker.finished.connect(worker.deleteLater)
        self._url_importing = False
        self.btn_url.setText("订阅导入")
        running = (self.worker is not None and self.worker.isRunning()) or (
            self.provider_worker is not None and self.provider_worker.isRunning()
        )
        for b in self.list_edit_buttons:
            b.setEnabled(not running)
        self.add_nodes_from_text(content)

    def _on_url_import_err(self, err: str):
        worker = self.url_worker
        if worker:
            worker.wait(200)
        self.url_worker = None
        if worker:
            if worker.isFinished():
                worker.deleteLater()
            else:
                worker.finished.connect(worker.deleteLater)
        self._url_importing = False
        self.btn_url.setText("订阅导入")
        running = (self.worker is not None and self.worker.isRunning()) or (
            self.provider_worker is not None and self.provider_worker.isRunning()
        )
        for b in self.list_edit_buttons:
            b.setEnabled(not running)
        self.lbl_status.setText("订阅下载失败")
        QMessageBox.critical(self, "下载失败", err)

    def import_file(self):
        if self._task_running():
            QMessageBox.warning(self, "提示", "测试或订阅下载进行中，请稍后再导入节点。")
            return
        path, _ = QFileDialog.getOpenFileName(self, "选择节点文件", "", "Text/YAML (*.txt *.yaml *.yml);;All (*.*)")
        if path:
            self._start_import_parse(file_path=path)

    def deduplicate(self):
        """基于规范化配置指纹去重（仅作用于当前筛选可见节点，保留隐藏节点）。"""
        if self._task_running() or not self.nodes:
            return
        if self.save_worker is not None and self.save_worker.isRunning():
            self.show_temp_status("后台正在保存会话，请稍后再执行去重", 2500)
            return
        visible_indices = list(self.table_model.order)
        if not visible_indices:
            self.show_temp_status("当前筛选条件下无可见节点", 2000)
            return

        is_filtered = len(visible_indices) < len(self.nodes)
        hidden_count = len(self.nodes) - len(visible_indices)

        ignored_metadata_keys = {'name', 'ps', 'remark', 'remarks', 'x-import-id', 'x-dep-only'}
        domain_value_keys = {'sni', 'servername', 'host'}
        dns_label_pattern = re.compile(r'[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?')
        kept_nodes = []
        removed_indices = set()
        removed_count = 0

        def normalize_dns_hostname(value):
            """仅统一 ASCII DNS 主机名大小写；保留尾部点号及非主机名文本。"""
            if not isinstance(value, str) or not value or not value.isascii():
                return value
            hostname = value[:-1] if value.endswith('.') else value
            if not hostname or len(hostname) > 253:
                return value
            labels = hostname.split('.')
            if any(
                not label or len(label) > 63
                or dns_label_pattern.fullmatch(label) is None
                for label in labels
            ):
                return value
            return value.lower()

        def normalize_server_addr(value: str) -> str:
            s = str(value or '').strip()
            if s.startswith('[') and s.endswith(']'):
                s = s[1:-1].strip()
            try:
                return str(ipaddress.ip_address(s))
            except ValueError:
                return normalize_dns_hostname(s)

        def normalize_rate_mbps(value):
            if isinstance(value, bool):
                return value
            if isinstance(value, int):
                return value
            s = str(value or '').strip().lower()
            m = re.fullmatch(r'(\d+)\s*(?:mbps|m)?', s)
            return int(m.group(1)) if m else s

        def canonicalize_proxy(raw_proxy: dict, node: dict) -> dict:
            p = {k: v for k, v in raw_proxy.items() if str(k).lower() not in ignored_metadata_keys and v is not None}
            protocol = str(p.get('type') or node.get('type') or '').strip().lower()
            if protocol == 'socks':
                protocol = 'socks5'
            elif protocol == 'https':
                # 与 normalize_yaml_proxy 一致：https 统一为 http + TLS。
                protocol = 'http'
                p['tls'] = True
            server = normalize_server_addr(p.get('server') or node.get('server') or '')
            port_value = p.get('port', node.get('port'))
            if not protocol or not server or port_value in (None, ''):
                raise ValueError('缺少协议、服务器或端口')
            p['type'] = protocol
            p['server'] = server
            p['port'] = parse_port_value(port_value)

            if 'dialer-proxy' in p:
                dp_clean = str(p['dialer-proxy'] or '').strip()
                if dp_clean:
                    p['dialer-proxy'] = dp_clean
                else:
                    p.pop('dialer-proxy', None)

            # 统一 SNI / servername；两者冲突时不静默丢弃信息
            sni_val = p.pop('sni', None)
            srv_name_val = p.pop('servername', None)
            sni_candidates = []
            for cand in (sni_val, srv_name_val):
                text = str(cand or '').strip()
                if text:
                    sni_candidates.append(normalize_dns_hostname(text))
            if len(set(sni_candidates)) > 1:
                raise ValueError('SNI 与 servername 冲突，无法安全判定身份')
            if sni_candidates:
                p['sni'] = sni_candidates[0]

            # 统一 ALPN 与 uTLS 指纹大小写
            if 'alpn' in p:
                alpn_list = _normalize_alpn_values(p['alpn']) or []
                alpn_clean = [a.lower() for a in alpn_list if a]
                if alpn_clean:
                    p['alpn'] = alpn_clean
                else:
                    p.pop('alpn', None)
            if 'client-fingerprint' in p:
                fp = str(p['client-fingerprint'] or '').strip().lower()
                if fp:
                    p['client-fingerprint'] = fp
                else:
                    p.pop('client-fingerprint', None)

            # Reality：空 short-id 视为未配置；VLESS 的 Reality 必然启用 TLS
            reality_opts = p.get('reality-opts')
            if isinstance(reality_opts, dict):
                reality = dict(reality_opts)
                if not str(reality.get('short-id') or '').strip():
                    reality.pop('short-id', None)
                p['reality-opts'] = reality
                if protocol == 'vless':
                    p['tls'] = True

            # 协议默认值与别名归一
            if protocol == 'ss':
                cipher = str(p.get('cipher') or '').strip().lower()
                p['cipher'] = 'chacha20-ietf-poly1305' if cipher == 'chacha20-poly1305' else cipher
                plugin_name = str(p.get('plugin') or '').strip().lower()
                if plugin_name in ('obfs', 'obfs-local', 'simple-obfs'):
                    opts = p.get('plugin-opts') if isinstance(p.get('plugin-opts'), dict) else {}
                    mode = str(opts.get('mode') or opts.get('obfs') or '').strip()
                    host = str(opts.get('host') or opts.get('obfs-host') or '').strip()
                    obfs_opts = {}
                    if mode:
                        obfs_opts['mode'] = mode
                    if host:
                        obfs_opts['host'] = host
                    p['plugin'] = 'obfs'
                    p['plugin-opts'] = obfs_opts
            elif protocol == 'vmess':
                if p.get('alterId') in (0, '0', None):
                    p.pop('alterId', None)
                if str(p.get('cipher') or 'auto').strip().lower() == 'auto':
                    p.pop('cipher', None)
                if not p.get('tls'):
                    p.pop('tls', None)
            elif protocol == 'vless':
                enc = str(p.get('encryption') or '').strip()
                if enc.lower() in ('', 'none'):
                    p.pop('encryption', None)
                if not p.get('tls') and not p.get('reality-opts'):
                    p.pop('tls', None)
            elif protocol == 'trojan':
                # Trojan 固定走 TLS，去掉隐式默认差异
                p.pop('tls', None)
            elif protocol == 'hysteria':
                if str(p.get('protocol') or 'udp').strip().lower() == 'udp':
                    p.pop('protocol', None)
                for rk in ('up', 'down'):
                    p[rk] = normalize_rate_mbps(p.get(rk, 50))
            elif protocol == 'tuic':
                if str(p.get('congestion-controller') or 'bbr').strip().lower() == 'bbr':
                    p.pop('congestion-controller', None)
                if str(p.get('udp-relay-mode') or 'native').strip().lower() == 'native':
                    p.pop('udp-relay-mode', None)
            elif protocol == 'wireguard':
                addrs = sorted({_wireguard_address_key(a) for a in _wireguard_addresses(p) if _wireguard_address_key(a)})
                p['x-addresses'] = addrs
                p.pop('ip', None)
                p.pop('ipv6', None)
            elif protocol == 'mieru':
                # 单绑定 Mieru 统一掉有/无 x-port-bindings 的差异
                xb = p.get('x-port-bindings')
                if isinstance(xb, list) and len(xb) == 1 and isinstance(xb[0], dict):
                    b0 = xb[0]
                    t0 = str(p.get('transport') or 'TCP').upper()
                    if str(b0.get('protocol') or '').upper() == t0:
                        if p.get('x-port-range') and b0.get('portRange') == p.get('x-port-range'):
                            p.pop('x-port-bindings', None)
                        elif not p.get('x-port-range') and b0.get('port') == p['port']:
                            p.pop('x-port-bindings', None)

            # 传输层规范化
            if protocol in ('vmess', 'vless', 'trojan'):
                net, _ = _clean_net_name(p.get('network', 'tcp'), default='tcp')
                if net == 'kcp':
                    net = 'mkcp'
                if 'kcp-opts' in p and 'mkcp-opts' not in p:
                    p['mkcp-opts'] = p.pop('kcp-opts')
                if net == 'ws' and isinstance(p.get('ws-opts'), dict) and p['ws-opts'].get('v2ray-http-upgrade'):
                    ws = p.pop('ws-opts')
                    net = 'httpupgrade'
                    hu = {'path': ws.get('path') or '/'}
                    host_val = (ws.get('headers') or {}).get('Host') or (ws.get('headers') or {}).get('host') or ''
                    if host_val:
                        hu['host'] = str(host_val).strip()
                    p['httpupgrade-opts'] = hu
                if net in ('', 'tcp'):
                    p.pop('network', None)
                else:
                    p['network'] = net
                if net == 'ws' and isinstance(p.get('ws-opts'), dict):
                    ws = dict(p['ws-opts'])
                    ws['path'] = ws.get('path') or '/'
                    if ws.get('max-early-data') in (0, '0', None):
                        ws.pop('max-early-data', None)
                    if isinstance(ws.get('headers'), dict):
                        hdrs = {str(hk).lower(): str(hv).strip() for hk, hv in ws['headers'].items() if str(hv).strip()}
                        if hdrs:
                            ws['headers'] = hdrs
                        else:
                            ws.pop('headers', None)
                    p['ws-opts'] = ws
                elif net == 'httpupgrade' and isinstance(p.get('httpupgrade-opts'), dict):
                    hu = dict(p['httpupgrade-opts'])
                    hu['path'] = hu.get('path') or '/'
                    if not hu.get('host'):
                        hu.pop('host', None)
                    p['httpupgrade-opts'] = hu
                elif net == 'xhttp' and isinstance(p.get('xhttp-opts'), dict):
                    xh = _to_mihomo_xhttp_opts(p['xhttp-opts'])
                    xh['path'] = xh.get('path') or '/'
                    xh.pop('x-extra-types', None)
                    # Mihomo 没有对应字段的 Xray extra（如 downloadSettings）也参与
                    # 去重身份，否则仅该项不同的 XHTTP 节点会被误合并。
                    unmapped = _unmapped_xhttp_extra(p['xhttp-opts'])
                    if isinstance(unmapped, dict):
                        unmapped.pop(_XHTTP_EXTRA_TYPE_METADATA_KEY, None)
                        unmapped = {
                            k: v for k, v in unmapped.items()
                            if v not in (None, '', {}, [])
                        }
                        if unmapped:
                            xh['x-extra-unmapped'] = unmapped
                    p['xhttp-opts'] = xh
                elif net == 'h2' and isinstance(p.get('h2-opts'), dict):
                    h2 = dict(p['h2-opts'])
                    h2['path'] = h2.get('path') or '/'
                    if isinstance(h2.get('host'), str):
                        h2['host'] = [h.strip() for h in h2['host'].split(',') if h.strip()]
                    p['h2-opts'] = h2
                elif net == 'http' and isinstance(p.get('http-opts'), dict):
                    ho = dict(p['http-opts'])
                    paths = ho.get('path') or ['/']
                    ho['path'] = [paths] if isinstance(paths, str) else list(paths)
                    if isinstance(ho.get('headers'), dict):
                        hdrs = {}
                        for hk, hv in ho['headers'].items():
                            val = [hv] if isinstance(hv, str) else list(hv or [])
                            if val:
                                hdrs[str(hk).lower()] = val
                        if hdrs:
                            ho['headers'] = hdrs
                        else:
                            ho.pop('headers', None)
                    p['http-opts'] = ho
            return p

        def normalize_value(value, parent_key=None):
            if isinstance(value, dict):
                normalized = {}
                for key, item in value.items():
                    if not isinstance(key, (str, int, float, bool)):
                        raise TypeError('配置字典包含不支持的键类型')
                    key_text = str(key)
                    normalized[key_text] = normalize_value(item, key_text)
                return {key: normalized[key] for key in sorted(normalized)}
            if isinstance(value, (list, tuple)):
                return [normalize_value(item, parent_key) for item in value]
            if isinstance(value, float) and not math.isfinite(value):
                raise ValueError('配置不允许 NaN/Infinity')
            if value is None or isinstance(value, (str, int, float, bool)):
                if isinstance(value, str) and str(parent_key).lower() in domain_value_keys:
                    return normalize_dns_hostname(value)
                return value
            raise TypeError(f'不支持的配置值类型: {type(value).__name__}')

        lookup_cache = [None]
        fp_cache = {}
        seen_kept = {}
        remap_refs = {}
        unsafe_count = 0

        def get_lookup_multi():
            if lookup_cache[0] is None:
                lookup_cache[0] = _build_proxy_name_lookup_multi(self.nodes)
            return lookup_cache[0]

        def resolve_dep_candidates(scope: str, dialer: str):
            global_multi, scoped_multi = get_lookup_multi()
            if scope:
                candidates = list(scoped_multi.get((scope, dialer), []))
            else:
                candidates = list(global_multi.get(dialer, []))
            if len(candidates) > 1:
                sigs = []
                for cand_idx in candidates:
                    cand_node = self.nodes[cand_idx] if 0 <= cand_idx < len(self.nodes) else None
                    cand_proxy = cand_node.get('proxy_dict') if isinstance(cand_node, dict) and isinstance(cand_node.get('proxy_dict'), dict) else None
                    sigs.append(
                        {k: v for k, v in cand_proxy.items() if k not in ('name', 'x-import-id')}
                        if cand_proxy else None
                    )
                if sigs and sigs[0] is not None and all(sig == sigs[0] for sig in sigs):
                    return [candidates[0]]
            return candidates

        def compute_fingerprint(node_idx: int, visiting: set) -> str:
            if node_idx in fp_cache:
                return fp_cache[node_idx]
            if node_idx in visiting:
                raise _UnsafeIdentity('前置代理存在循环依赖')
            node = self.nodes[node_idx]
            proxy = node.get('proxy_dict') if isinstance(node, dict) else None
            if not isinstance(proxy, dict):
                raise ValueError('缺少 proxy_dict')
            canon_proxy = canonicalize_proxy(proxy, node)
            dp = str(canon_proxy.get('dialer-proxy') or '').strip()
            if dp:
                scope = str(proxy.get('x-import-id') or '')
                candidates = resolve_dep_candidates(scope, dp)
                if not candidates:
                    raise _UnsafeIdentity('前置代理缺失')
                if len(candidates) > 1:
                    raise _UnsafeIdentity('前置代理同名歧义')
                dep_idx = candidates[0]
                if dep_idx == node_idx:
                    raise _UnsafeIdentity('前置代理自引用')
                canon_proxy['x-dialer-fp'] = compute_fingerprint(dep_idx, visiting | {node_idx})
                canon_proxy.pop('dialer-proxy', None)
            canonical = normalize_value(canon_proxy)
            # 仅保留 128-bit 摘要作为指纹，避免数万节点常驻完整规范化 JSON 字符串；
            # 链式节点嵌入 x-dialer-fp 时也不会随依赖深度放大内存。
            fp = hashlib.blake2b(
                _json_dumps_str(canonical, sort_keys=True).encode('utf-8'),
                digest_size=16,
            ).hexdigest()
            fp_cache[node_idx] = fp
            return fp

        # 预先建立“节点索引 -> 引用它的节点索引”关系，避免删除前置后静默改坏作用域。
        refs_by_target = {}
        ambiguous_targets = set()
        for ref_idx, ref_node in enumerate(self.nodes):
            if not isinstance(ref_node, dict):
                continue
            rp = ref_node.get('proxy_dict') if isinstance(ref_node.get('proxy_dict'), dict) else None
            if not rp:
                continue
            rdp = str(rp.get('dialer-proxy') or '').strip()
            if not rdp:
                continue
            candidates = resolve_dep_candidates(str(rp.get('x-import-id') or ''), rdp)
            if len(candidates) == 1:
                refs_by_target.setdefault(candidates[0], []).append(ref_idx)
            elif len(candidates) > 1:
                ambiguous_targets.update(candidates)

        # 按当前表格顺序决定保留哪个重复代表节点（排序后保留排在前面的优质节点）。
        for idx in visible_indices:
            node = self.nodes[idx]
            proxy = node.get('proxy_dict') if isinstance(node, dict) else None
            if not isinstance(proxy, dict):
                continue

            try:
                fingerprint = compute_fingerprint(idx, set())
            except _UnsafeIdentity:
                unsafe_count += 1
                continue
            except (TypeError, ValueError, OverflowError):
                continue

            if fingerprint not in seen_kept:
                seen_kept[fingerprint] = (idx, node)
                continue

            kept_idx, kept_node = seen_kept[fingerprint]
            kept_proxy = kept_node.get('proxy_dict') if isinstance(kept_node.get('proxy_dict'), dict) else {}
            kept_name = str(kept_proxy.get('name') or kept_node.get('name') or '').strip()
            refs = refs_by_target.get(idx, [])
            can_remove = idx not in ambiguous_targets
            if can_remove and refs and not kept_name:
                can_remove = False
            if can_remove:
                global_multi, scoped_multi = get_lookup_multi()
                for ref_idx in refs:
                    if ref_idx == kept_idx:
                        continue
                    ref_node = self.nodes[ref_idx]
                    rp = ref_node.get('proxy_dict') if isinstance(ref_node, dict) and isinstance(ref_node.get('proxy_dict'), dict) else {}
                    ref_scope = str(rp.get('x-import-id') or '')
                    if ref_scope:
                        candidates = scoped_multi.get((ref_scope, kept_name), [])
                    else:
                        candidates = global_multi.get(kept_name, [])
                    if len(candidates) != 1 or candidates[0] != kept_idx:
                        can_remove = False
                        break

            if not can_remove:
                # 前置身份不安全或删除会破坏作用域链，宁可保留重复。
                unsafe_count += 1
                continue

            for ref_idx in refs:
                if ref_idx != kept_idx:
                    ref_node = self.nodes[ref_idx]
                    remap_refs[ref_idx] = (ref_node, kept_name)
            removed_indices.add(idx)
            removed_count += 1

        if removed_indices:
            kept_nodes = [n for i, n in enumerate(self.nodes) if i not in removed_indices]

        if remap_refs:
            kept_ids = {id(n) for n in kept_nodes}
            for ref_node, new_name in remap_refs.values():
                if id(ref_node) not in kept_ids:
                    continue
                rp = ref_node.get('proxy_dict') if isinstance(ref_node.get('proxy_dict'), dict) else None
                if rp and new_name and str(rp.get('dialer-proxy') or '').strip() != new_name:
                    rp['dialer-proxy'] = new_name

        if removed_count > 0:
            self._reload_nodes_preserving_sort(kept_nodes)
            self.set_dirty(True)

        if is_filtered:
            scope_text = f"当前筛选中，隐藏 {hidden_count} 个未参与，"
        else:
            scope_text = "全部节点中"
        unsafe_text = f"，保留 {unsafe_count} 个身份不确定节点" if unsafe_count else ""
        self.show_temp_status(
            f"去重完成（{scope_text}移除 {removed_count} 个重复节点{unsafe_text}）", 3500
        )

    def _count_dependent_nodes(self, removed_indices: set) -> int:
        if not removed_indices or not self.nodes:
            return 0
        global_map, scoped_map = _build_proxy_name_lookup(self.nodes)
        kept_global_names = set()
        kept_scoped_names = set()
        for idx, n in enumerate(self.nodes):
            if idx in removed_indices or not isinstance(n, dict):
                continue
            p = n.get('proxy_dict') if isinstance(n.get('proxy_dict'), dict) else {}
            sc = str(p.get('x-import-id') or '')
            for cand in (p.get('name'), n.get('name')):
                nm = str(cand or '').strip()
                if nm:
                    kept_global_names.add(nm)
                    if sc:
                        kept_scoped_names.add((sc, nm))

        cnt = 0
        for idx, n in enumerate(self.nodes):
            if idx in removed_indices or not isinstance(n, dict):
                continue
            p = n.get('proxy_dict') if isinstance(n.get('proxy_dict'), dict) else {}
            dp = str(p.get('dialer-proxy') or '').strip()
            if not dp:
                continue
            sc = str(p.get('x-import-id') or '')
            if sc:
                if (sc, dp) not in kept_scoped_names and scoped_map.get((sc, dp)) in removed_indices:
                    cnt += 1
            elif dp not in kept_global_names and global_map.get(dp) in removed_indices:
                cnt += 1
        return cnt

    def remove_invalid(self):
        """删除失效节点（仅作用于当前筛选可见节点，保留隐藏节点）。"""
        if self._task_running() or not self.nodes:
            return
        if self.save_worker is not None and self.save_worker.isRunning():
            self.show_temp_status("后台正在保存会话，请稍后再删除节点", 2500)
            return

        visible_indices = list(self.table_model.order)
        if not visible_indices:
            self.show_temp_status("当前筛选条件下无可见节点", 2000)
            return

        is_filtered = len(visible_indices) < len(self.nodes)
        visible_set = set(visible_indices)

        kept = []
        removed_indices = set()
        removed_timeout = 0
        removed_config = 0
        kept_env = 0
        kept_unsupported = 0
        kept_dep_missing = 0
        kept_untested = 0
        kept_speed_failed = 0

        for idx, n in enumerate(self.nodes):
            if idx not in visible_set:
                kept.append(n)
                continue

            delay = n.get('delay')
            speed = n.get('speed')
            if delay == RESULT_TIMEOUT:
                removed_timeout += 1
                removed_indices.add(idx)
                continue
            if delay == RESULT_CONFIG_INVALID or (delay is None and speed == RESULT_CONFIG_INVALID):
                removed_config += 1
                removed_indices.add(idx)
                continue
            if delay == RESULT_ENV_FAILED or speed == RESULT_ENV_FAILED:
                kept_env += 1
            elif delay == RESULT_UNSUPPORTED or speed == RESULT_UNSUPPORTED:
                kept_unsupported += 1
            elif delay == RESULT_DEP_MISSING or speed == RESULT_DEP_MISSING:
                kept_dep_missing += 1
            elif delay is None:
                kept_untested += 1
            if isinstance(speed, (int, float)) and speed < 0:
                kept_speed_failed += 1
            kept.append(n)

        removed = removed_timeout + removed_config
        scope_label = "当前筛选中" if is_filtered else "列表中"
        if removed == 0:
            self.lbl_status.setText(
                f"{scope_label}没有可清理的失效节点 | 环境失败: {kept_env} | 内核不支持: {kept_unsupported} | 缺少前置: {kept_dep_missing} | 未测: {kept_untested}"
            )
            return

        dep_broken_cnt = self._count_dependent_nodes(removed_indices)
        dep_warn = f"\n\n警告：有 {dep_broken_cnt} 个保留节点以待删除节点作为前置代理，清理后将变为缺少前置！" if dep_broken_cnt else ""
        reply = QMessageBox.question(
            self, "确认清理失效节点",
            f"将在【{scope_label}】删除 {removed} 个节点（超时 {removed_timeout}，配置无效 {removed_config}）。\n\n"
            f"将保留：环境失败 {kept_env}、内核不支持 {kept_unsupported}、缺少前置 {kept_dep_missing}、未测 {kept_untested}、"
            f"测速失败 {kept_speed_failed}。{dep_warn}\n\n确定继续吗？",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No
        )
        if reply != QMessageBox.Yes:
            return

        self._reload_nodes_preserving_sort(kept)
        self.set_dirty(True)
        self.show_temp_status(f"已在【{scope_label}】移除 {removed} 个失效节点", 2500)

    def clear_all(self):
        """清空节点（有筛选时仅清空当前筛选出的可见节点，无筛选时清空全部）。"""
        if self._task_running() or not self.nodes:
            return
        if self.save_worker is not None and self.save_worker.isRunning():
            self.show_temp_status("后台正在保存会话，请稍后再清空节点", 2500)
            return

        visible_indices = list(self.table_model.order)
        if not visible_indices:
            self.show_temp_status("当前筛选条件下无可见节点", 2000)
            return

        is_filtered = len(visible_indices) < len(self.nodes)
        if is_filtered:
            dep_broken_cnt = self._count_dependent_nodes(set(visible_indices))
            dep_warn = f"\n\n警告：有 {dep_broken_cnt} 个未筛选的隐藏节点依赖它们作为前置代理！" if dep_broken_cnt else ""
            reply = QMessageBox.question(
                self, "确认清空筛选节点",
                f"当前处于筛选状态，确定要清空筛选出的全部 {len(visible_indices)} 个节点吗？\n（未筛选的 {len(self.nodes) - len(visible_indices)} 个隐藏节点将保留）{dep_warn}",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No
            )
            if reply == QMessageBox.Yes:
                del_set = set(visible_indices)
                self._reload_nodes_preserving_sort(
                    [n for idx, n in enumerate(self.nodes) if idx not in del_set]
                )
                self.set_dirty(True)
                self.show_temp_status(f"已清空筛选出的 {len(visible_indices)} 个节点", 2500)
        else:
            reply = QMessageBox.question(
                self, "确认清空全部",
                f"确定要清空全部 {len(self.nodes)} 个节点吗？",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No
            )
            if reply == QMessageBox.Yes:
                self._reload_nodes_preserving_sort([])
                self.set_dirty(True)
                self.show_temp_status("已清空全部节点", 2000)

    def _count_selected_visible_rows(self, limit: int = 2) -> int:
        """快速统计可见的已选行数（最多数到 limit 即停），避免右键菜单卡顿。"""
        sel_model = self.table.selectionModel()
        if not sel_model or not sel_model.hasSelection():
            return 0
        last_col = self.table_model.columnCount() - 1
        seen = set()
        for sel_range in sel_model.selection():
            full_row = (sel_range.left() == 0 and sel_range.right() >= last_col)
            for r in range(sel_range.top(), sel_range.bottom() + 1):
                if r not in seen:
                    if full_row or sel_model.isRowSelected(r, QModelIndex()):
                        seen.add(r)
                        if len(seen) >= limit:
                            return len(seen)
        return len(seen)

    def get_selected_node_indices(self):
        sel_model = self.table.selectionModel()
        if not sel_model or not sel_model.hasSelection():
            return []
        last_col = self.table_model.columnCount() - 1
        selected_rows = set()
        for sel_range in sel_model.selection():
            full_row = (sel_range.left() == 0 and sel_range.right() >= last_col)
            for r in range(sel_range.top(), sel_range.bottom() + 1):
                if r not in selected_rows:
                    if full_row or sel_model.isRowSelected(r, QModelIndex()):
                        selected_rows.add(r)
        result = []
        for r in sorted(selected_rows):
            n_idx = self.table_model.node_index(r)
            if isinstance(n_idx, int) and not isinstance(n_idx, bool) and 0 <= n_idx < len(self.nodes):
                result.append(n_idx)
        return result

    def copy_selected_links(self):
        indices = self.get_selected_node_indices()
        if not indices:
            return
        links = []
        skip_reasons = []
        for i in indices:
            n = self.nodes[i]
            link = get_node_share_link(n)
            if link:
                links.append(link)
            else:
                skip_reasons.append(_explain_share_link_skip(n))
        skipped = len(indices) - len(links)
        if not links:
            hint = f"\n\n原因示例：{skip_reasons[0]}" if skip_reasons else ""
            QMessageBox.information(self, "提示", f"选中的 {len(indices)} 个节点均无法生成分享链接。{hint}")
            return
        QApplication.clipboard().setText('\n'.join(links))
        delay_ms = 1500 if self._task_running() else 3000
        msg = f"已复制 {len(links)} 条节点链接"
        if skipped:
            msg += f"；另有 {skipped} 个节点无法生成分享链接（链式节点或 OpenVPN 无分享格式），已跳过"
        self.show_temp_status(msg, delay_ms)

    def delete_selected_rows(self):
        if self._task_running():
            return
        if self.save_worker is not None and self.save_worker.isRunning():
            self.show_temp_status("后台正在保存会话，请稍后再删除节点", 2500)
            return
        del_node_indices = set(self.get_selected_node_indices())
        if not del_node_indices:
            return
        dep_broken_cnt = self._count_dependent_nodes(del_node_indices)
        dep_warn = f"\n\n警告：有 {dep_broken_cnt} 个保留节点以选中节点作为前置代理(dialer-proxy)，删除后它们将断链！" if dep_broken_cnt else ""
        if QMessageBox.question(
            self, "确认删除", f"确定要删除选中的 {len(del_node_indices)} 个节点吗？{dep_warn}",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No
        ) != QMessageBox.Yes:
            return
        current_order = list(self.table_model.all_order)
        self._reload_nodes_preserving_sort(
            [self.nodes[idx] for idx in current_order if idx not in del_node_indices]
        )
        self.show_temp_status(f"已删除 {len(del_node_indices)} 个节点", 2500)
        self.set_dirty(True)

    def show_selected_detail(self):
        indices = self.get_selected_node_indices()
        if not indices:
            return
        n = self.nodes[indices[0]]
        info = f"名称: {n['name']}\n协议: {n['type']}\n地址: {n['server']}:{n['port']}\n"
        share_link = get_node_share_link(n)
        if share_link:
            info += f"分享链接: {share_link}\n"
        
        err_parts = []
        d_err = n.get('delay_err') or n.get('err_tip')
        if d_err:
            err_parts.append(f"【延迟测试报错】:\n{d_err}")
        if n.get('speed_err'):
            err_parts.append(f"【下载测速报错】:\n{n['speed_err']}")
        if n.get('ai_err'):
            err_parts.append(f"【AI检测报错】:\n{n['ai_err']}")
        if err_parts:
            info += "\n" + "\n\n".join(err_parts) + "\n"

        info += f"\n解析字典:\n{json.dumps(n['proxy_dict'], ensure_ascii=False, indent=2)}"
        dlg = DetailDialog(f"节点详情 - {n['name']}", info, self)
        dlg.exec()

    def edit_selected_node(self):
        """以 JSON 文本方式编辑单个节点的全部信息，不使用数值微调控件。"""
        indices = self.get_selected_node_indices()
        if len(indices) != 1:
            return
        if self._task_running():
            QMessageBox.warning(self, "提示", "节点测试进行中，暂时不能编辑节点信息。")
            return
        if self.save_worker is not None and self.save_worker.isRunning():
            self.show_temp_status("后台正在保存会话，请稍后再编辑节点", 2500)
            return

        node = self.nodes[indices[0]]
        dlg = QDialog(self)
        dlg.setWindowTitle("编辑节点全部信息")
        dlg.resize(760, 680)
        layout = QVBoxLayout(dlg)

        hint = QLabel(
            "可直接编辑下方节点的完整 JSON 信息，包括名称、协议、服务器、端口、认证、TLS、传输层、"
            "Mieru 多端口绑定及其他扩展字段。所有内容均通过键盘输入；没有上下箭头或鼠标滚轮微调控件。\n"
            "请保留 JSON 格式，并确保 proxy_dict 是对象。保存前会检查协议、服务器和端口。"
        )
        hint.setWordWrap(True)
        layout.addWidget(hint)

        editor = QPlainTextEdit()
        editor.setLineWrapMode(QPlainTextEdit.NoWrap)
        editor.setPlainText(json.dumps(node, ensure_ascii=False, indent=2))
        editor.setTabStopDistance(4 * editor.fontMetrics().horizontalAdvance(' '))
        layout.addWidget(editor, 1)

        btn_bar = QHBoxLayout()
        btn_bar.addStretch()
        btn_cancel = QPushButton("取消")
        btn_save = QPushButton("保存")
        btn_cancel.clicked.connect(dlg.reject)
        btn_save.clicked.connect(dlg.accept)
        btn_bar.addWidget(btn_cancel)
        btn_bar.addWidget(btn_save)
        layout.addLayout(btn_bar)

        if dlg.exec() != QDialog.Accepted:
            return

        try:
            edited_node = json.loads(editor.toPlainText())
        except json.JSONDecodeError as exc:
            QMessageBox.warning(
                self, "JSON 格式错误",
                f"第 {exc.lineno} 行，第 {exc.colno} 列：{exc.msg}\n请修正后再保存。"
            )
            return

        if not isinstance(edited_node, dict):
            QMessageBox.warning(self, "数据格式错误", "节点最外层必须是 JSON 对象。")
            return
        proxy_dict = edited_node.get('proxy_dict')
        if not isinstance(proxy_dict, dict):
            QMessageBox.warning(self, "数据格式错误", "proxy_dict 必须存在且为 JSON 对象。")
            return

        # 节点对象的外层字段与 proxy_dict 内部字段是重复存储的。
        # 兼容用户在 JSON 编辑器中修改外层 type/server/port/name 的情形：
        # 若外层字段相对原节点发生变化、而内部字段仍保持原值，则将外层改动同步到 proxy_dict。
        original_proxy = node.get('proxy_dict') if isinstance(node.get('proxy_dict'), dict) else {}
        for field in ('type', 'server', 'port'):
            if field in edited_node and edited_node.get(field) != node.get(field) and proxy_dict.get(field) == original_proxy.get(field):
                proxy_dict[field] = edited_node[field]
        if 'name' in edited_node and edited_node.get('name') != node.get('name') and proxy_dict.get('name') == original_proxy.get('name'):
            proxy_dict['name'] = edited_node['name']

        protocol = str(proxy_dict.get('type') or edited_node.get('type') or '').strip().lower()
        server = str(proxy_dict.get('server') or '').strip()
        raw_port = proxy_dict.get('port')
        if not protocol:
            QMessageBox.warning(self, "信息不完整", "proxy_dict.type（协议类型）不能为空。")
            return
        if not server:
            QMessageBox.warning(self, "信息不完整", "proxy_dict.server（服务器地址）不能为空。")
            return
        try:
            port = parse_port_value(raw_port)
        except (TypeError, ValueError, OverflowError):
            port = 0
        if not 1 <= port <= 65535:
            QMessageBox.warning(self, "端口无效", "proxy_dict.port 必须是 1 到 65535 之间的整数。")
            return

        name = str(edited_node.get('name') or proxy_dict.get('name') or '').strip()
        if not name:
            QMessageBox.warning(self, "信息不完整", "节点 name 不能为空。")
            return

        # 复用导入阶段的公共字段规整与校验，防止编辑保存非法端口、
        # 网络字段及 ALPN / MTU / reserved 等格式错误。
        cleaned_proxy, validation_errors = coerce_proxy_fields(proxy_dict)
        required_errors, optional_errors = _split_proxy_field_errors(validation_errors)
        if required_errors:
            QMessageBox.warning(
                self, "节点配置无效",
                "编辑后的节点存在必须修复的问题，无法保存：\n" + "\n".join(required_errors)
            )
            return
        suspicious_alpn = _find_suspicious_alpn_values(cleaned_proxy.get('alpn', []))
        if suspicious_alpn:
            reply = QMessageBox.warning(
                self, "ALPN 协议标识需确认",
                "以下 ALPN 值不是常见标准标识，可能存在拼写错误：\n"
                + "\n".join(suspicious_alpn)
                + "\n\n例如 HTTP/2 通常写作 h2。若这是你有意使用的自定义标识，可以选择继续保存。",
                QMessageBox.Yes | QMessageBox.No,
                QMessageBox.No
            )
            if reply != QMessageBox.Yes:
                return
        if optional_errors:
            reply = QMessageBox.warning(
                self, "可选字段格式异常",
                "以下可选字段格式无效，继续保存将移除这些字段：\n"
                + "\n".join(optional_errors),
                QMessageBox.Yes | QMessageBox.No,
                QMessageBox.No
            )
            if reply != QMessageBox.Yes:
                return
        proxy_dict = cleaned_proxy

        # 协议配置发生变化时，旧 raw_link 已不再代表当前节点，必须失效。
        # get_node_share_link() 会优先返回 raw_link；若不清理，复制/导出可能仍得到旧链接。
        proxy_changed = original_proxy != proxy_dict or any(edited_node.get(k) != node.get(k) for k in ('type', 'server', 'port', 'name'))
        if proxy_changed:
            edited_node['raw_link'] = ''
            edited_node['delay'] = None
            edited_node['speed'] = None
            edited_node['ai'] = ''
            edited_node['err_tip'] = ''
            edited_node['delay_err'] = ''
            edited_node['speed_err'] = ''
            edited_node['ai_err'] = ''

        # 统一主节点字段与协议配置，避免表格展示、测速和导出读取到不同值。
        proxy_dict['type'] = protocol
        proxy_dict['server'] = server
        proxy_dict['port'] = port
        proxy_dict['name'] = name
        edited_node['proxy_dict'] = proxy_dict
        edited_node['type'] = protocol
        edited_node['name'] = name
        edited_node['server'] = server
        edited_node['port'] = port
        old_name = str(original_proxy.get('name') or node.get('name') or '').strip()
        old_scope = str(original_proxy.get('x-import-id') or '')
        # 若用户手动修改了 dialer-proxy 且新目标不在同作用域，解除 x-import-id 限制以支持手动跨订阅组链
        new_dp = str(proxy_dict.get('dialer-proxy') or '').strip()
        if new_dp and old_scope:
            _, scoped_map = _build_proxy_name_lookup(self.nodes)
            if (old_scope, new_dp) not in scoped_map:
                # 解除作用域会让同作用域内以本节点为前置的链式节点失联，
                # 先统计依赖数量并要求用户确认，避免静默破坏现有链条。
                dependents = 0
                for other in self.nodes:
                    if other is node or not isinstance(other, dict):
                        continue
                    other_proxy = other.get('proxy_dict') if isinstance(other.get('proxy_dict'), dict) else None
                    if not other_proxy:
                        continue
                    if (str(other_proxy.get('dialer-proxy') or '').strip() == old_name
                            and str(other_proxy.get('x-import-id') or '') == old_scope):
                        dependents += 1
                if dependents:
                    reply = QMessageBox.question(
                        self, "作用域链提示",
                        f"该节点被同一订阅作用域内的 {dependents} 个节点作为前置代理。\n"
                        "解除其订阅作用域限制后，这些节点可能无法再找到它并断链。\n\n"
                        "是否仍要继续保存？",
                        QMessageBox.Yes | QMessageBox.No,
                        QMessageBox.No,
                    )
                    if reply != QMessageBox.Yes:
                        return
                proxy_dict.pop('x-import-id', None)

        renamed_name_count = 0
        if old_name:
            for other in self.nodes:
                if not isinstance(other, dict):
                    continue
                op = other.get('proxy_dict') if isinstance(other.get('proxy_dict'), dict) else {}
                if old_name in (str(op.get('name') or '').strip(), str(other.get('name') or '').strip()):
                    renamed_name_count += 1

        cascaded_cnt = 0
        if old_name and old_name != name:
            for idx_other, other in enumerate(self.nodes):
                if idx_other == indices[0] or not isinstance(other, dict):
                    continue
                op = other.get('proxy_dict') if isinstance(other.get('proxy_dict'), dict) else None
                if not op:
                    continue
                if str(op.get('dialer-proxy') or '').strip() != old_name:
                    continue
                o_scope = str(op.get('x-import-id') or '')
                if old_scope:
                    # 带作用域的节点只重命名同作用域引用。
                    if o_scope != old_scope:
                        continue
                else:
                    # 无作用域节点不能影响有作用域的引用；同名节点不唯一时也不猜测。
                    if o_scope or renamed_name_count > 1:
                        continue
                op['dialer-proxy'] = name
                cascaded_cnt += 1
        self.nodes[indices[0]] = edited_node
        self.refresh_table()
        self.set_dirty(True)
        cascade_tip = f"（已同步更新 {cascaded_cnt} 个链式节点引用）" if cascaded_cnt else ""
        self.show_temp_status(f"已保存节点全部信息：{name}{cascade_tip}", 2500)

    def show_context_menu(self, pos):
        # 右键点击未选中的节点时，先将该行设为当前选择，避免菜单误作用于旧选中项。
        clicked_index = self.table.indexAt(pos)
        if not clicked_index.isValid():
            return
        clicked_row = clicked_index.row()
        sel_model = self.table.selectionModel()
        if not sel_model or not sel_model.isRowSelected(clicked_row, QModelIndex()):
            self.table.clearSelection()
            self.table.selectRow(clicked_row)
            self.table.setCurrentIndex(self.table_model.index(clicked_row, 0))

        sel_count = self._count_selected_visible_rows(limit=2)
        if sel_count == 0:
            return
        running = self._task_running()
        menu = QMenu(self)
        act_copy = QAction("复制选中节点链接 (Ctrl+C)", self)
        act_delay = QAction("对选中节点进行延迟测试", self)
        act_speed = QAction("对选中节点进行下载速度测试", self)
        act_ai = QAction("对选中节点检测GPT/Gemini", self)
        act_auto = QAction("对选中节点一键自动检测", self)
        act_edit = QAction("编辑节点信息", self)
        act_detail = QAction("查看节点详情 / 报错信息", self)
        act_del = QAction("删除选中节点 (Delete)", self)

        for a in [act_delay, act_speed, act_ai, act_auto, act_del]:
            a.setEnabled(not running)
        act_edit.setEnabled(sel_count == 1 and not running)

        act_copy.triggered.connect(self.copy_selected_links)
        act_delay.triggered.connect(lambda: self.start_task('delay', selected_only=True))
        act_speed.triggered.connect(lambda: self.start_task('speed', selected_only=True))
        act_ai.triggered.connect(lambda: self.start_task('ai', selected_only=True))
        act_auto.triggered.connect(lambda: self.start_task('auto', selected_only=True))
        act_edit.triggered.connect(self.edit_selected_node)
        act_detail.triggered.connect(self.show_selected_detail)
        act_del.triggered.connect(self.delete_selected_rows)

        for a in [act_copy, act_delay, act_speed, act_ai, act_auto, act_edit, act_detail, act_del]:
            menu.addAction(a)
        menu.exec(self.table.viewport().mapToGlobal(pos))

    def set_task_buttons_running(self, running: bool, mode: str = ''):
        btn_map = {
            'delay': (self.btn_delay, "延迟测试"),
            'speed': (self.btn_speed, "下载测速"),
            'ai': (self.btn_ai, "AI 检测"),
            'auto': (self.btn_auto, "一键检测"),
        }
        for m, (btn, default_text) in btn_map.items():
            btn.setEnabled(not running or mode == m)
            btn.setText("停止测试" if (running and mode == m) else default_text)

        for btn in self.list_edit_buttons:
            btn.setEnabled(not running and not self._url_importing)

        for w in (self.combo_delay_core, self.combo_dl_core, self.chk_insecure, self.btn_settings):
            w.setEnabled(not running)

    def start_task(self, mode: str, selected_only: bool = False):
        if self.worker and self.worker.isRunning():
            self._stop_task_clock()
            self.worker.stop()
            for btn in [self.btn_delay, self.btn_speed, self.btn_ai, self.btn_auto]:
                btn.setEnabled(False)
            self.lbl_status.setText("正在停止测试并清理内核进程...")
            return

        if (
            self._url_importing
            or (self.provider_worker and self.provider_worker.isRunning())
            or (self.import_worker and self.import_worker.isRunning())
        ):
            QMessageBox.warning(self, "提示", "正在导入节点、下载订阅或拉取订阅集，请稍候。")
            return

        if not self.nodes:
            QMessageBox.information(self, "提示", "请先导入节点！")
            return

        delay_core = self.idx_to_core(self.combo_delay_core.currentIndex())
        delay_exe = self.delay_core_path
        dl_core = self.idx_to_core(self.combo_dl_core.currentIndex())
        dl_exe = self.dl_core_path

        if mode in ('delay', 'auto') and not os.path.exists(delay_exe):
            QMessageBox.critical(self, "缺少内核", f"未找到测延迟内核文件:\n{delay_exe}\n\n可在“参数设置”里修改路径。")
            return
        if mode in ('speed', 'ai', 'auto') and not os.path.exists(dl_exe):
            QMessageBox.critical(self, "缺少内核", f"未找到测下载/AI内核文件:\n{dl_exe}\n\n可在“参数设置”里修改路径。")
            return

        if selected_only:
            ordered_indices = self.get_selected_node_indices()
        else:
            all_visual = list(self.table_model.order)
            if len(all_visual) < len(self.nodes):
                box = QMessageBox(self)
                box.setWindowTitle("筛选状态提示")
                box.setIcon(QMessageBox.Question)
                box.setText(
                    f"当前处于筛选状态，仅显示 {len(all_visual)} / {len(self.nodes)} 个节点。\n"
                    "请选择本次测试范围："
                )
                btn_vis = box.addButton(f"仅测当前筛选 ({len(all_visual)}个)", QMessageBox.YesRole) if all_visual else None
                btn_all = box.addButton(f"重置筛选并测全部 ({len(self.nodes)}个)", QMessageBox.NoRole)
                btn_cancel = box.addButton("取消", QMessageBox.RejectRole)
                box.setDefaultButton(btn_vis or btn_all)
                box.exec()
                clicked = box.clickedButton()
                if clicked in (btn_cancel, None):
                    return
                if clicked == btn_all:
                    self.reset_filters()
                    all_visual = list(self.table_model.order)
            if mode in ('speed', 'ai'):
                valid_visual = [i for i in all_visual if self.nodes[i].get('delay') and self.nodes[i]['delay'] > 0]
                if valid_visual:
                    ordered_indices = valid_visual
                elif any(self.nodes[i].get('delay') is None for i in all_visual):
                    # 仍有未测延迟的节点时保持原行为：全部纳入测速/AI。
                    ordered_indices = all_visual
                else:
                    # 全部节点都已测过延迟且无一可用，避免误操作后长时间跑死节点。
                    reply = QMessageBox.question(
                        self, "无可测节点",
                        f"当前 {len(all_visual)} 个节点均已完成延迟测试，但没有可用节点"
                        "（全部超时或配置无效）。\n\n仍要强制对这些失效节点执行测速/AI 检测吗？",
                        QMessageBox.Yes | QMessageBox.No, QMessageBox.No
                    )
                    if reply != QMessageBox.Yes:
                        return
                    ordered_indices = all_visual
            else:
                ordered_indices = all_visual

        if not ordered_indices:
            if selected_only:
                QMessageBox.information(self, "提示", "请先在列表中选择要测试的节点！")
            elif self.nodes:
                QMessageBox.information(self, "提示", "当前筛选条件下没有可测试的节点！")
            return

        self.current_mode = mode
        for idx in ordered_indices:
            if mode in ('delay', 'auto'):
                self.nodes[idx]['delay'] = None
                self.nodes[idx]['delay_err'] = ''
                self.nodes[idx]['err_tip'] = ''
            if mode in ('speed', 'auto'):
                self.nodes[idx]['speed'] = None
                self.nodes[idx]['speed_err'] = ''
            if mode in ('ai', 'auto'):
                self.nodes[idx]['ai'] = ""
                self.nodes[idx]['ai_err'] = ''
        if self.table_model.rowCount() > 0:
            if mode == 'delay':
                c1, c2 = 4, 4
            elif mode == 'speed':
                c1, c2 = 5, 5
            elif mode == 'ai':
                c1, c2 = 6, 6
            else:  # auto
                c1, c2 = 4, 6
            self.table_model.dataChanged.emit(
                self.table_model.index(0, c1),
                self.table_model.index(self.table_model.rowCount() - 1, c2),
                [Qt.DisplayRole, Qt.ForegroundRole, Qt.ToolTipRole]
            )

        self.progress.setMaximum(len(ordered_indices))
        self.progress.setValue(0)
        self.set_task_buttons_running(True, mode)
        self._start_task_clock()
        default_insecure = self.chk_insecure.isChecked()

        if mode == 'delay':
            self.worker = DelayTestWorker(
                delay_core, delay_exe, self.nodes, ordered_indices,
                self.delay_url, self.spin_timeout.value(), self.spin_threads.value(),
                default_insecure=default_insecure
            )
            self.worker.progress_signal.connect(self.on_delay_updated)
            self.worker.step_signal.connect(lambda d, t, v: self.on_step(d, t, v, "有效节点"))
        elif mode in ('speed', 'ai'):
            self.worker = SpeedAndAIWorker(
                mode, dl_core, dl_exe, self.nodes, ordered_indices,
                self.dl_url, self.spin_timeout.value(), self.spin_dl_threads.value(),
                default_insecure=default_insecure
            )
            if mode == 'speed':
                self.worker.speed_signal.connect(self.on_speed_updated)
                self.worker.step_signal.connect(lambda d, t, v: self.on_step(d, t, v, "速度有效"))
            else:
                self.worker.ai_signal.connect(self.on_ai_updated)
                self.worker.step_signal.connect(lambda d, t, v: self.on_step(d, t, v, "AI可用"))
        else:
            self.worker = AutoPipelineWorker(
                delay_core, delay_exe, dl_core, dl_exe, self.nodes, ordered_indices,
                self.delay_url, self.dl_url,
                self.spin_timeout.value(), self.spin_threads.value(), self.spin_dl_threads.value(),
                default_insecure=default_insecure
            )
            self.worker.delay_signal.connect(self.on_delay_updated)
            self.worker.speed_signal.connect(self.on_speed_updated)
            self.worker.ai_signal.connect(self.on_ai_updated)
            self.worker.auto_step_signal.connect(self.on_auto_step)

        self.worker.done_signal.connect(self.on_task_done)
        self.worker.start()

    def on_delay_updated(self, node_idx: int, delay: int, err_tip: str):
        if 0 <= node_idx < len(self.nodes):
            self.nodes[node_idx]['delay'] = delay
            self.nodes[node_idx]['delay_err'] = err_tip
            self.nodes[node_idx]['err_tip'] = err_tip  # 兼容旧逻辑
            self._queue_node_update(node_idx, 4)

    def on_speed_updated(self, node_idx: int, speed: float, err_tip: str):
        if 0 <= node_idx < len(self.nodes):
            self.nodes[node_idx]['speed'] = speed
            self.nodes[node_idx]['speed_err'] = err_tip
            self._queue_node_update(node_idx, 5)

    def on_ai_updated(self, node_idx: int, ai_text: str, err_tip: str = ""):
        if 0 <= node_idx < len(self.nodes):
            self.nodes[node_idx]['ai'] = ai_text
            self.nodes[node_idx]['ai_err'] = err_tip
            self._queue_node_update(node_idx, 6)

    def on_step(self, done_cnt: int, total: int, ok_cnt: int, ok_label: str):
        self.progress.setValue(done_cnt)
        text = f"正在测试: {done_cnt} / {total} | {ok_label}: {ok_cnt} 个"
        self._last_progress_text = text
        if not self._status_timer.isActive():
            self.lbl_status.setText(text)

    def on_auto_step(self, d_done, total, d_ok, s_done, s_ok, a_done, gpt_ok, gem_ok):
        # 延迟占 50%、测速 25%、AI 25%。两阶段与流水线模式统一按权重推进，
        # 避免延迟阶段结束就提前显示 100%。
        delay_frac = d_done / total if total else 1.0
        if d_ok <= 0:
            # 全部延迟失败时没有后续阶段；收尾后直接视为完成，避免卡在 50%。
            speed_frac = 1.0 if d_done >= total else 0.0
            ai_frac = speed_frac
        else:
            speed_frac = min(1.0, s_done / d_ok)
            if s_ok <= 0:
                # 测速全部失败时不会进入 AI 阶段；只有延迟与测速都收尾后才补满，
                # 否则流水线模式下 d_ok 持续增长会让 ai_frac 先跳 1.0 再回落。
                ai_frac = 1.0 if (d_done >= total and s_done >= d_ok) else 0.0
            else:
                ai_frac = min(1.0, a_done / s_ok)
        progress_value = int(total * (
            0.5 * min(1.0, delay_frac)
            + 0.25 * speed_frac
            + 0.25 * ai_frac
        ))
        # 流水线模式下 d_ok / s_ok 会动态增大，各阶段占比天然可能瞬时回落；
        # 进度条只做单调递增，避免视觉回跳（新任务开始时已 setValue(0)）。
        self.progress.setValue(max(self.progress.value(), progress_value))
        text = (
            f"自动检测中... | 延迟:{d_done}/{total}(通{d_ok}) | "
            f"测速:{s_done}/{d_ok}(有效{s_ok}) | "
            f"AI:{a_done}/{s_ok}(GPT:{gpt_ok} Gem:{gem_ok})"
        )
        self._last_progress_text = text
        if not self._status_timer.isActive():
            self.lbl_status.setText(text)

    def on_task_done(self, msg: str):
        self._stop_task_clock()
        self._flush_node_updates()
        was_stopped = False
        fatal_error = ""
        worker = self.worker
        if worker:
            was_stopped = bool(getattr(worker, '_stop_flag', False))
            fatal_error = str(getattr(worker, 'fatal_error', '') or '')
            # 断开旧任务信号，避免超时退出的后台线程把晚到结果写进新任务。
            for signal_name in (
                'progress_signal', 'delay_signal', 'speed_signal', 'ai_signal',
                'step_signal', 'auto_step_signal',
            ):
                signal_obj = getattr(worker, signal_name, None)
                if signal_obj is not None:
                    try:
                        signal_obj.disconnect()
                    except (TypeError, RuntimeError):
                        pass
            worker.wait(200)
            if worker is self.worker:
                self.worker = None
            if worker.isFinished():
                worker.deleteLater()
            else:
                # 极端情况下线程尚未退出，交给 finished 信号安全释放。
                worker.finished.connect(worker.deleteLater)
        if not was_stopped and not fatal_error:
            # 正常结束（含部分环境失败）补满进度条；用户停止或阶段致命报错时保持实际进度。
            self.progress.setValue(self.progress.maximum())
        self._status_timer.stop()
        self._last_progress_text = ""
        self.set_task_buttons_running(False)
        self.set_dirty(True)
        if self.combo_filter_status.currentIndex() != 0:
            self.apply_filters()

        all_total = len(self.nodes)
        target = self.get_visible_nodes()
        total = len(target)
        scope_label = f"当前筛选: {total}/{all_total} 个" if total != all_total else f"总节点: {total} 个"
        env_cnt = sum(
            1 for n in target
            if n.get('delay') == RESULT_ENV_FAILED or n.get('speed') == RESULT_ENV_FAILED
        )
        unsup_cnt = sum(
            1 for n in target
            if n.get('delay') == RESULT_UNSUPPORTED or n.get('speed') == RESULT_UNSUPPORTED
        )
        state_suffix = f" | 环境失败:{env_cnt} | 内核不支持:{unsup_cnt}" if (env_cnt or unsup_cnt) else ""

        if self.current_mode == 'speed':
            ok_cnt = sum(1 for n in target if isinstance(n.get('speed'), (int, float)) and not isinstance(n.get('speed'), bool) and n['speed'] > 0)
            status_text = f"{msg} | {scope_label} | 速度有效节点: {ok_cnt} 个{state_suffix}"
        elif self.current_mode == 'ai':
            gpt_cnt = sum(1 for n in target if 'GPT✓' in str(n.get('ai', '')))
            gem_cnt = sum(1 for n in target if 'Gemini✓' in str(n.get('ai', '')))
            status_text = f"{msg} | {scope_label} | GPT探测通过: {gpt_cnt} 个 | Gemini地区检测通过: {gem_cnt} 个{state_suffix}"
        elif self.current_mode == 'auto':
            status_text = f"{msg} | {self.get_summary_text()}"
        else:
            ok_cnt = sum(1 for n in target if isinstance(n.get('delay'), (int, float)) and not isinstance(n.get('delay'), bool) and n['delay'] > 0)
            status_text = f"{msg} | {scope_label} | 延迟有效节点: {ok_cnt} 个{state_suffix}"

        self.show_temp_status(status_text, 4000)

    def get_export_nodes(self):
        pool = self.get_visible_nodes()
        speed_valid = [
            n for n in pool
            if isinstance(n.get('speed'), (int, float)) and not isinstance(n.get('speed'), bool) and n['speed'] > 0
        ]
        if speed_valid:
            return speed_valid
        delay_valid = [
            n for n in pool
            if isinstance(n.get('delay'), (int, float)) and not isinstance(n.get('delay'), bool) and n['delay'] > 0
        ]
        if delay_valid:
            return delay_valid
        # 仅当当前筛选池中全部节点均未测试过时，才回退复制全部；
        # 若已有测试结果但全部失效/不支持，则不把死节点当作可用节点复制。
        has_tested = any(
            n.get('delay') is not None or n.get('speed') is not None
            for n in pool
        )
        return [] if has_tested else pool

    def export_clipboard(self):
        """复制可用节点链接（仅作用于当前筛选出的可见节点）。"""
        visible = self.get_visible_nodes()
        if not visible:
            QMessageBox.information(self, "提示", "当前筛选条件下没有节点。")
            return
        target = self.get_export_nodes()
        if not target:
            QMessageBox.warning(self, "提示", "当前筛选出的节点中没有任何延迟或速度有效的可用节点！")
            return
        links = []
        skip_reasons = []
        for n in target:
            link = get_node_share_link(n)
            if link:
                links.append(link)
            else:
                skip_reasons.append(_explain_share_link_skip(n))
        skipped = len(target) - len(links)
        if not links:
            hint = f"\n\n原因示例：{skip_reasons[0]}" if skip_reasons else ""
            QMessageBox.information(self, "提示", f"当前筛选出的 {len(target)} 个可用节点均无法生成分享链接{hint}")
            return
        QApplication.clipboard().setText('\n'.join(links))
        msg = f"已复制 {len(links)} 条可用节点链接到剪贴板！"
        if skipped:
            msg += f"\n另有 {skipped} 个节点无法生成分享链接（链式节点或 OpenVPN 无分享格式，请改用 Clash YAML 导出），已跳过。"
        QMessageBox.information(self, "成功", msg)

    def export_file(self):
        if not self.nodes:
            QMessageBox.information(self, "提示", "列表为空，请先导入节点！")
            return

        indices = self.get_selected_node_indices()
        if not indices:
            QMessageBox.warning(self, "提示", "请先在列表中选择要导出的节点！")
            return

        target = [self.nodes[i] for i in indices]

        path, selected_filter = QFileDialog.getSaveFileName(
            self, "导出订阅", "clash_config.yaml",
            "Clash配置 (*.yaml *.yml);;Base64订阅 (*.txt);;明文链接 (*.txt)"
        )
        if not path:
            return

        is_base64 = 'Base64' in selected_filter
        root, ext = os.path.splitext(path)
        is_clash = ('Clash' in selected_filter) if selected_filter else (ext.lower() in ('.yaml', '.yml'))
        expected_ext = '.yaml' if is_clash else '.txt'
        if is_clash:
            if ext.lower() not in ('.yaml', '.yml'):
                path = root + expected_ext
        elif ext.lower() != expected_ext:
            path = root + expected_ext

        skipped_count = 0
        skipped_details = []
        if is_clash:
            content, saved_count, skipped_details = export_clash_yaml_text(target, return_stats=True, all_nodes=self.nodes)
            skipped_count = len(skipped_details)
            if not saved_count:
                details = '\n'.join(f"• {name}: {reason}" for name, reason in skipped_details[:8])
                QMessageBox.warning(
                    self, "导出失败",
                    "所选节点均无法转换为 Mihomo 配置，未生成文件。"
                    + (f"\n\n{details}" if details else "")
                )
                return
        else:
            links = []
            for n in target:
                link = get_node_share_link(n)
                if link:
                    links.append(link)
                else:
                    skipped_details.append((str(n.get('name') or '未知节点'), _explain_share_link_skip(n)))
            if not links:
                details = '\n'.join(f"• {name}: {reason}" for name, reason in skipped_details[:8])
                QMessageBox.warning(
                    self, "提示",
                    "选中的节点均不支持转为分享链接，请改选“Clash配置 (*.yaml)”导出！"
                    + (f"\n\n原因：\n{details}" if details else "")
                )
                return
            plain = '\n'.join(links)
            content = base64_encode(plain) if is_base64 else plain
            saved_count = len(links)
            skipped_count = len(target) - saved_count

        try:
            with open(path, 'w', encoding='utf-8') as f:
                f.write(content)
        except OSError as e:
            QMessageBox.critical(self, "导出失败", f"无法写入文件：\n{e}")
            return

        msg = f"已保存 {saved_count} 个节点到:\n{path}"
        if skipped_count:
            msg += f"\n另有 {skipped_count} 个节点无法导出，已跳过。"
            details = '\n'.join(f"• {name}: {reason}" for name, reason in skipped_details[:8])
            if details:
                msg += f"\n\n跳过原因（最多显示 8 条）：\n{details}"
        QMessageBox.information(self, "导出成功", msg)

    def closeEvent(self, event):
        self._resave_pending = False
        if self.save_worker and self.save_worker.isRunning():
            self.lbl_status.setText("正在等待后台保存完成...")
            if not self.save_worker.wait(15000):
                QMessageBox.warning(self, "退出提示", "后台保存尚未完成，请稍后再退出。")
                event.ignore()
                return
            if self.save_worker.success and self._save_generation == self.save_worker.gen:
                self.set_dirty(False)

        if self.is_dirty:
            reply = QMessageBox.question(
                self, "退出提示", "当前配置或节点内容尚未保存，是否保存后再退出？",
                QMessageBox.Yes | QMessageBox.No | QMessageBox.Cancel,
                QMessageBox.Yes
            )
            if reply == QMessageBox.Cancel:
                event.ignore()
                return
            if reply == QMessageBox.Yes:
                if not self.save_session(wait_done=True):
                    event.ignore()
                    return

        self._filter_timer.stop()
        self._status_timer.stop()
        self._elapsed_timer.stop()
        self._update_flush_timer.stop()
        still_running = False
        if self.worker and self.worker.isRunning():
            self.worker.stop()
            if not self.worker.wait(5000):
                if hasattr(self.worker, '_kill_all_procs'):
                    self.worker._kill_all_procs(wait_exit=False)
                if not self.worker.wait(1500):
                    still_running = True
        if self.url_worker and self.url_worker.isRunning():
            self.url_worker.stop()
            if not self.url_worker.wait(3000):
                still_running = True
        if self.provider_worker and self.provider_worker.isRunning():
            self.provider_worker.stop()
            if not self.provider_worker.wait(3000):
                still_running = True
        if self.import_worker and self.import_worker.isRunning():
            self.import_worker.stop()
            if not self.import_worker.wait(3000):
                still_running = True
        if still_running:
            # 会话已保存、内核子进程已通知终止；若下载线程仍卡死在底层 socket/DNS 中，
            # 直接退出可防止销毁窗体时触发 Qt "QThread: Destroyed while thread is still running" 崩溃。
            os._exit(0)
        super().closeEvent(event)



class _HeadlessDedupTableModel:
    """为桌面版 deduplicate() 提供最小的、无 Qt 视图依赖的行索引模型。"""
    def __init__(self, count):
        self.order = list(range(count))


class _HeadlessDedupAdapter:
    """把 NodeCatchWindow.deduplicate() 所需的 GUI 状态收敛为无界面适配器。"""
    def __init__(self, nodes):
        self.nodes = list(nodes)
        self.table_model = _HeadlessDedupTableModel(len(self.nodes))
        self.save_worker = None
        self.last_status = ""

    def _task_running(self):
        return False

    def _reload_nodes_preserving_sort(self, new_nodes):
        self.nodes = list(new_nodes)
        self.table_model.order = list(range(len(self.nodes)))

    def set_dirty(self, _dirty):
        pass

    def show_temp_status(self, message, _duration=0):
        self.last_status = str(message)


def deduplicate_nodes(nodes):
    """无 GUI 调用桌面版同一 deduplicate() 实现，返回 (节点列表, 统计信息)。

    适配器只提供节点列表、全量行顺序及 GUI 回调桩；配置规范化、
    指纹计算、链式代理依赖解析和安全删除判断全部由
    NodeCatchWindow.deduplicate() 执行，不在 CI 中维护第二套算法。
    """
    adapter = _HeadlessDedupAdapter(nodes)
    input_count = len(adapter.nodes)
    NodeCatchWindow.deduplicate(adapter)
    retained_count = len(adapter.nodes)
    return adapter.nodes, {
        "input": input_count,
        "removed": input_count - retained_count,
        "retained": retained_count,
        "message": adapter.last_status,
        "implementation": "NodeCatchWindow.deduplicate",
    }

if __name__ == '__main__':
    _install_exception_hooks()
    app = QApplication(sys.argv)
    win = NodeCatchWindow()
    win.show()
    sys.exit(app.exec())
