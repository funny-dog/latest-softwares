from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from app_core.downloads import asset_available, url_expiry
from scripts import link_verifier

NOW = datetime(2026, 10, 21, tzinfo=timezone.utc)
CONFIG = {
    "id": "example",
    "name": "Example App",
    "homepage": "https://example.test/download",
}


class Response:
    def __init__(self, body=b"MZinstaller", status=200, headers=None):
        self.body = body
        self.status_code = status
        self.headers = headers or {"Content-Type": "application/octet-stream"}
        self.raw = self
        self.closed = False
        self.read_sizes = []

    def read(self, size, decode_content=True):
        self.read_sizes.append(size)
        return self.body[:size]

    def close(self):
        self.closed = True


def verify(monkeypatch, response, **asset):
    monkeypatch.setattr(link_verifier, "get", lambda *a, **kw: response)
    return link_verifier.verify_link(
        {"platform": "win-x64", "url": "https://example.test/app-x64.exe", **asset},
        CONFIG,
        now=NOW,
    )


def test_direct_link_checks_bounded_content_and_closes_response(monkeypatch):
    response = Response()
    result = verify(monkeypatch, response)
    assert result["status"] == "verified"
    assert response.read_sizes == [65536]
    assert response.closed


def test_direct_link_prefers_rfc6266_extended_filename(monkeypatch):
    """上游同时给 filename= 与 filename*= 时必须优先用后者。

    腾讯文档实测响应：
        attachment;filename="TencentDocs-x8664.exe";
                    filename*=UTF-8''TencentDocs-x86_64.exe
    老客户端用的 ASCII 兼容名丢了 "_"，若拿它做架构判断会把 x86_64 误判成 x86。
    """
    response = Response(
        headers={
            "Content-Type": "application/octet-stream",
            "Content-Disposition": (
                'attachment;filename="TencentDocs-x8664.exe";'
                "filename*=UTF-8''TencentDocs-x86_64.exe"
            ),
        }
    )
    result = verify(
        monkeypatch,
        response,
        url="https://example.test/app/TencentDocs-x86_64.exe",
        link_kind="direct",
    )

    assert result["status"] == "verified"
    # 必须取回下划线版本，而不是被截断的 x8664。
    assert result["filename"] == "TencentDocs-x86_64.exe"


def test_architecture_check_uses_decoded_extended_filename(monkeypatch):
    """ASCII 兼容名会触发架构冲突，权威文件名不该触发。"""
    assert (
        link_verifier._platform_error("TencentDocs-x8664.exe", "win-x64")
        == "download architecture conflicts with configured platform"
    )
    assert link_verifier._platform_error("TencentDocs-x86_64.exe", "win-x64") is None
    assert (
        link_verifier._platform_error("LocalSend-1.19.1-windows-x86-64.exe", "win-x64")
        is None
    )
    assert (
        link_verifier._platform_error("LocalSend-1.19.1-windows-x86-64.exe", "win-x86")
        == "download architecture conflicts with configured platform"
    )


def test_extended_direct_extensions_and_xz_magic(monkeypatch):
    """tar.xz 和 .wsl 等常见直链后缀不应被误判成 HTML 落地页。"""
    from scripts.link_utils import is_direct_link

    assert is_direct_link(
        "https://nodejs.org/dist/v26.15.1/node-v26.15.1-linux-x64.tar.xz"
    )
    assert is_direct_link(
        "https://releases.ubuntu.com/26.10/ubuntu-26.10-wsl-amd64.wsl"
    )

    result = verify(
        monkeypatch,
        Response(
            body=b"\xfd7zXZ\x00" + b"\x00" * 64,
            headers={"Content-Type": "application/x-xz"},
        ),
        url="https://nodejs.org/dist/v26.15.1/node-v26.15.1-linux-x64.tar.xz",
        platform="linux-x64",
    )
    assert result["status"] == "verified"

    bad = verify(
        monkeypatch,
        Response(body=b"not an xz", headers={"Content-Type": "application/x-xz"}),
        url="https://nodejs.org/dist/v26.15.1/node-v26.15.1-linux-x64.tar.xz",
        platform="linux-x64",
    )
    assert bad["status"] == "failed"


