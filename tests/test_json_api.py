from __future__ import annotations

import pytest

from scripts.fetchers import json_api
from scripts.fetchers.base import FetchError


def test_json_api_hashicorp_files_match_and_single_http_call(monkeypatch):
    calls: list[tuple[str, dict]] = []
    payload = {
        "version": "1.17.3",
        "timestamp_created": "2026-12-02T13:43:53.934Z",
        "builds": [
            {
                "os": "windows",
                "arch": "amd64",
                "url": "https://releases.hashicorp.com/terraform/1.17.3/terraform_1.17.3_windows_amd64.zip",
            },
            {
                "os": "darwin",
                "arch": "arm64",
                "url": "https://releases.hashicorp.com/terraform/1.17.3/terraform_1.17.3_darwin_arm64.zip",
            },
        ],
    }

    def fake_get_json(url, **kwargs):
        calls.append((url, kwargs))
        return payload

    monkeypatch.setattr(json_api, "get_json", fake_get_json)

    res = json_api.fetch(
        {
            "url": "https://api.releases.hashicorp.com/v1/releases/terraform/latest",
            "source": "HashiCorp Releases API",
            "version_path": "version",
            "released_at_path": "timestamp_created",
            "platforms": [
                {
                    "platform": "win-x64",
                    "files_path": "builds",
                    "match": {"os": "windows", "arch": "amd64"},
                },
                {
                    "platform": "mac-arm64",
                    "files_path": "builds",
                    "match": {"os": "darwin", "arch": "arm64"},
                },
            ],
        }
    )

    assert len(calls) == 1
    assert calls[0][1].get("conditional_cache") is True
    assert res.version == "1.17.3"
    assert res.released_at == "2026-12-02T13:43:53.934Z"
    assert [a.platform for a in res.assets] == ["win-x64", "mac-arm64"]
    assert all(a.link_kind == "direct" for a in res.assets)
    assert res.assets[0].filename == "terraform_1.17.3_windows_amd64.zip"


def test_json_api_go_root_list_filter_and_template(monkeypatch):
    sha = "a" * 64
    payload = [
        {"version": "go1.28rc1", "stable": False, "files": []},
        {
            "version": "go1.27.5",
            "stable": True,
            "files": [
                {
                    "filename": "go1.27.5.windows-amd64.msi",
                    "os": "windows",
                    "arch": "amd64",
                    "kind": "installer",
                    "sha256": sha,
                    "size": 75000000,
                },
                {
                    "filename": "go1.27.5.linux-amd64.tar.gz",
                    "os": "linux",
                    "arch": "amd64",
                    "kind": "archive",
                    "sha256": sha,
                    "size": 70000000,
                },
            ],
        },
    ]
    monkeypatch.setattr(json_api, "get_json", lambda *_, **__: payload)

    res = json_api.fetch(
        {
            "url": "https://go.dev/dl/?mode=json",
            "items_path": ".",
            "item_filter": {"stable": True},
            "item_select": "first",
            "version_path": "version",
            "version_prefix_strip": "go",
            "platforms": [
                {
                    "platform": "win-x64",
                    "files_path": "files",
                    "match": {"os": "windows", "arch": "amd64", "kind": "installer"},
                    "url_template": "https://go.dev/dl/{filename}",
                },
                {
                    "platform": "linux-x64",
                    "files_path": "files",
                    "match": {"os": "linux", "arch": "amd64", "kind": "archive"},
                    "url_template": "https://go.dev/dl/{filename}",
                },
            ],
        }
    )

    assert res.version == "1.27.5"
    assert res.assets[0].url == "https://go.dev/dl/go1.27.5.windows-amd64.msi"
    assert res.assets[0].sha256 == sha
    assert res.assets[0].size == 75000000


