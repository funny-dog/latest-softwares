"""Shared HTTP helpers for fetchers and validation scripts."""

from __future__ import annotations

import atexit
from email.utils import parsedate_to_datetime
from datetime import datetime, timezone
import gzip
from http.cookiejar import DefaultCookiePolicy
import importlib
import json
import os
from pathlib import Path
import sys
import threading
import time
from typing import Any
from urllib.parse import urlsplit

import requests
from requests.adapters import HTTPAdapter
from requests.models import PreparedRequest


USER_AGENT = "latest-softwares-sync"
BROWSER_USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
DEFAULT_TIMEOUT = 30
DEFAULT_RETRIES = 2
DEFAULT_BACKOFF = 1.0
RETRY_STATUS_CODES = {429, 500, 502, 503, 504}
# Retry-After 上限：避免上游传入异常大值（例如 86400）导致 CI 卡死
MAX_RETRY_AFTER = 60.0
MAX_CONNECTIONS_PER_HOST = max(
    1,
    int(os.environ.get("LATEST_SOFTWARES_MAX_CONNECTIONS_PER_HOST", "4")),
)
_HOST_LIMITERS: dict[str, threading.BoundedSemaphore] = {}
_HOST_LIMITERS_LOCK = threading.Lock()
_ORIGINAL_REQUESTS_REQUEST = requests.request
_THREAD_LOCAL = threading.local()

# 条件请求缓存：设置该环境变量（缓存文件路径）即开启。
# 默认仅针对 GitHub API（命中 304 复用上次响应体且不计入 GitHub primary rate limit）；
# 支持通过 LATEST_SOFTWARES_HTTP_CACHE_HOSTS（逗号分隔域名或 "*"）或
# get_json(..., conditional_cache=True) 扩展到其他官方静态 JSON API，同时支持 ETag 与 Last-Modified。
HTTP_CACHE_ENV = "LATEST_SOFTWARES_HTTP_CACHE"
HTTP_CACHE_HOSTS_ENV = "LATEST_SOFTWARES_HTTP_CACHE_HOSTS"
CONDITIONAL_CACHE_HOSTS = frozenset({"api.github.com"})
# 超过该天数未被使用的条目在保存时丢弃，防止缓存文件无限增长
HTTP_CACHE_MAX_IDLE_SECONDS = 14 * 86400

# 可选 curl_cffi TLS/HTTP2 浏览器指纹模拟：
# 安装 curl_cffi 后，通过 impersonate="chrome" 或环境变量
# LATEST_SOFTWARES_IMPERSONATE_HOSTS（逗号分隔域名）自动启用；未安装时优雅降级到 requests。
CURL_IMPERSONATE_ENV = "LATEST_SOFTWARES_CURL_IMPERSONATE"
CURL_IMPERSONATE_HOSTS_ENV = "LATEST_SOFTWARES_IMPERSONATE_HOSTS"
DEFAULT_CURL_IMPERSONATE = "chrome"
_CURL_CFFI_MODULE: Any = False  # False=未探测，None=不可用，module=已加载


def base_headers(extra: dict[str, str] | None = None) -> dict[str, str]:
    """Return default request headers, preserving caller overrides."""
    headers = {"User-Agent": USER_AGENT}
    if extra:
        headers.update(extra)
    return headers


def github_headers(extra: dict[str, str] | None = None) -> dict[str, str]:
    """Return GitHub API headers, including GITHUB_TOKEN when available."""
    headers = base_headers(
        {
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        }
    )
    token = os.environ.get("GITHUB_TOKEN")
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if extra:
        headers.update(extra)
    return headers


def browser_headers(extra: dict[str, str] | None = None) -> dict[str, str]:
    """Return browser-like headers for static download pages."""
    headers = base_headers(
        {
            "User-Agent": BROWSER_USER_AGENT,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        }
    )
    if extra:
        headers.update(extra)
    return headers


def _host_key(url: str) -> str:
    parsed = urlsplit(url)
    return (parsed.netloc or url).lower()


def set_max_connections_per_host(limit: int) -> None:
    """调整单 host 并发上限；须在发出请求前调用（已创建的 limiter 会被丢弃）。"""
    global MAX_CONNECTIONS_PER_HOST
    with _HOST_LIMITERS_LOCK:
        MAX_CONNECTIONS_PER_HOST = max(1, int(limit))
        _HOST_LIMITERS.clear()


def _get_host_limiter(url: str) -> threading.BoundedSemaphore:
    key = _host_key(url)
    with _HOST_LIMITERS_LOCK:
        limiter = _HOST_LIMITERS.get(key)
        if limiter is None:
            limiter = threading.BoundedSemaphore(MAX_CONNECTIONS_PER_HOST)
            _HOST_LIMITERS[key] = limiter
        return limiter