@pytest.mark.parametrize(
    ("disposition", "expected"),
    [
        ('attachment; filename="WeChat-3.9.11.25.exe"', "WeChat-3.9.11.25.exe"),
        ("attachment; filename*=UTF-8''%E5%BE%AE%E4%BF%A1.exe", "微信.exe"),
        ("attachment; filename=plain.exe", "plain.exe"),
        ("", None),
        ("attachment", None),
    ],
)
def test_disposition_filename_parsing(disposition, expected):
    assert link_verifier._disposition_filename(disposition) == expected


def test_http_200_html_is_not_an_installer(monkeypatch):
    result = verify(
        monkeypatch,
        Response(b"<html>not found</html>", headers={"Content-Type": "text/html"}),
    )
    assert result["status"] == "failed"


@pytest.mark.parametrize("status", [500, 502, 503, 504])
def test_exhausted_server_errors_are_transient(monkeypatch, status):
    response = Response(status=status)
    result = verify(monkeypatch, response)
    assert result["status"] == "transient"
    assert result["reason"] == f"HTTP {status}"
    assert response.closed


@pytest.mark.parametrize(
    "prefix_size,expected", [(85000, "verified"), (600000, "unverified")]
)
def test_landing_page_has_a_separate_bounded_sample(monkeypatch, prefix_size, expected):
    body = (
        b"<html><script>" + b"x" * prefix_size + b"</script>Example App download</html>"
    )
    response = Response(body, headers={"Content-Type": "text/html"})
    result = verify(
        monkeypatch,
        response,
        url="https://example.test/download",
        link_kind="landing_page",
    )
    assert result["status"] == expected
    assert response.read_sizes == [link_verifier.HTML_SAMPLE_BYTES]
    assert response.closed


@pytest.mark.parametrize(
    "body,expected",
    [
        (
            b"<html><script>Example App download</script>Unrelated page</html>",
            "unverified",
        ),
        (
            b"<html><script>temporarily unavailable</script>Example App download</html>",
            "verified",
        ),
    ],
)
def test_script_strings_are_not_page_evidence(monkeypatch, body, expected):
    result = verify(
        monkeypatch,
        Response(body, headers={"Content-Type": "text/html"}),
        url="https://example.test/download",
        link_kind="landing_page",
    )
    assert result["status"] == expected


def test_architecture_mismatch_and_wrong_file_header_are_rejected(monkeypatch):
    assert (
        verify(monkeypatch, Response(), url="https://example.test/app-arm64.exe")[
            "status"
        ]
        == "failed"
    )
    assert verify(monkeypatch, Response(b"not an exe"))["status"] == "failed"


@pytest.mark.parametrize(
    "body,status",
    [
        (b"<html>Example App download</html>", "verified"),
        (b"<html>Other software download</html>", "unverified"),
        (b"<html>Example App news</html>", "unverified"),
    ],
)
def test_landing_page_requires_software_identity_and_download_entry(
    monkeypatch, body, status
):
    result = verify(
        monkeypatch,
        Response(body, headers={"Content-Type": "text/html"}),
        url=CONFIG["homepage"],
        link_kind="landing_page",
    )
    assert result["status"] == status


def test_landing_page_decodes_declared_gbk_charset(monkeypatch):
    body = (
        '<html><head><meta charset="gbk"></head><body>示例软件 官方下载</body></html>'
    ).encode("gbk")
    monkeypatch.setattr(
        link_verifier,
        "get",
        lambda *a, **kw: Response(body, headers={"Content-Type": "text/html"}),
    )
    result = link_verifier.verify_link(
        {
            "platform": "win-x64",
            "url": "https://example.test/download",
            "link_kind": "landing_page",
        },
        {
            "id": "example",
            "name": "示例软件",
            "homepage": "https://example.test/download",
        },
        now=NOW,
    )
    assert result["status"] == "verified"


