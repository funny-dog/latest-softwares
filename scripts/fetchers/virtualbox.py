"""VirtualBox official release directory fetcher.

www.virtualbox.org/wiki/Downloads 在 GitHub Actions 等数据中心 IP 上会间歇返回
HTTP 410 Gone，导致落地页核验失败。官方真正存放版本标记与安装包的
`download.virtualbox.org` 是普通目录索引，可直接读取 LATEST.TXT 并列举安装包：

    https://download.virtualbox.org/virtualbox/LATEST.TXT → 7.2.22
    https://download.virtualbox.org/virtualbox/7.2.22/    → VirtualBox-7.2.22-*-Win.exe 等

按目录索引解析最新版本号与各平台官方直链，避免依赖易误杀的 Trac Wiki 页面。
"""

from __future__ import annotations

import re
from fnmatch import fnmatchcase
from typing import Any
from urllib.parse import urljoin

from ..link_utils import LINK_KIND_DIRECT
from ..net import browser_headers, get
from .base import VERSION_KIND_RELEASE, AssetInfo, FetchError, FetchResult

LATEST_URL = "https://download.virtualbox.org/virtualbox/LATEST.TXT"
BASE_URL = "https://download.virtualbox.org/virtualbox/"
VERSION_SOURCE = "VirtualBox official download directory"
TIMEOUT = 30

VERSION_RE = re.compile(r"^\d+\.\d+\.\d+$")
FILE_HREF_RE = re.compile(r'href="(?P<filename>[^"]+)"')


def fetch(args: dict[str, Any]) -> FetchResult:
    """从 VirtualBox 官方下载目录索引获取最新版本及各平台直链。"""
    platforms = args.get("platforms", [])
    if not platforms:
        raise FetchError("virtualbox: platforms must be a non-empty list")

    latest_response = get(LATEST_URL, headers=browser_headers(), timeout=TIMEOUT)
    latest_response.raise_for_status()
    version = latest_response.text.strip()
    if not VERSION_RE.match(version):
        raise FetchError(f"virtualbox: unexpected LATEST.TXT version {version!r}")

    release_url = urljoin(BASE_URL, f"{version}/")
    release_response = get(release_url, headers=browser_headers(), timeout=TIMEOUT)
    release_response.raise_for_status()
    files = [
        match.group("filename")
        for match in FILE_HREF_RE.finditer(release_response.text)
    ]

    assets: list[AssetInfo] = []
    for spec in platforms:
        pattern = spec["pattern"].format(version=version)
        matches = [filename for filename in files if fnmatchcase(filename, pattern)]
        if len(matches) > 1:
            raise FetchError(
                f"virtualbox@{version}: {spec['platform']} pattern {pattern!r} "
                f"匹配多个文件，需收紧规则: {sorted(matches)}"
            )
        if not matches:
            raise FetchError(
                f"virtualbox@{version}: no release file matched {pattern!r}"
            )
        filename = matches[0]
        assets.append(
            AssetInfo(
                platform=spec["platform"],
                url=urljoin(release_url, filename),
                link_kind=spec.get("link_kind", LINK_KIND_DIRECT),
                filename=filename,
            )
        )

    return FetchResult(
        id="",
        name="VirtualBox",
        version=version,
        source="VirtualBox official download directory",
        version_kind=VERSION_KIND_RELEASE,
        version_source=VERSION_SOURCE,
        homepage="https://www.virtualbox.org/wiki/Downloads",
        notes_url=release_url,
        assets=assets,
    )