def test_json_api_python_max_version_and_regex_filter(monkeypatch):
    payload = [
        {
            "name": "Python 3.9.25",
            "is_published": True,
            "pre_release": False,
            "release_date": "2025-10-31T00:00:00Z",
            "release_notes_url": "https://docs.python.org/release/3.9.25/",
        },
        {
            "name": "Python 3.15.3",
            "is_published": True,
            "pre_release": False,
            "release_date": "2026-12-08T15:34:24Z",
            "release_notes_url": "https://docs.python.org/release/3.15.3/",
        },
        {
            "name": "Python 3.16.0a1",
            "is_published": True,
            "pre_release": True,
            "release_date": "2026-12-10T00:00:00Z",
        },
    ]
    monkeypatch.setattr(json_api, "get_json", lambda *_, **__: payload)

    res = json_api.fetch(
        {
            "url": "https://www.python.org/api/v2/downloads/release/",
            "items_path": ".",
            "item_filter": {
                "is_published": True,
                "pre_release": False,
                "name": {"regex": r"^Python 3\.\d+\.\d+$"},
            },
            "item_select": "max_version",
            "version_path": "name",
            "version_prefix_strip": "Python ",
            "released_at_path": "release_date",
            "notes_url_path": "release_notes_url",
            "platforms": [
                {
                    "platform": "win-x64",
                    "url_template": "https://www.python.org/ftp/python/{version}/python-{version}-amd64.exe",
                },
            ],
        }
    )

    assert res.version == "3.15.3"
    assert res.notes_url == "https://docs.python.org/release/3.15.3/"
    assert (
        res.assets[0].url
        == "https://www.python.org/ftp/python/3.15.3/python-3.15.3-amd64.exe"
    )


def test_json_api_per_platform_version_and_url_path_template(monkeypatch):
    payload = {
        "Version": "1.106.6",
        "MSIsVersion": "1.106.6",
        "MacZipsVersion": "1.106.7",
        "MSIs": {"amd64": "tailscale-setup-1.106.6-amd64.msi"},
        "MacZips": {"universal-package": "Tailscale-1.106.7-macos.pkg"},
    }
    monkeypatch.setattr(json_api, "get_json", lambda *_, **__: payload)

    res = json_api.fetch(
        {
            "url": "https://pkgs.tailscale.com/stable/?mode=json",
            "version_path": "Version",
            "platforms": [
                {
                    "platform": "win-x64",
                    "version_path": "MSIsVersion",
                    "url_path": "MSIs.amd64",
                    "url_template": "https://pkgs.tailscale.com/stable/{value}",
                },
                {
                    "platform": "mac-universal",
                    "version_path": "MacZipsVersion",
                    "url_path": "MacZips.universal-package",
                    "url_template": "https://pkgs.tailscale.com/stable/{value}",
                },
            ],
        }
    )

    assert res.version == "1.106.6"
    assert res.assets[0].version == "1.106.6"
    assert res.assets[1].version == "1.106.7"
    assert (
        res.assets[1].url
        == "https://pkgs.tailscale.com/stable/Tailscale-1.106.7-macos.pkg"
    )


def test_json_api_rejects_ambiguous_files_match(monkeypatch):
    payload = {
        "version": "1.0.0",
        "files": [
            {"os": "win", "url": "https://example.test/a.exe"},
            {"os": "win", "url": "https://example.test/b.exe"},
        ],
    }
    monkeypatch.setattr(json_api, "get_json", lambda *_, **__: payload)

    with pytest.raises(FetchError, match="multiple files"):
        json_api.fetch(
            {
                "url": "https://example.test/api.json",
                "version_path": "version",
                "platforms": [
                    {
                        "platform": "win-x64",
                        "files_path": "files",
                        "match": {"os": "win"},
                    }
                ],
            }
        )


def test_json_api_rejects_empty_platforms_and_missing_match(monkeypatch):
    with pytest.raises(FetchError, match="non-empty list"):
        json_api.fetch({"url": "https://example.test/api.json", "platforms": []})

    monkeypatch.setattr(
        json_api, "get_json", lambda *_, **__: {"version": "1.0", "files": []}
    )
    with pytest.raises(FetchError, match="no file matched"):
        json_api.fetch(
            {
                "url": "https://example.test/api.json",
                "version_path": "version",
                "platforms": [
                    {
                        "platform": "win-x64",
                        "files_path": "files",
                        "match": {"os": "windows"},
                    }
                ],
            }
        )