def test_landing_page_honors_content_type_charset(monkeypatch):
    body = "<html><body>示例软件 官方下载</body></html>".encode("gb18030")
    monkeypatch.setattr(
        link_verifier,
        "get",
        lambda *a, **kw: Response(
            body, headers={"Content-Type": "text/html; charset=GB2312"}
        ),
    )
    result = link_verifier.verify_link(
        {
            "platform": "win-x64",
            "url": "https://example.test/download",
            "link_kind": "landing_page",
        },
        {
            "id": "example",
            "name": "示例软件",
            "homepage": "https://example.test/download",
        },
        now=NOW,
    )
    assert result["status"] == "verified"


def test_unknown_redirect_host_is_never_requested(monkeypatch):
    calls = []

    def get(url, **kwargs):
        calls.append(url)
        return Response(
            status=302, headers={"Location": "https://unknown.test/wrong.exe"}
        )

    monkeypatch.setattr(link_verifier, "get", get)
    result = link_verifier.verify_link(
        {"platform": "win-x64", "url": "https://example.test/app.exe"}, CONFIG, now=NOW
    )
    assert result["status"] == "unverified"
    assert calls == ["https://example.test/app.exe"]


def test_restricted_access_is_distinct_from_dead_link(monkeypatch):
    assert verify(monkeypatch, Response(status=403))["status"] == "restricted"
    assert verify(monkeypatch, Response(status=404))["status"] == "failed"


MAINTENANCE_HTML = (
    b"<html><body>Our website is temporarily down for maintenance. "
    b"We expect to be back up shortly.</body></html>"
)


@pytest.mark.parametrize(
    "url,link_kind",
    [
        ("https://example.test/download", "landing_page"),
        ("https://example.test/app-x64.exe", "direct"),
    ],
)
def test_maintenance_page_is_transient_not_dead_link(monkeypatch, url, link_kind):
    """上游整站维护页既不是死链也不是反爬，必须与 404/403 区分开。"""
    result = verify(
        monkeypatch,
        Response(MAINTENANCE_HTML, headers={"Content-Type": "text/html"}),
        url=url,
        link_kind=link_kind,
    )
    assert result["status"] == "transient"
    assert result["reason"] == "upstream maintenance page"


def test_ordinary_error_page_is_still_failed(monkeypatch):
    """普通错误页不能被维护页识别误放行。"""
    result = verify(
        monkeypatch,
        Response(b"<html>Not found</html>", headers={"Content-Type": "text/html"}),
        url=CONFIG["homepage"],
        link_kind="landing_page",
    )
    assert result["status"] == "unverified"


def test_expired_signatures_are_rejected_without_request(monkeypatch):
    monkeypatch.setattr(
        link_verifier,
        "get",
        lambda *a, **kw: pytest.fail("must not request expired URL"),
    )
    url = "https://example.test/app.exe?X-Amz-Date=20261020T000000Z&X-Amz-Expires=3600"
    assert url_expiry(url) == datetime(2026, 10, 20, 1, tzinfo=timezone.utc)
    assert (
        link_verifier.verify_link({"platform": "win-x64", "url": url}, CONFIG, now=NOW)[
            "status"
        ]
        == "failed"
    )


def test_runtime_honors_verification_and_expiry():
    asset = {
        "url": "https://example.test/app.exe",
        "verification": {
            "status": "verified",
            "valid_until": (NOW + timedelta(hours=1)).isoformat(),
        },
    }
    assert asset_available(asset, NOW)
    assert not asset_available(asset, NOW + timedelta(hours=2))
    assert not asset_available({**asset, "verification": {"status": "restricted"}}, NOW)
    assert not asset_available({"url": "javascript:alert(1)"}, NOW)