def _parse_retry_after(value: str | None) -> float | None:
    """解析 Retry-After 头，支持秒数与 HTTP-Date 两种格式。"""
    if not value:
        return None
    value = value.strip()
    try:
        return float(value)
    except ValueError:
        pass
    try:
        target = parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None
    if target is None:
        return None
    if target.tzinfo is None:
        target = target.replace(tzinfo=timezone.utc)
    delta = (target - datetime.now(tz=timezone.utc)).total_seconds()
    return max(delta, 0.0)


def _get_thread_session() -> requests.Session:
    session = getattr(_THREAD_LOCAL, "session", None)
    if session is None:
        session = requests.Session()
        # 仅复用 TCP/TLS 连接池，禁用跨请求 Cookie 持久化，防止不同站点/包之间串 Cookie
        session.cookies.set_policy(DefaultCookiePolicy(allowed_domains=[]))
        adapter = HTTPAdapter(pool_connections=16, pool_maxsize=16)
        session.mount("http://", adapter)
        session.mount("https://", adapter)
        _THREAD_LOCAL.session = session
    return session


def _load_curl_cffi() -> Any:
    """按需探测可选依赖 curl_cffi.requests；未安装时返回 None 并缓存结果。"""
    global _CURL_CFFI_MODULE
    if _CURL_CFFI_MODULE is False:
        try:
            _CURL_CFFI_MODULE = importlib.import_module("curl_cffi.requests")
        except ImportError:
            _CURL_CFFI_MODULE = None
    return _CURL_CFFI_MODULE


def curl_cffi_available() -> bool:
    """返回当前环境是否可用 curl_cffi TLS/HTTP2 浏览器指纹模拟。"""
    return _load_curl_cffi() is not None


def _resolve_impersonate(url: str, impersonate: str | bool | None) -> str | None:
    if impersonate is False:
        return None
    if isinstance(impersonate, str) and impersonate.strip():
        return impersonate.strip()
    if impersonate is True:
        return (
            os.environ.get(CURL_IMPERSONATE_ENV, DEFAULT_CURL_IMPERSONATE).strip()
            or DEFAULT_CURL_IMPERSONATE
        )
    raw_hosts = os.environ.get(CURL_IMPERSONATE_HOSTS_ENV, "").strip()
    if not raw_hosts:
        return None
    host = (urlsplit(url).hostname or "").lower()
    hosts = {h.strip().lower() for h in raw_hosts.split(",") if h.strip()}
    if "*" in hosts or host in hosts:
        return (
            os.environ.get(CURL_IMPERSONATE_ENV, DEFAULT_CURL_IMPERSONATE).strip()
            or DEFAULT_CURL_IMPERSONATE
        )
    return None


class _CurlRawAdapter:
    """为 curl_cffi 响应提供兼容 requests.Response.raw.read(n, decode_content=...) 的只读流。"""

    def __init__(self, resp: Any) -> None:
        self._resp = resp
        self._buf = bytearray()
        self._iter: Any = None
        self._eof = False

    def _ensure_iter(self) -> None:
        if self._iter is None and not self._eof:
            if hasattr(self._resp, "iter_content"):
                self._iter = iter(self._resp.iter_content(chunk_size=65536))
            else:
                data = getattr(self._resp, "content", b"") or b""
                if data:
                    self._buf.extend(data)
                self._eof = True

    def read(self, size: int = -1, decode_content: bool = True) -> bytes:
        self._ensure_iter()
        if size is None or size < 0:
            if not self._eof and self._iter is not None:
                for chunk in self._iter:
                    if chunk:
                        self._buf.extend(chunk)
                self._eof = True
            out = bytes(self._buf)
            self._buf.clear()
            return out

        while len(self._buf) < size and not self._eof and self._iter is not None:
            try:
                chunk = next(self._iter)
            except StopIteration:
                self._eof = True
                break
            if chunk:
                self._buf.extend(chunk)

        out = bytes(self._buf[:size])
        del self._buf[:size]
        return out


class _CurlResponseAdapter:
    """把 curl_cffi Response 适配为 requests.Response 常用接口。"""

    def __init__(self, resp: Any) -> None:
        self._resp = resp
        self.status_code: int = int(resp.status_code)
        self.headers = resp.headers
        self.url: str = str(getattr(resp, "url", ""))
        self.raw = _CurlRawAdapter(resp)

    @property
    def text(self) -> str:
        return str(self._resp.text)

    @property
    def content(self) -> bytes:
        return bytes(self._resp.content)

    def json(self) -> Any:
        return self._resp.json()

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise requests.HTTPError(f"HTTP {self.status_code}", response=self)  # type: ignore[arg-type]

    def close(self) -> None:
        if hasattr(self._resp, "close"):
            self._resp.close()


