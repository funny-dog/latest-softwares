from __future__ import annotations

from scripts import diagnose_drift


def test_suggest_pattern_candidates_ranks_matching_os_and_arch():
    assets = [
        "App-2.0.0-arm64.dmg",
        "App-2.0.0-x86_64.dmg",
        "App-2.0.0-x86_64.AppImage",
        "App-2.0.0-x86_64.AppImage.sha256",
        "App-2.0.0-win64.exe",
    ]

    linux_hits = diagnose_drift.suggest_pattern_candidates(
        "linux-x64", assets, version="2.0.0"
    )
    assert linux_hits
    assert linux_hits[0] == "App-*-x86_64.AppImage"
    assert all(not h.endswith(".sha256") for h in linux_hits)

    mac_hits = diagnose_drift.suggest_pattern_candidates(
        "mac-arm64", assets, version="2.0.0"
    )
    assert mac_hits[0] == "App-*-arm64.dmg"

    # "darwin" 包含子串 "win"、"emacs" 包含子串 "mac"，不能误判为跨平台资产
    darwin_hits = diagnose_drift.suggest_pattern_candidates(
        "mac-arm64",
        [
            "navi-v2.24.0-aarch64-apple-darwin.tar.gz",
            "navi-v2.24.0-x86_64-pc-windows-gnu.zip",
        ],
        version="2.24.0",
    )
    assert darwin_hits == ["navi-v*-aarch64-apple-darwin.tar.gz"]

    emacs_hits = diagnose_drift.suggest_pattern_candidates(
        "win-x64",
        ["emacs-29.4-x86_64-installer.exe", "emacs-29.4-arm64.dmg"],
        version="29.4",
    )
    assert emacs_hits == ["emacs-*-x86_64-installer.exe"]


def test_diagnose_classifies_drift_categories_and_suggests_github_fix(monkeypatch):
    config = {
        "packages": [
            {
                "id": "demo-gh",
                "fetcher": "github_release",
                "args": {"repo": "owner/demo"},
            },
            {"id": "demo-cdn", "fetcher": "package_manifest", "args": {}},
            {"id": "demo-arch", "fetcher": "github_release", "args": {}},
            {"id": "demo-winget", "fetcher": "package_manifest", "args": {}},
            {"id": "demo-none", "fetcher": "chrome_official", "args": {}},
        ]
    }
    latest = {
        "packages": [
            {
                "id": "demo-gh",
                "warnings": ["linux-x64: 没有匹配 asset pattern 'demo-old-amd64.deb'"],
                "assets": [
                    {
                        "platform": "linux-x64",
                        "url": "https://github.com/owner/demo",
                        "link_kind": "landing_page",
                        "fallback": True,
                    }
                ],
            },
            {
                "id": "demo-cdn",
                "assets": [
                    {
                        "platform": "win-x64",
                        "url": "https://example.test/",
                        "link_kind": "landing_page",
                        "fallback": True,
                    }
                ],
            },
            {
                "id": "demo-arch",
                "assets": [
                    {
                        "platform": "win-x64",
                        "url": "https://example.test/",
                        "link_kind": "landing_page",
                        "fallback": True,
                    }
                ],
            },
            {
                "id": "demo-winget",
                "_stale": True,
                "_stale_reason": "WinGet installer manifest is missing or ambiguous",
                "assets": [
                    {
                        "platform": "win-x64",
                        "url": "https://example.test/",
                        "link_kind": "landing_page",
                        "fallback": True,
                    }
                ],
            },
            {
                "id": "demo-none",
                "assets": [
                    {
                        "platform": "win-x64",
                        "url": "https://dl.example.test/setup.exe",
                        "link_kind": None,
                    }
                ],
            },
        ]
    }
    link_state = {
        "assets": {
            "demo-cdn:win-x64": {
                "history": [
                    {
                        "status": "unverified",
                        "reason": "redirect host needs review",
                        "url": "https://example.test/setup.exe",
                        "final_url": "https://cdn.example.net/setup.exe",
                    }
                ]
            },
            "demo-arch:win-x64": {
                "history": [
                    {
                        "status": "failed",
                        "reason": "download architecture conflicts with configured platform",
                        "url": "https://example.test/setup_x86.exe",
                    }
                ]
            },
        }
    }

    monkeypatch.setattr(
        diagnose_drift,
        "get_json",
        lambda *_, **__: {
            "tag_name": "v3.1.0",
            "assets": [
                {"name": "demo-3.1.0-linux-x86_64.AppImage"},
                {"name": "demo-3.1.0-win-x64.exe"},
            ],
        },
    )

    report = diagnose_drift.diagnose(config, latest, link_state, suggest_github=True)
    assert report["summary"] == {
        "github_pattern_drift": 1,
        "redirect_host_review": 1,
        "arch_mismatch": 1,
        "winget_manifest_issue": 1,
        "missing_link_kind": 1,
        "other_fallback": 0,
    }
    gh_item = report["findings"]["github_pattern_drift"][0]
    assert gh_item["suggested_patterns"] == ["demo-*-linux-x86_64.AppImage"]
    assert (
        report["findings"]["redirect_host_review"][0]["final_host"] == "cdn.example.net"
    )

    md = diagnose_drift.format_markdown(report)
    assert "规则漂移与降级诊断报告" in md
    assert "demo-*-linux-x86_64.AppImage" in md
    assert "cdn.example.net" in md
    assert "demo-winget" in md
    assert "demo-none" in md