@pytest.mark.parametrize("kind,has_range", [("direct", True), ("landing_page", False)])
def test_range_header_only_used_for_binary_downloads(monkeypatch, kind, has_range):
    calls = []
    response = Response(
        b"<html>Example App download</html>", headers={"Content-Type": "text/html"}
    )

    def get(url, **kwargs):
        calls.append(kwargs["headers"])
        return response

    monkeypatch.setattr(link_verifier, "get", get)
    link_verifier.verify_link(
        {"url": CONFIG["homepage"], "platform": "win-x64", "link_kind": kind},
        CONFIG,
        now=NOW,
    )
    assert ("Range" in calls[0]) is has_range
    assert response.read_sizes == [
        65536 if has_range else link_verifier.HTML_SAMPLE_BYTES
    ]
    assert response.closed


def test_http_406_retries_once_with_sync_user_agent(monkeypatch):
    # gitlab.gnome.org 的 generic package API 对浏览器 UA 返回 406，
    # 接受非浏览器 UA：第一次请求带浏览器 UA，406 后降级重试一次。
    from scripts.net import BROWSER_USER_AGENT, USER_AGENT

    calls = []
    rejected = Response(status=406)
    ok = Response()

    def get(url, **kwargs):
        calls.append(kwargs["headers"])
        return rejected if len(calls) == 1 else ok

    monkeypatch.setattr(link_verifier, "get", get)
    result = link_verifier.verify_link(
        {"url": "https://gitlab.test/api/app-x64.exe", "platform": "win-x64"},
        CONFIG,
        now=NOW,
    )

    assert result["status"] == "verified"
    assert len(calls) == 2
    assert calls[0]["User-Agent"] == BROWSER_USER_AGENT
    assert calls[1]["User-Agent"] == USER_AGENT
    assert rejected.closed


def test_http_406_persists_after_retry_is_failed(monkeypatch):
    calls = []
    response = Response(status=406)

    def get(url, **kwargs):
        calls.append(kwargs["headers"])
        return response

    monkeypatch.setattr(link_verifier, "get", get)
    result = link_verifier.verify_link(
        {"url": "https://example.test/app-x64.exe", "platform": "win-x64"},
        CONFIG,
        now=NOW,
    )

    assert result["status"] == "failed"
    assert result["reason"] == "HTTP 406"
    assert len(calls) == 2


def test_http_403_retries_once_with_sync_user_agent(monkeypatch):
    """SourceForge downloads.* 对浏览器 UA 返回 403，对同步器 UA 正常 302。

    skim 通过 brew cask 指向 SourceForge 直链，长期因浏览器 UA 被判 restricted。
    403 属于"因 UA 被拒"，应和 406 一样降级重试一次。
    """
    from scripts.net import BROWSER_USER_AGENT, USER_AGENT

    calls = []
    rejected = Response(status=403)
    ok = Response()

    def get(url, **kwargs):
        calls.append(kwargs["headers"])
        return rejected if len(calls) == 1 else ok

    monkeypatch.setattr(link_verifier, "get", get)
    result = link_verifier.verify_link(
        {
            "url": "https://downloads.sourceforge.test/app-x64.exe",
            "platform": "win-x64",
        },
        CONFIG,
        now=NOW,
    )

    assert result["status"] == "verified"
    assert len(calls) == 2
    assert calls[0]["User-Agent"] == BROWSER_USER_AGENT
    assert calls[1]["User-Agent"] == USER_AGENT
    assert rejected.closed


def test_http_403_persists_after_retry_is_restricted(monkeypatch):
    """重试只换 UA，不放宽判定：两次都 403 时依旧是 restricted，不能变成功。"""
    calls = []
    response = Response(status=403)

    def get(url, **kwargs):
        calls.append(kwargs["headers"])
        return response

    monkeypatch.setattr(link_verifier, "get", get)
    result = link_verifier.verify_link(
        {"url": "https://example.test/app-x64.exe", "platform": "win-x64"},
        CONFIG,
        now=NOW,
    )

    assert result["status"] == "restricted"
    assert result["http_status"] == 403
    assert len(calls) == 2