def _dispatch_http(
    method: str,
    url: str,
    *,
    headers: dict[str, str],
    raw_headers: dict[str, str] | None,
    timeout: int | float,
    impersonate_profile: str | None,
    kwargs: dict[str, Any],
) -> requests.Response:
    if impersonate_profile:
        curl_mod = _load_curl_cffi()
        if curl_mod is not None:
            # 启用浏览器指纹模拟时保留 curl_cffi 配套的真实浏览器 User-Agent/Accept，
            # 仅叠加调用方显式传入的请求头，避免用同步器 UA 覆盖导致指纹失配。
            curl_kwargs: dict[str, Any] = {
                "timeout": timeout,
                "impersonate": impersonate_profile,
                **kwargs,
            }
            if raw_headers:
                curl_kwargs["headers"] = raw_headers
            try:
                curl_resp = curl_mod.request(method, url, **curl_kwargs)
                return _CurlResponseAdapter(curl_resp)  # type: ignore[return-value]
            except Exception as exc:
                raise requests.RequestException(
                    f"curl_cffi request failed: {exc}"
                ) from exc

    # 若单测 monkeypatch 了 requests.request，则直接走 requests.request 以保持完全兼容；
    # 生产路径走线程本地 requests.Session 复用 TCP/TLS 连接池。
    if requests.request is _ORIGINAL_REQUESTS_REQUEST:
        return _get_thread_session().request(
            method,
            url,
            headers=headers,
            timeout=timeout,
            **kwargs,
        )
    return requests.request(
        method,
        url,
        headers=headers,
        timeout=timeout,
        **kwargs,
    )


def request(
    method: str,
    url: str,
    *,
    headers: dict[str, str] | None = None,
    timeout: int | float = DEFAULT_TIMEOUT,
    retries: int = DEFAULT_RETRIES,
    backoff: int | float = DEFAULT_BACKOFF,
    impersonate: str | bool | None = None,
    **kwargs: Any,
) -> requests.Response:
    """Run an HTTP request with default headers and light transient retries."""
    merged_headers = base_headers(headers)
    impersonate_profile = _resolve_impersonate(url, impersonate)
    last_exc: requests.RequestException | None = None
    host_limiter = _get_host_limiter(url)

    for attempt in range(retries + 1):
        retry_after: float | None = None
        try:
            with host_limiter:
                response = _dispatch_http(
                    method,
                    url,
                    headers=merged_headers,
                    raw_headers=headers,
                    timeout=timeout,
                    impersonate_profile=impersonate_profile,
                    kwargs=kwargs,
                )
        except requests.RequestException as exc:
            last_exc = exc
            if attempt >= retries:
                raise
        else:
            if response.status_code not in RETRY_STATUS_CODES or attempt >= retries:
                return response
            # 优先用服务端给的 Retry-After（GitHub 限流场景下最准）
            retry_after = _parse_retry_after(response.headers.get("Retry-After"))
            response.close()

        if retry_after is not None:
            delay = min(retry_after, MAX_RETRY_AFTER)
        else:
            delay = float(backoff) * (2**attempt)
        time.sleep(delay)

    if last_exc is not None:
        raise last_exc
    raise RuntimeError(f"request retry loop exhausted for {method} {url}")


def get(url: str, **kwargs: Any) -> requests.Response:
    return request("GET", url, **kwargs)


def head(url: str, **kwargs: Any) -> requests.Response:
    return request("HEAD", url, **kwargs)


