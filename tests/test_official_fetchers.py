from __future__ import annotations

import pytest

from scripts.fetchers import (
    blender,
    chrome,
    download_page,
    fedora,
    firefox,
    nodejs,
    steam,
    ubuntu,
    virtualbox,
)


def test_firefox_fetcher_uses_mozilla_product_details(monkeypatch):
    monkeypatch.setattr(
        firefox,
        "get_json",
        lambda *_, **__: {"LATEST_FIREFOX_VERSION": "145.0.1"},
    )

    result = firefox.fetch(
        {
            "lang": "en-US",
            "platforms": [
                {"platform": "win-x64", "os": "win64"},
                {"platform": "mac-universal", "os": "osx"},
            ],
        }
    )

    assert result.version == "145.0.1"
    assert result.version_source == firefox.VERSION_SOURCE
    assert [asset.platform for asset in result.assets] == ["win-x64", "mac-universal"]
    assert all(asset.link_kind == "direct" for asset in result.assets)
    assert "product=firefox-latest-ssl" in result.assets[0].url
    assert "lang=en-US" in result.assets[0].url


def test_nodejs_fetcher_uses_latest_lts_release(monkeypatch):
    monkeypatch.setattr(
        nodejs,
        "get_json",
        lambda *_, **__: [
            {"version": "v26.0.0", "lts": False, "files": ["win-x64"]},
            {
                "version": "v24.11.1",
                "lts": "Krypton",
                "files": ["win-x64-zip", "linux-x64"],
            },
        ],
    )

    result = nodejs.fetch(
        {
            "platforms": [
                {
                    "platform": "win-x64",
                    "file_key": "win-x64-zip",
                    "filename": "node-{version}-win-x64.zip",
                },
                {
                    "platform": "linux-x64",
                    "file_key": "linux-x64",
                    "filename": "node-{version}-linux-x64.tar.xz",
                },
            ],
        }
    )

    assert result.version == "24.11.1"
    assert result.version_source == nodejs.VERSION_SOURCE
    assert all(asset.link_kind == "direct" for asset in result.assets)
    assert result.assets[0].url.endswith("/v24.11.1/node-v24.11.1-win-x64.zip")
    assert result.assets[1].url.endswith("/v24.11.1/node-v24.11.1-linux-x64.tar.xz")


def test_ubuntu_fetcher_uses_latest_release_index(monkeypatch):
    responses = {
        ubuntu.RELEASES_URL: """
            <a href="25.10/">25.10/</a> Ubuntu 25.10 (Questing Quokka)
            <a href="26.04/">26.04/</a> Ubuntu 26.04 LTS (Resolute Raccoon)
        """,
        "https://releases.ubuntu.com/26.04/": """
            <a href="ubuntu-26.04-desktop-amd64.iso">desktop</a>
            <a href="ubuntu-26.04-live-server-amd64.iso">server</a>
        """,
    }

    class Response:
        def __init__(self, text: str):
            self.text = text

        def raise_for_status(self):
            return None

    monkeypatch.setattr(ubuntu, "get", lambda url, **_: Response(responses[url]))

    result = ubuntu.fetch(
        {
            "platforms": [
                {
                    "platform": "desktop-amd64",
                    "pattern": "ubuntu-{version}-desktop-amd64.iso",
                },
                {
                    "platform": "server-amd64",
                    "pattern": "ubuntu-{version}-live-server-amd64.iso",
                },
            ],
        }
    )

    assert result.version == "26.04"
    assert result.version_source == ubuntu.VERSION_SOURCE
    assert (
        result.assets[0].url
        == "https://releases.ubuntu.com/26.04/ubuntu-26.04-desktop-amd64.iso"
    )
    assert (
        result.assets[1].url
        == "https://releases.ubuntu.com/26.04/ubuntu-26.04-live-server-amd64.iso"
    )


def test_fedora_fetcher_uses_highest_release_directory(monkeypatch):
    responses = {
        fedora.RELEASES_URL: """
            <a href="43/">43/</a>
            <a href="44/">44/</a>
        """,
        "https://dl.fedoraproject.org/pub/fedora/linux/releases/44/Workstation/x86_64/iso/": """
            <a href="Fedora-Workstation-44-1.7-x86_64-CHECKSUM">checksum</a>
            <a href="Fedora-Workstation-Live-44-1.7.x86_64.iso">iso</a>
        """,
    }

    class Response:
        def __init__(self, text: str):
            self.text = text

        def raise_for_status(self):
            return None

    monkeypatch.setattr(fedora, "get", lambda url, **_: Response(responses[url]))

    result = fedora.fetch(
        {
            "platforms": [
                {
                    "platform": "workstation-live-x86_64",
                    "pattern": "Fedora-Workstation-Live-{version}-*.x86_64.iso",
                },
            ],
        }
    )

    assert result.version == "44"
    assert result.version_source == fedora.VERSION_SOURCE
    assert result.assets[0].url == (
        "https://dl.fedoraproject.org/pub/fedora/linux/releases/44/"
        "Workstation/x86_64/iso/Fedora-Workstation-Live-44-1.7.x86_64.iso"
    )