def test_direct_link_accepts_binary_octet_stream(monkeypatch):
    """S3/Cloudflare 等对象存储常将安装包标为 binary/octet-stream，无 sigs 的格式（如 dmg）应能正常核验。"""
    response = Response(
        body=b"\x00" * 1024,
        headers={"Content-Type": "binary/octet-stream"},
    )
    result = verify(
        monkeypatch,
        response,
        url="https://example.test/app-universal.dmg",
        platform="mac-universal",
    )
    assert result["status"] == "verified"
    assert result["content_type"] == "binary/octet-stream"


def test_direct_link_rejects_insufficient_evidence_when_unknown_content_type(
    monkeypatch,
):
    """既无 attachment、无有效扩展名签名，又非 application/ 或 binary/ 类型时，判定为证据不足。"""
    response = Response(
        body=b"\x00" * 1024,
        headers={"Content-Type": "unknown/custom-stream"},
    )
    result = verify(
        monkeypatch,
        response,
        url="https://example.test/app-universal.dmg",
        platform="mac-universal",
    )
    assert result["status"] == "unverified"
    assert result["reason"] == "insufficient download response evidence"


def test_http_403_curl_cffi_retry_preserves_impersonated_browser_headers(monkeypatch):
    """启用 curl_cffi 指纹模拟重试时，只传 Range，不覆盖 curl_cffi 配套的真实浏览器 UA。"""
    calls: list[dict] = []
    responses = iter([Response(status=403), Response(status=403), Response()])

    def fake_get(url, **kwargs):
        calls.append(kwargs)
        return next(responses)

    monkeypatch.setattr(link_verifier, "get", fake_get)
    monkeypatch.setattr(link_verifier, "curl_cffi_available", lambda: True)

    result = link_verifier.verify_link(
        {"url": "https://example.test/app-x64.exe", "platform": "win-x64"},
        CONFIG,
        now=NOW,
    )

    assert result["status"] == "verified"
    assert len(calls) == 3
    assert calls[2].get("impersonate") is True
    assert calls[2]["headers"] == {"Range": "bytes=0-65535"}


def test_direct_link_404_retries_with_sync_user_agent_for_waf_stealth_404(monkeypatch):
    """Cloudflare 等 WAF 对浏览器 UA/TLS 失配返回伪装 404 时，直链换同步器 UA 复核应通过。"""
    from scripts.net import BROWSER_USER_AGENT, USER_AGENT

    calls: list[dict] = []
    stealth_404 = Response(status=404, headers={"Content-Type": "text/html"})
    ok = Response(headers={"Content-Type": "binary/octet-stream"})

    def fake_get(url, **kwargs):
        calls.append(kwargs["headers"])
        return stealth_404 if len(calls) == 1 else ok

    monkeypatch.setattr(link_verifier, "get", fake_get)
    result = link_verifier.verify_link(
        {
            "url": "https://example.test/toolbox-x64.exe",
            "platform": "win-x64",
            "link_kind": "direct",
        },
        CONFIG,
        now=NOW,
    )

    assert result["status"] == "verified"
    assert len(calls) == 2
    assert calls[0]["User-Agent"] == BROWSER_USER_AGENT
    assert calls[1]["User-Agent"] == USER_AGENT
    assert stealth_404.closed


def test_direct_link_404_persists_after_retry_is_failed(monkeypatch):
    """真实 404 经同步器 UA 复核后仍为 404，必须继续判为 failed。"""
    calls: list[dict] = []
    not_found = Response(status=404)

    def fake_get(url, **kwargs):
        calls.append(kwargs["headers"])
        return not_found

    monkeypatch.setattr(link_verifier, "get", fake_get)
    result = link_verifier.verify_link(
        {
            "url": "https://example.test/missing-x64.exe",
            "platform": "win-x64",
            "link_kind": "direct",
        },
        CONFIG,
        now=NOW,
    )

    assert result["status"] == "failed"
    assert result["reason"] == "HTTP 404"
    assert len(calls) == 2