class ConditionalCache:
    """按 URL 保存 ETag / Last-Modified + 响应体的磁盘缓存（gzip JSON），线程安全。"""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = threading.Lock()
        self._entries: dict[str, dict[str, Any]] = {}
        self.hits = 0
        self.misses = 0
        try:
            with gzip.open(path, "rt", encoding="utf-8") as fh:
                payload = json.load(fh)
            entries = payload.get("entries", {}) if isinstance(payload, dict) else {}
            if isinstance(entries, dict):
                self._entries = entries
        except FileNotFoundError:
            pass
        except Exception as exc:  # 缓存损坏不应影响抓取，丢弃重建即可
            print(f"HTTP cache load failed, ignoring: {exc}", file=sys.stderr)

    def lookup(self, url: str) -> dict[str, Any] | None:
        with self._lock:
            entry = self._entries.get(url)
            if (
                isinstance(entry, dict)
                and (entry.get("etag") or entry.get("last_modified"))
                and "body" in entry
            ):
                return entry
            return None

    def hit(self, url: str) -> None:
        with self._lock:
            self.hits += 1
            entry = self._entries.get(url)
            if entry is not None:
                entry["used_at"] = time.time()

    def store(
        self,
        url: str,
        etag: str | None,
        body: str,
        *,
        last_modified: str | None = None,
    ) -> None:
        with self._lock:
            self.misses += 1
            record: dict[str, Any] = {"body": body, "used_at": time.time()}
            if etag:
                record["etag"] = etag
            if last_modified:
                record["last_modified"] = last_modified
            self._entries[url] = record

    def save(self) -> None:
        cutoff = time.time() - HTTP_CACHE_MAX_IDLE_SECONDS
        with self._lock:
            entries = {
                url: entry
                for url, entry in self._entries.items()
                if float(entry.get("used_at", 0)) >= cutoff
            }
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(self.path.name + ".tmp")
        with gzip.open(tmp, "wt", encoding="utf-8") as fh:
            json.dump({"version": 1, "entries": entries}, fh, ensure_ascii=False)
        os.replace(tmp, self.path)


_CONDITIONAL_CACHE: ConditionalCache | None = None
_CONDITIONAL_CACHE_LOCK = threading.Lock()


def _save_conditional_cache() -> None:
    cache = _CONDITIONAL_CACHE
    if cache is None:
        return
    try:
        cache.save()
    except Exception as exc:
        print(f"HTTP cache save failed: {exc}", file=sys.stderr)
        return
    if cache.hits or cache.misses:
        print(
            f"HTTP conditional cache: {cache.hits} x 304 reused, "
            f"{cache.misses} x 200 stored",
            file=sys.stderr,
        )


def _host_cache_allowed(hostname: str | None, force: bool | None) -> bool:
    if force is False:
        return False
    if force is True:
        return True
    if not hostname:
        return False
    host = hostname.lower()
    if host in CONDITIONAL_CACHE_HOSTS:
        return True
    extra = os.environ.get(HTTP_CACHE_HOSTS_ENV, "").strip()
    if not extra:
        return False
    extra_hosts = {h.strip().lower() for h in extra.split(",") if h.strip()}
    return "*" in extra_hosts or host in extra_hosts


def _conditional_cache_for(
    url: str, *, conditional_cache: bool | None = None
) -> ConditionalCache | None:
    """返回 URL 适用的条件请求缓存；未开启或 host 不在白名单时返回 None。"""
    global _CONDITIONAL_CACHE
    path = os.environ.get(HTTP_CACHE_ENV)
    if not path or not _host_cache_allowed(urlsplit(url).hostname, conditional_cache):
        return None
    with _CONDITIONAL_CACHE_LOCK:
        if _CONDITIONAL_CACHE is None or _CONDITIONAL_CACHE.path != Path(path):
            if _CONDITIONAL_CACHE is None:
                atexit.register(_save_conditional_cache)
            else:
                _save_conditional_cache()
            _CONDITIONAL_CACHE = ConditionalCache(Path(path))
        return _CONDITIONAL_CACHE


def _cache_key_url(url: str, params: Any) -> str:
    if not params:
        return url
    req = PreparedRequest()
    req.prepare_url(url, params)
    return req.url or url


def get_json(url: str, *, conditional_cache: bool | None = None, **kwargs: Any) -> Any:
    cache_key = _cache_key_url(url, kwargs.get("params"))
    cache = _conditional_cache_for(cache_key, conditional_cache=conditional_cache)
    entry = cache.lookup(cache_key) if cache is not None else None
    if entry is not None:
        cond_headers: dict[str, str] = {}
        if entry.get("etag"):
            cond_headers["If-None-Match"] = entry["etag"]
        if entry.get("last_modified"):
            cond_headers["If-Modified-Since"] = entry["last_modified"]
        if cond_headers:
            kwargs["headers"] = {
                **(kwargs.get("headers") or {}),
                **cond_headers,
            }

    response = get(url, **kwargs)
    try:
        if cache is not None and entry is not None and response.status_code == 304:
            cache.hit(cache_key)
            return json.loads(entry["body"])

        response.raise_for_status()
        data = response.json()
        if cache is not None:
            etag = response.headers.get("ETag")
            last_modified = response.headers.get("Last-Modified")
            if etag or last_modified:
                cache.store(cache_key, etag, response.text, last_modified=last_modified)
        return data
    finally:
        response.close()