def test_blender_fetcher_reads_official_release_directory(monkeypatch):
    """blender.org 主站被 Cloudflare 挑战挡住，改为解析官方下载目录索引。"""
    responses = {
        blender.INDEX_URL: """
            <a href="../">../</a>
            <a href="Blender4.5/">Blender4.5/</a>
            <a href="Blender5.2/">Blender5.2/</a>
            <a href="Blender5.3/">Blender5.3/</a>
        """,
        "https://download.blender.org/release/Blender5.3/": """
            <a href="../">../</a>
            <a href="blender-5.3.0-linux-x64.tar.xz">linux</a>
            <a href="blender-5.3.0-macos-arm64.dmg">mac arm64</a>
            <a href="blender-5.3.0-windows-arm64.msi">win arm64</a>
            <a href="blender-5.3.0-windows-x64.msi">win x64</a>
            <a href="blender-5.3.0-windows-x64.zip">win x64 zip</a>
            <a href="blender-5.3.0.sha256">checksum</a>
        """,
    }

    class Response:
        def __init__(self, text: str):
            self.text = text

        def raise_for_status(self):
            return None

    monkeypatch.setattr(blender, "get", lambda url, **_: Response(responses[url]))

    result = blender.fetch(
        {
            "platforms": [
                {"platform": "win-x64", "pattern": "blender-{version}-windows-x64.msi"},
                {
                    "platform": "mac-arm64",
                    "pattern": "blender-{version}-macos-arm64.dmg",
                },
                {
                    "platform": "linux-x64",
                    "pattern": "blender-{version}-linux-x64.tar.xz",
                },
            ],
        }
    )

    # 版本来自目录里的真实文件名，不再是 sync_date。
    assert result.version == "5.3.0"
    assert result.version_source == blender.VERSION_SOURCE
    assert [asset.platform for asset in result.assets] == [
        "win-x64",
        "mac-arm64",
        "linux-x64",
    ]
    assert all(asset.link_kind == "direct" for asset in result.assets)
    # 不能把 windows-arm64.msi 或 .zip 误当 x64 安装器。
    assert result.assets[0].filename == "blender-5.3.0-windows-x64.msi"
    assert result.assets[0].url == (
        "https://download.blender.org/release/Blender5.3/blender-5.3.0-windows-x64.msi"
    )


def test_blender_fetcher_takes_highest_patch_version(monkeypatch):
    responses = {
        blender.INDEX_URL: '<a href="Blender4.5/">4.5/</a>',
        "https://download.blender.org/release/Blender4.5/": """
            <a href="blender-4.5.9-windows-x64.msi">old</a>
            <a href="blender-4.5.16-windows-x64.msi">new</a>
        """,
    }

    class Response:
        def __init__(self, text: str):
            self.text = text

        def raise_for_status(self):
            return None

    monkeypatch.setattr(blender, "get", lambda url, **_: Response(responses[url]))

    result = blender.fetch(
        {
            "platforms": [
                {"platform": "win-x64", "pattern": "blender-{version}-windows-x64.msi"}
            ]
        }
    )

    assert result.version == "4.5.16"
    assert result.assets[0].filename == "blender-4.5.16-windows-x64.msi"


def test_blender_fetcher_rejects_ambiguous_pattern(monkeypatch):
    """pattern 同时命中多个文件时必须报错，不能靠排序猜一个。"""
    responses = {
        blender.INDEX_URL: '<a href="Blender5.3/">5.3/</a>',
        "https://download.blender.org/release/Blender5.3/": """
            <a href="blender-5.3.0-windows-x64.msi">a</a>
            <a href="blender-5.3.0-windows-x64.zip">b</a>
        """,
    }

    class Response:
        def __init__(self, text: str):
            self.text = text

        def raise_for_status(self):
            return None

    monkeypatch.setattr(blender, "get", lambda url, **_: Response(responses[url]))

    with pytest.raises(blender.FetchError):
        blender.fetch(
            {
                "platforms": [
                    {
                        "platform": "win-x64",
                        "pattern": "blender-{version}-windows-x64.*",
                    }
                ]
            }
        )


