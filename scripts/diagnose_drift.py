"""CI 规则漂移诊断与修复建议助手。

扫描 data/latest.json、data/link-state.json 与 packages/*.yaml，自动归类：
  - GitHub Release asset pattern 漂移（支持 --suggest-github 在线推荐候选 pattern）
  - 重定向域名待审核（redirect host needs review，提取实际跳转域名）
  - 平台架构冲突（architecture conflicts）
  - WinGet 清单缺失/歧义
  - 缺失显式 link_kind 的资产
  - 陈旧条目（_stale）

可输出 JSON 报告或 Markdown 摘要（可直接写入 GITHUB_STEP_SUMMARY）。
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        try:
            _stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from scripts.config_loader import load_packages_config
    from scripts.net import get_json, github_headers
else:
    from .config_loader import load_packages_config
    from .net import get_json, github_headers

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_DATA = REPO_ROOT / "data" / "latest.json"
DEFAULT_STATE = REPO_ROOT / "data" / "link-state.json"

_PATTERN_WARN_RE = re.compile(
    r"^(?P<platform>[a-z0-9-]+):\s*没有匹配 asset pattern '(?P<pattern>[^']+)'"
)
_IGNORED_EXTS = (
    ".sha256",
    ".sha256sum",
    ".sha512",
    ".sig",
    ".asc",
    ".minisig",
    ".blockmap",
    ".zsync",
    ".txt",
    ".json",
    ".yml",
    ".yaml",
)
_OS_WORD_PATTERNS = {
    "win": re.compile(r"(?<![a-z])(?:windows|win64|win32|win)(?![a-z])"),
    "mac": re.compile(r"(?<![a-z])(?:macos|macosx|osx|darwin|mac)(?![a-z])"),
    "linux": re.compile(r"(?<![a-z])(?:linux|debian|ubuntu|fedora|centos)(?![a-z])"),
}
_OS_EXTS = {
    "win": (".exe", ".msi", ".msix"),
    "mac": (".dmg", ".pkg"),
    "linux": (".deb", ".rpm", ".appimage"),
}
_ARCH_PATTERNS = {
    "arm64": re.compile(r"(?<![a-z0-9])(?:arm64|aarch64)(?![a-z0-9])"),
    "x64": re.compile(r"(?:x86[_-]64|amd64|(?<![a-z0-9])(?:x64|win64)(?![a-z0-9]))"),
    "x86": re.compile(
        r"(?<![a-z0-9])(?:i[3-6]86|ia32|win32|x86(?![_-]64))(?![a-z0-9])"
    ),
    "universal": re.compile(r"(?<![a-z0-9])universal(?![a-z0-9])"),
}


def _matches_os(low: str, family: str) -> bool:
    pat = _OS_WORD_PATTERNS.get(family)
    exts = _OS_EXTS.get(family, ())
    return (pat is not None and pat.search(low) is not None) or low.endswith(exts)


def suggest_pattern_candidates(
    platform: str, asset_names: list[str], version: str = ""
) -> list[str]:
    """根据平台 OS/架构线索从 GitHub Release 资产名中推荐候选 pattern。"""
    parts = platform.split("-")
    family = parts[0]
    arch = parts[1] if len(parts) > 1 else ""
    other_families = [f for f in _OS_WORD_PATTERNS if f != family]
    arch_pat = _ARCH_PATTERNS.get(arch)
    other_arch_pats = [
        pat for k, pat in _ARCH_PATTERNS.items() if k != arch and k != "universal"
    ]

    scored: list[tuple[int, str]] = []
    for name in asset_names:
        low = name.lower()
        if low.endswith(_IGNORED_EXTS):
            continue
        if any(_matches_os(low, other) for other in other_families):
            continue
        score = 0
        if _matches_os(low, family):
            score += 3
        if arch_pat is not None and arch_pat.search(low) is not None:
            score += 3
        if arch and any(pat.search(low) is not None for pat in other_arch_pats):
            score -= 3
        if score >= 3:
            pattern = (
                name.replace(version, "*") if version and version in name else name
            )
            scored.append((score, pattern))

    scored.sort(key=lambda pair: (-pair[0], pair[1]))
    seen: list[str] = []
    for _, pat in scored:
        if pat not in seen:
            seen.append(pat)
    return seen[:3]


def _last_non_verified_event(state_entry: dict[str, Any]) -> dict[str, Any]:
    history = state_entry.get("history")
    if isinstance(history, list):
        for item in reversed(history):
            if isinstance(item, dict) and item.get("status") != "verified":
                return item
    verification = state_entry.get("verification")
    return verification if isinstance(verification, dict) else {}


def diagnose(
    config: dict[str, Any],
    latest_data: dict[str, Any],
    link_state: dict[str, Any] | None = None,
    *,
    suggest_github: bool = False,
) -> dict[str, Any]:
    """分析规则漂移并返回结构化诊断报告。"""
    cfg_map = {p["id"]: p for p in config.get("packages", [])}
    assets_state = link_state.get("assets", {}) if isinstance(link_state, dict) else {}

    categories: dict[str, list[dict[str, Any]]] = {
        "github_pattern_drift": [],
        "redirect_host_review": [],
        "arch_mismatch": [],
        "winget_manifest_issue": [],
        "missing_link_kind": [],
        "other_fallback": [],
    }
    gh_cache: dict[str, tuple[str, list[str]]] = {}

    for pkg in latest_data.get("packages", []):
        pid = pkg.get("id", "")
        cfg = cfg_map.get(pid, {})
        fetcher = cfg.get("fetcher", "")
        stale_reason = str(pkg.get("_stale_reason") or "")
        warn_patterns: dict[str, str] = {}
        for w in pkg.get("warnings") or []:
            m = _PATTERN_WARN_RE.match(str(w))
            if m:
                warn_patterns[m.group("platform")] = m.group("pattern")

        for asset in pkg.get("assets", []):
            plat = str(asset.get("platform") or "")
            if asset.get("link_kind") is None:
                categories["missing_link_kind"].append(
                    {
                        "id": pid,
                        "fetcher": fetcher,
                        "platform": plat,
                        "url": asset.get("url"),
                    }
                )

            if not asset.get("fallback"):
                continue

            st_entry = assets_state.get(f"{pid}:{plat}", {})
            last_err = _last_non_verified_event(st_entry)
            reason = str(last_err.get("reason") or "")
            err_url = str(last_err.get("url") or asset.get("url") or "")

            if plat in warn_patterns:
                item: dict[str, Any] = {
                    "id": pid,
                    "repo": (cfg.get("args") or {}).get("repo"),
                    "platform": plat,
                    "old_pattern": warn_patterns[plat],
                }
                if suggest_github and item["repo"]:
                    repo = str(item["repo"])
                    if repo not in gh_cache:
                        try:
                            rel = get_json(
                                f"https://api.github.com/repos/{repo}/releases/latest",
                                headers=github_headers(),
                                timeout=20,
                            )
                            tag = str(rel.get("tag_name") or "").lstrip("v")
                            names = [a["name"] for a in rel.get("assets", [])]
                            gh_cache[repo] = (tag, names)
                        except Exception as exc:
                            gh_cache[repo] = ("", [])
                            item["suggest_error"] = str(exc)
                    ver, names = gh_cache[repo]
                    if names:
                        item["suggested_patterns"] = suggest_pattern_candidates(
                            plat, names, version=ver
                        )
                categories["github_pattern_drift"].append(item)
            elif "redirect host needs review" in reason:
                final_url = str(last_err.get("final_url") or "")
                categories["redirect_host_review"].append(
                    {
                        "id": pid,
                        "fetcher": fetcher,
                        "platform": plat,
                        "url": err_url,
                        "final_host": urlsplit(final_url).hostname
                        if final_url
                        else None,
                    }
                )
            elif "architecture conflicts" in reason:
                categories["arch_mismatch"].append(
                    {
                        "id": pid,
                        "fetcher": fetcher,
                        "platform": plat,
                        "url": err_url,
                        "reason": reason,
                    }
                )
            elif "WinGet" in stale_reason:
                categories["winget_manifest_issue"].append(
                    {
                        "id": pid,
                        "platform": plat,
                        "reason": stale_reason,
                    }
                )
            else:
                categories["other_fallback"].append(
                    {
                        "id": pid,
                        "fetcher": fetcher,
                        "platform": plat,
                        "url": err_url,
                        "reason": reason or stale_reason or "unknown",
                    }
                )

    summary = {key: len(items) for key, items in categories.items()}
    return {
        "schema_version": 1,
        "summary": summary,
        "findings": categories,
    }


def format_markdown(report: dict[str, Any]) -> str:
    summary = report["summary"]
    findings = report["findings"]
    lines = [
        "## 规则漂移与降级诊断报告",
        "",
        "| 类别 | 数量 |",
        "|------|------|",
        f"| GitHub Pattern 漂移 | {summary['github_pattern_drift']} |",
        f"| 重定向域名待审核 (`allowed_hosts`) | {summary['redirect_host_review']} |",
        f"| 平台架构冲突 | {summary['arch_mismatch']} |",
        f"| WinGet 清单缺失/歧义 | {summary['winget_manifest_issue']} |",
        f"| 缺失 `link_kind` | {summary['missing_link_kind']} |",
        f"| 其他降级 | {summary['other_fallback']} |",
    ]
    if findings["github_pattern_drift"]:
        lines.extend(["", "### GitHub Pattern 漂移"])
        for item in findings["github_pattern_drift"]:
            sug = item.get("suggested_patterns")
            sug_text = f" → 建议: `{', '.join(sug)}`" if sug else ""
            lines.append(
                f"- `{item['id']}` ({item['platform']}): 旧规则 `{item['old_pattern']}`{sug_text}"
            )
    if findings["redirect_host_review"]:
        lines.extend(["", "### 重定向域名待审核"])
        for item in findings["redirect_host_review"]:
            host_text = (
                f" (跳转至 `{item['final_host']}`)" if item.get("final_host") else ""
            )
            lines.append(
                f"- `{item['id']}` ({item['platform']}): {item['url']}{host_text}"
            )
    if findings["arch_mismatch"]:
        lines.extend(["", "### 平台架构冲突"])
        for item in findings["arch_mismatch"]:
            lines.append(f"- `{item['id']}` ({item['platform']}): {item['url']}")
    if findings["missing_link_kind"]:
        lines.extend(["", "### 缺失 `link_kind`"])
        for item in findings["missing_link_kind"][:20]:
            lines.append(
                f"- `{item['id']}` ({item['platform']}, fetcher=`{item['fetcher']}`): {item['url']}"
            )
    if findings["winget_manifest_issue"]:
        lines.extend(["", "### WinGet 清单缺失/歧义"])
        for item in findings["winget_manifest_issue"][:20]:
            lines.append(f"- `{item['id']}` ({item['platform']}): {item['reason']}")
    if findings["other_fallback"]:
        lines.extend(["", "### 其他降级"])
        for item in findings["other_fallback"][:20]:
            lines.append(
                f"- `{item['id']}` ({item['platform']}, fetcher=`{item['fetcher']}`): {item['reason']}"
            )
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", type=Path, default=DEFAULT_DATA)
    parser.add_argument("--state", type=Path, default=DEFAULT_STATE)
    parser.add_argument("--suggest-github", action="store_true")
    parser.add_argument("--json-out", type=Path, default=None)
    parser.add_argument("--markdown", action="store_true")
    args = parser.parse_args(argv)

    config = load_packages_config()
    latest_data = json.loads(args.data.read_text(encoding="utf-8"))
    link_state = (
        json.loads(args.state.read_text(encoding="utf-8"))
        if args.state.exists()
        else None
    )
    report = diagnose(
        config,
        latest_data,
        link_state,
        suggest_github=args.suggest_github,
    )

    if args.json_out:
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        args.json_out.write_text(
            json.dumps(report, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )

    md = format_markdown(report)
    summary_file = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary_file:
        with open(summary_file, "a", encoding="utf-8") as fh:
            fh.write(md)

    if args.markdown:
        print(md)
    else:
        print(json.dumps(report["summary"], ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