def test_json_api_preserves_stripped_version_and_compound_rules(monkeypatch):
    payload = [
        {
            "version": "go1.27.5",
            "stable": 1,  # 整数 1 不能与布尔 True 混淆
            "files": [],
        },
        {
            "version": "go1.27.4",
            "stable": True,
            "files": [
                {
                    "filename": "app-darwin-x64.dmg",
                    "version": "go1.27.4",
                },
                {
                    "filename": "app-darwin-arm64.dmg",
                    "version": "go1.27.4",
                },
            ],
        },
    ]
    monkeypatch.setattr(json_api, "get_json", lambda *_, **__: payload)

    res = json_api.fetch(
        {
            "url": "https://example.test/releases.json",
            "items_path": ".",
            "item_filter": {"stable": True},
            "item_select": "first",
            "version_path": "version",
            "version_prefix_strip": "go",
            "platforms": [
                {
                    "platform": "mac-arm64",
                    "files_path": "files",
                    "match": {"filename": {"glob": "*.dmg", "regex": "arm64"}},
                    "url_template": "https://dl.example.test/{version}/{filename}",
                }
            ],
        }
    )
    assert res.version == "1.27.4"
    # matched_file["version"] ("go1.27.4") 不应覆盖裁剪后的 {version} ("1.27.4")
    assert res.assets[0].url == "https://dl.example.test/1.27.4/app-darwin-arm64.dmg"


def test_json_api_cache_key_respects_per_platform_headers_and_bad_template(
    monkeypatch,
):
    seen_headers: list[dict | None] = []

    def fake_get_json(url, **kwargs):
        hdrs = kwargs.get("headers")
        seen_headers.append(hdrs)
        plat_tag = (hdrs or {}).get("X-Platform", "default")
        return {
            "version": "2.0.0",
            "url": f"https://dl.example.test/{plat_tag}.bin",
        }

    monkeypatch.setattr(json_api, "get_json", fake_get_json)

    res = json_api.fetch(
        {
            "url": "https://api.example.test/latest",
            "version_path": "version",
            "platforms": [
                {
                    "platform": "win-x64",
                    "headers": {"X-Platform": "win"},
                    "url_path": "url",
                },
                {
                    "platform": "mac-arm64",
                    "headers": {"X-Platform": "mac"},
                    "url_path": "url",
                },
            ],
        }
    )
    assert len(seen_headers) == 2
    assert res.assets[0].url == "https://dl.example.test/win.bin"
    assert res.assets[1].url == "https://dl.example.test/mac.bin"

    with pytest.raises(FetchError, match="template"):
        json_api.fetch(
            {
                "url": "https://api.example.test/latest",
                "version_path": "version",
                "platforms": [
                    {
                        "platform": "win-x64",
                        "url_template": "https://dl.example.test/{0}",
                    }
                ],
            }
        )


def test_json_api_attaches_github_headers_only_for_github_api(monkeypatch):
    """访问 api.github.com 时自动注入 github_headers（含 GITHUB_TOKEN），非 GitHub 域名绝不泄露 Token。"""
    monkeypatch.setenv("GITHUB_TOKEN", "ghp_test_secret_token")
    calls: list[tuple[str, dict | None]] = []

    def fake_get_json(url, **kwargs):
        calls.append((url, kwargs.get("headers")))
        return {"tag_name": "v3.20.0", "url": "https://get.helm.sh/helm.zip"}

    monkeypatch.setattr(json_api, "get_json", fake_get_json)

    res = json_api.fetch(
        {
            "version_path": "tag_name",
            "version_prefix_strip": "v",
            "platforms": [
                {
                    "platform": "win-x64",
                    "url": "https://api.github.com/repos/helm/helm/releases/latest",
                    "url_template": "https://get.helm.sh/helm-v{version}-windows-amd64.zip",
                },
                {
                    "platform": "linux-x64",
                    "url": "https://example.test/release.json",
                    "url_path": "url",
                },
            ],
        }
    )

    assert res.version == "3.20.0"
    assert len(calls) == 2
    gh_url, gh_hdrs = calls[0]
    assert gh_url == "https://api.github.com/repos/helm/helm/releases/latest"
    assert gh_hdrs is not None
    assert gh_hdrs["Authorization"] == "Bearer ghp_test_secret_token"
    assert gh_hdrs["Accept"] == "application/vnd.github+json"

    other_url, other_hdrs = calls[1]
    assert other_url == "https://example.test/release.json"
    assert other_hdrs is None