def test_download_page_fetcher_marks_sync_date_and_preserves_link_kind():
    result = download_page.fetch(
        {
            "source": "Official test download page",
            "homepage": "https://example.test/app",
            "platforms": [
                {
                    "platform": "win-x64",
                    "download_url": "https://example.test/latest.exe",
                    "link_kind": "direct",
                }
            ],
        }
    )

    assert result.source == "Official test download page"
    assert result.version_kind == "sync_date"
    assert result.version_source == "UTC sync date; no public version API"
    assert result.assets[0].link_kind == "direct"


def test_virtualbox_fetcher_reads_latest_txt_and_directory(monkeypatch):
    """virtualbox.org wiki 在 CI IP 上会返回 410，改为解析 download.virtualbox.org。"""
    responses = {
        virtualbox.LATEST_URL: "7.2.22\n",
        "https://download.virtualbox.org/virtualbox/7.2.22/": """
            <a href="../">../</a>
            <a href="VirtualBox-7.2.22-175245-Win.exe">win</a>
            <a href="VirtualBox-7.2.22-175245-macOSArm64.dmg">mac arm64</a>
            <a href="VirtualBox-7.2.22-175245-OSX.dmg">mac x64</a>
            <a href="VirtualBox-7.2.22-175245-Linux_amd64.run">linux</a>
            <a href="SHA256SUMS">checksum</a>
        """,
    }

    class Response:
        def __init__(self, text: str):
            self.text = text

        def raise_for_status(self):
            return None

    monkeypatch.setattr(virtualbox, "get", lambda url, **_: Response(responses[url]))

    result = virtualbox.fetch(
        {
            "platforms": [
                {"platform": "win-x64", "pattern": "VirtualBox-{version}-*-Win.exe"},
                {
                    "platform": "mac-arm64",
                    "pattern": "VirtualBox-{version}-*-macOSArm64.dmg",
                },
                {"platform": "mac-x64", "pattern": "VirtualBox-{version}-*-OSX.dmg"},
                {
                    "platform": "linux-x64",
                    "pattern": "VirtualBox-{version}-*-Linux_amd64.run",
                },
            ],
        }
    )

    assert result.version == "7.2.22"
    assert result.version_source == virtualbox.VERSION_SOURCE
    assert [asset.platform for asset in result.assets] == [
        "win-x64",
        "mac-arm64",
        "mac-x64",
        "linux-x64",
    ]
    assert all(asset.link_kind == "direct" for asset in result.assets)
    assert result.assets[0].filename == "VirtualBox-7.2.22-175245-Win.exe"
    assert result.assets[0].url == (
        "https://download.virtualbox.org/virtualbox/7.2.22/VirtualBox-7.2.22-175245-Win.exe"
    )


def test_virtualbox_fetcher_rejects_missing_or_ambiguous_pattern(monkeypatch):
    responses = {
        virtualbox.LATEST_URL: "7.2.22\n",
        "https://download.virtualbox.org/virtualbox/7.2.22/": """
            <a href="VirtualBox-7.2.22-175245-Win.exe">a</a>
            <a href="VirtualBox-7.2.22-175246-Win.exe">b</a>
        """,
    }

    class Response:
        def __init__(self, text: str):
            self.text = text

        def raise_for_status(self):
            return None

    monkeypatch.setattr(virtualbox, "get", lambda url, **_: Response(responses[url]))

    with pytest.raises(virtualbox.FetchError):
        virtualbox.fetch(
            {
                "platforms": [
                    {"platform": "win-x64", "pattern": "VirtualBox-{version}-*-Win.exe"}
                ]
            }
        )

    with pytest.raises(virtualbox.FetchError):
        virtualbox.fetch(
            {
                "platforms": [
                    {
                        "platform": "linux-x64",
                        "pattern": "VirtualBox-{version}-*-Linux_amd64.run",
                    }
                ]
            }
        )


def test_chrome_and_steam_default_link_kind_to_direct(monkeypatch):
    monkeypatch.setattr(
        chrome, "get_json", lambda *_, **__: {"versions": [{"version": "135.0.0.1"}]}
    )
    chrome_res = chrome.fetch(
        {
            "platforms": [
                {
                    "platform": "win-x64",
                    "os_key": "win64",
                    "channel": "stable",
                    "download_url": "https://dl.google.com/chrome/install/standalonesetup64.exe",
                }
            ]
        }
    )
    assert chrome_res.version == "135.0.0.1"
    assert chrome_res.assets[0].link_kind == "direct"

    class _SteamResp:
        text = '"version" "1769731672"'

        def raise_for_status(self):
            return None

    monkeypatch.setattr(steam, "get", lambda *_, **__: _SteamResp())
    steam_res = steam.fetch(
        {
            "platforms": [
                {
                    "platform": "win-x64",
                    "download_url": "https://cdn.fastly.steamstatic.com/client/installer/SteamSetup.exe",
                }
            ]
        }
    )
    assert steam_res.assets[0].link_kind == "direct"