def test_validate_links_history_preserves_final_url_for_drift_diagnosis(
    tmp_path, monkeypatch
):
    """validate_links 写入 link-state.json 的 history 必须保留跨站 final_url，供 diagnose_drift 提取 final_host。"""
    import json
    from scripts import validate_links

    data_file = tmp_path / "latest.json"
    packages_file = tmp_path / "packages.yaml"
    health_file = tmp_path / "link-health.json"
    baseline_file = tmp_path / "coverage.json"

    data_file.write_text(
        json.dumps(
            {
                "schema_version": 2,
                "generated_at": "2026-10-01T00:00:00+00:00",
                "packages": [
                    {
                        "id": "demo-cdn",
                        "name": "Demo CDN",
                        "category": "Tools",
                        "homepage": "https://example.test/",
                        "version": "1.0.0",
                        "version_kind": "release_version",
                        "version_source": "test",
                        "source": "test",
                        "fetched_at": "2026-10-01T00:00:00+00:00",
                        "assets": [
                            {
                                "platform": "win-x64",
                                "url": "https://example.test/download/demo-x64.exe",
                                "link_kind": "direct",
                            }
                        ],
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    packages_file.write_text(
        """
packages:
  - id: demo-cdn
    name: Demo CDN
    category: Tools
    homepage: https://example.test/
    fetcher: download_page
    args:
      platforms:
        - { platform: win-x64, download_url: https://example.test/ }
""",
        encoding="utf-8",
    )
    baseline_file.write_text(json.dumps({"required": []}), encoding="utf-8")

    def fake_verify(asset, config, *, now=None):
        if asset["url"] == "https://example.test/":
            return {
                "status": "verified",
                "checked_at": "2026-10-01T00:00:00+00:00",
                "url": asset["url"],
                "final_url": asset["url"],
                "valid_until": "2099-01-01T00:00:00+00:00",
            }
        return {
            "status": "unverified",
            "checked_at": "2026-10-01T00:00:00+00:00",
            "url": asset["url"],
            "final_url": "https://dl.cdn-mirror.example.net/demo-x64.exe",
            "reason": "redirect host needs review",
        }

    monkeypatch.setattr(validate_links, "DATA_FILE", data_file)
    monkeypatch.setattr(
        "scripts.config_loader.PACKAGES_DIR", tmp_path / "no_packages_dir"
    )
    monkeypatch.setattr("scripts.config_loader.PACKAGES_FILE", packages_file)
    monkeypatch.setattr(validate_links, "LINK_HEALTH_FILE", health_file)
    monkeypatch.setattr(validate_links, "load_baseline", lambda: {"required": []})
    monkeypatch.setattr(validate_links, "verify_link", fake_verify)

    validate_links.validate_and_fix(isolate_failures=True)

    latest = json.loads(data_file.read_text(encoding="utf-8"))
    state = json.loads(
        data_file.with_name("link-state.json").read_text(encoding="utf-8")
    )
    cfg = {"packages": [{"id": "demo-cdn", "fetcher": "download_page", "args": {}}]}
    report = diagnose_drift.diagnose(cfg, latest, state)
    assert report["summary"]["redirect_host_review"] == 1
    assert (
        report["findings"]["redirect_host_review"][0]["final_host"]
        == "dl.cdn-mirror.example.net"
    )
