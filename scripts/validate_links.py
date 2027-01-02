"""发布前验证并修复下载入口，保存按资产的检查状态与有界历史。"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app_core.downloads import asset_available, parse_time
from scripts.catalog import coverage_report, expected_platforms, load_baseline
from scripts.config_loader import load_packages_config
from scripts.fetchers import FETCHERS
from scripts.link_utils import is_direct_link
from scripts.link_verifier import verify_link
from scripts.net import set_max_connections_per_host

for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        try:
            _stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass

REPO_ROOT = Path(__file__).resolve().parents[1]
DATA_FILE = REPO_ROOT / "data/latest.json"
LINK_HEALTH_FILE = REPO_ROOT / "data/link-health.json"
MAX_WORKERS = 8
MAX_CONNECTIONS_PER_HOST = 8
VERIFICATION_POLICY_VERSION = 3
# 命中上游维护页时沿用旧验证结果，并把下次重试提前到这个间隔，避免上游
# 恢复后仍按 2~24 小时的退避干等。
MAINTENANCE_RETRY_MINUTES = 30


def _write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(
        json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    os.replace(temporary, path)


def _refetch_package(config: dict) -> dict | None:
    fetcher = FETCHERS.get(config.get("fetcher", ""))
    if not fetcher:
        return None
    try:
        result = fetcher(config.get("args", {}) or {}).to_dict()
        result["id"] = config["id"]
        for key in ("name", "category", "homepage", "editions", "desc_cn", "desc_en"):
            if key in config:
                result[key] = config[key]
        result["last_success_at"] = result["fetched_at"]
        return result
    except Exception as exc:
        print(f"Refetch {config['id']}: {type(exc).__name__}", file=sys.stderr)
        return None


def _fix_by_refetch(config: dict[str, Any], asset: dict[str, Any]) -> str | None:
    result = _refetch_package(config)
    if result:
        return next(
            (
                a["url"]
                for a in result["assets"]
                if a["platform"] == asset.get("platform")
            ),
            None,
        )
    return None


def _recover_verification(
    old: dict[str, Any],
    asset: dict[str, Any],
    fingerprint: str,
    now: datetime,
) -> dict[str, Any] | None:
    """只恢复同地址、同规则且仍有效的完整证据，不从成功时间推算验证结果。"""
    if fingerprint in old.get("invalidated", []):
        return None
    candidates = [
        old.get("verification", {}) if old.get("fingerprint") == fingerprint else {},
        old.get("successes", {}).get(fingerprint, {}),
        asset.get("verification") or {},
    ]
    for proof in candidates:
        if (
            proof.get("fingerprint") == fingerprint
            and proof.get("url") == asset["url"]
            and asset_available({**asset, "verification": proof}, now)
        ):
            return {
                k: v
                for k, v in proof.items()
                if not k.startswith("last_attempt_") and k not in {"cached", "deferred"}
            }
    return None


def _config_fingerprint(config: dict, asset: dict) -> str:
    payload = {
        "policy_version": VERIFICATION_POLICY_VERSION,
        "config": config,
        "platform": asset["platform"],
        "url": asset["url"],
        "kind": asset.get("link_kind"),
    }
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()


def validate_and_fix(
    *,
    force: bool = False,
    budget: int = 2000,
    gate: bool = False,
    isolate_failures: bool = False,
    max_unavailable_ratio: float = 0.25,
    allow_unverified_required: set[str] | None = None,
    exception_reason: str = "",
) -> int:
    if not 0.0 <= max_unavailable_ratio <= 1.0:
        raise ValueError("max_unavailable_ratio must be between 0 and 1")
    data = json.loads(DATA_FILE.read_text(encoding="utf-8"))
    entries = load_packages_config()["packages"]
    configs = {p["id"]: p for p in entries}
    baseline = load_baseline()
    important = {p["id"] for p in baseline["required"]}
    allowed = allow_unverified_required or set()
    if allowed and (not gate or not exception_reason.strip()):
        raise ValueError("publication exceptions require --gate and a reason")
    if allowed - important:
        raise ValueError("publication exceptions must name required software")
    state_file = DATA_FILE.with_name("link-state.json")
    try:
        state = json.loads(state_file.read_text(encoding="utf-8"))
    except FileNotFoundError:
        state = {"schema_version": 1, "assets": {}}
    now = datetime.now(timezone.utc)
    report = {
        "schema_version": 2,
        "generated_at": now.isoformat(timespec="seconds"),
        "stats": {
            k: 0
            for k in (
                "total",
                "direct",
                "landing_page",
                "ok",
                "fixed",
                "fallback",
                "failed",
                "restricted",
                "transient",
                "unverified",
                "cached",
                "deferred",
            )
        },
        "links": [],
    }
    remaining = budget
    active_keys = set()
    prefetched = {}

    def check(asset: dict, config: dict) -> dict:
        nonlocal remaining
        key = f"{config['id']}:{asset['platform']}"
        active_keys.add(key)
        old = state["assets"].get(key, {})
        fingerprint = _config_fingerprint(config, asset)
        cached = old.get("verification", {})
        next_check = parse_time(old.get("next_check_at"))
        candidate = {**asset, "verification": cached}
        if (
            not force
            and old.get("fingerprint") == fingerprint
            and next_check
            and next_check > now
            and not (
                gate
                and config["id"] in important
                and cached.get("status") != "verified"
            )
        ):
            if cached.get("status") != "verified" or asset_available(candidate, now):
                return {**cached, "cached": True}
        if fingerprint in prefetched:
            verification = prefetched.pop(fingerprint)
        else:
            if remaining <= 0:
                if old.get("fingerprint") == fingerprint and asset_available(
                    candidate, now
                ):
                    return {**cached, "deferred": True}
                return {
                    "status": "unverified",
                    "reason": "check budget exhausted",
                    "deferred": True,
                }
            remaining -= 1
            verification = verify_link(asset, config, now=now)
        attempt = {**verification, "url": asset["url"], "fingerprint": fingerprint}
        # 失败次数按"本轮真实尝试结果"计，降级不改变退避语义。
        failures = 0 if attempt["status"] == "verified" else old.get("failures", 0) + 1
        # 短暂故障降级（沿用旧结果，不延长有效期、不算成功）：
        # 1) 网络异常/超时（已有行为，重试间隔仍按 failures 退避）；
        # 2) 上游整站维护页（transient）——既不是死链也不是反爬，硬判失败会让
        #    整条发布流水线卡到上游恢复为止，因此额外把重试提前；
        # 3) 落地页被反爬/限流（restricted）——页面内容根本没有被评估，入口本
        #    身未必变化；直链 403 无法区分“检查者被挡”与“确实需要访问权限”，
        #    维持原判，长期反爬走 coverage.json 的 exemptions。
        transient = attempt["status"] in {"unverified", "transient"} and (
            attempt["status"] == "transient"
            or attempt.get("reason", "").startswith("network check failed:")
        )
        blocked_landing = attempt["status"] == "restricted" and not is_direct_link(
            asset["url"], asset.get("link_kind")
        )
        carry_over = _recover_verification(old, asset, fingerprint, now)
        if (transient or blocked_landing) and carry_over:
            verification = {
                **carry_over,
                "last_attempt_at": now.isoformat(timespec="seconds"),
                "last_attempt_status": attempt["status"],
                "last_attempt_reason": attempt.get("reason"),
            }
            retry_at = (
                now + timedelta(minutes=MAINTENANCE_RETRY_MINUTES)
                if attempt["status"] == "transient"
                else None
            )
        else:
            verification = attempt
            retry_at = None
        hours = (
            6
            if config["id"] in important
            else {"long_tail": 72, "standard": 24, "critical": 6}.get(
                config.get("priority"), 24
            )
        )
        if failures:
            hours = min(6 if config["id"] in important else 24, 2 ** min(failures, 4))
        next_at = now + timedelta(hours=hours)
        if retry_at and retry_at < next_at:
            next_at = retry_at
        expiry = parse_time(verification.get("valid_until"))
        if expiry:
            next_at = min(next_at, expiry)
        history_entry: dict[str, Any] = {
            "at": now.isoformat(timespec="seconds"),
            "url": asset["url"],
            "status": attempt["status"],
            "reason": attempt.get("reason"),
        }
        attempt_final = attempt.get("final_url")
        if (
            isinstance(attempt_final, str)
            and attempt_final
            and attempt_final != asset["url"]
        ):
            history_entry["final_url"] = attempt_final
        history = old.get("history", [])[-9:] + [history_entry]
        successes = dict(old.get("successes", {}))
        invalidated = list(old.get("invalidated", []))
        if carry_over:
            successes[fingerprint] = carry_over
        if attempt["status"] == "verified":
            successes[fingerprint] = attempt
            invalidated = [fp for fp in invalidated if fp != fingerprint]
        elif attempt["status"] == "failed":
            successes.pop(fingerprint, None)
            if fingerprint not in invalidated:
                invalidated.append(fingerprint)
        successes = {
            fp: proof
            for fp, proof in successes.items()
            if asset_available({"url": proof["url"], "verification": proof}, now)
        }
        state["assets"][key] = {
            "fingerprint": fingerprint,
            "verification": verification,
            "failures": failures,
            "next_check_at": next_at.isoformat(timespec="seconds"),
            "last_success_at": verification["checked_at"]
            if verification["status"] == "verified"
            else old.get("last_success_at"),
            "history": history,
            "successes": dict(list(successes.items())[-10:]),
            "invalidated": invalidated[-10:],
        }
        return verification

    packages = {p["id"]: p for p in data["packages"]}
    # 批量并行只做首次网络检查；状态更新和修复保持顺序，避免同一软件元数据竞争。
    due = []
    for package in sorted(
        data["packages"],
        key=lambda p: (
            p["id"] not in important,
            state["assets"]
            .get(f"{p['id']}:{(p.get('assets') or [{}])[0].get('platform', '')}", {})
            .get("next_check_at", ""),
            p["id"],
        ),
    ):
        config = configs.get(package["id"])
        if not config:
            continue
        present = {a["platform"] for a in package.get("assets", [])}
        for platform in expected_platforms(config):
            if platform not in present and config.get("homepage"):
                package.setdefault("assets", []).append(
                    {
                        "platform": platform,
                        "url": config["homepage"],
                        "link_kind": "landing_page",
                        "fallback": True,
                    }
                )
        for asset in package.get("assets", []):
            key = f"{config['id']}:{asset['platform']}"
            old = state["assets"].get(key, {})
            next_at = parse_time(old.get("next_check_at"))
            if (
                not force
                and old.get("fingerprint") == _config_fingerprint(config, asset)
                and next_at
                and next_at > now
                and not (
                    gate
                    and config["id"] in important
                    and old.get("verification", {}).get("status") != "verified"
                )
                and (
                    old.get("verification", {}).get("status") != "verified"
                    or asset_available(
                        {**asset, "verification": old.get("verification")}, now
                    )
                )
            ):
                continue
            due.append((asset, config))
    # 检查结果仅为本轮预取；check() 仍负责预算、历史和缓存。
    prefetch = due[:budget]
    set_max_connections_per_host(MAX_CONNECTIONS_PER_HOST)
    with ThreadPoolExecutor(max_workers=MAX_WORKERS) as pool:
        results = list(
            pool.map(lambda item: verify_link(item[0], item[1], now=now), prefetch)
        )
    prefetched.update(
        {_config_fingerprint(c, a): r for (a, c), r in zip(prefetch, results)}
    )
    remaining -= len(prefetch)
    for pid in sorted(packages, key=lambda value: value not in important):
        package = packages[pid]
        config = configs.get(pid)
        if not config:
            continue
        checked = [(a, check(a, config)) for a in package.get("assets", [])]
        broken = any(
            v["status"] != "verified" and not v.get("deferred") and not v.get("cached")
            for _, v in checked
        )
        repaired = False
        if (
            broken
            and config["fetcher"] not in {"download_page", "windows11_fido"}
            and remaining > 0
        ):
            fresh = _refetch_package(config)
            if fresh:
                fresh_checked = [(a, check(a, config)) for a in fresh["assets"]]
                # 完整包一起替换；缺失/失败的平台继续用旧包降级，不能混入不同版本的直链。
                expected = set(expected_platforms(config))
                if expected <= {
                    a["platform"] for a, v in fresh_checked if v["status"] == "verified"
                }:
                    packages[pid] = package = fresh
                    checked = fresh_checked
                    repaired = True
        for asset, verification in checked:
            fallback = False
            if (
                verification["status"] != "verified"
                and not verification.get("deferred")
                and config.get("homepage")
                and asset["url"] != config["homepage"]
            ):
                page = {
                    "platform": asset["platform"],
                    "url": config["homepage"],
                    "link_kind": "landing_page",
                    "fallback": True,
                }
                page_verification = check(page, config)
                if page_verification["status"] != "verified":
                    print(
                        f"Fallback {pid}:{asset['platform']}: "
                        f"{page_verification.get('reason', page_verification['status'])}",
                        file=sys.stderr,
                    )
                if page_verification["status"] == "verified":
                    asset.clear()
                    asset.update(page)
                    verification = page_verification
                    fallback = True
            asset["verification"] = {
                k: v for k, v in verification.items() if k not in {"cached", "deferred"}
            }
            direct = is_direct_link(asset["url"], asset.get("link_kind"))
            kind = "direct" if direct else "landing_page"
            report["stats"]["total"] += 1
            report["stats"][kind] += 1
            if verification.get("deferred"):
                status = "deferred"
            elif verification.get("cached"):
                status = "cached"
            elif verification["status"] == "verified":
                status = "fallback" if fallback else "fixed" if repaired else "ok"
            else:
                status = verification["status"]
            report["stats"][status] += 1
            report["links"].append(
                {
                    **asset["verification"],
                    "verification_status": verification["status"],
                    "id": pid,
                    "platform": asset["platform"],
                    "kind": kind,
                    "status": status,
                    "url": asset["url"],
                }
            )
    data["packages"] = [packages[p["id"]] for p in data["packages"]]
    data["release_id"] = hashlib.sha256(
        json.dumps(data["packages"], sort_keys=True).encode()
    ).hexdigest()[:20]
    data["checked_at"] = now.isoformat(timespec="seconds")
    coverage = coverage_report(entries, data, baseline, now=now)
    coverage["strict_gate_errors"] = list(coverage["gate_errors"])
    exceptions = []
    for problem in coverage["problems"]:
        if problem["id"] in allowed and all(
            issue.startswith("unverified_or_unavailable:")
            for issue in problem["issues"]
        ):
            coverage["gate_errors"].remove(problem["id"])
            exceptions.append(
                {
                    "id": problem["id"],
                    "reason": exception_reason.strip(),
                    "approved_by": os.environ.get("GITHUB_ACTOR", "local operator"),
                    "at": data["checked_at"],
                }
            )
    coverage["publication_exceptions"] = exceptions
    isolated_issues: list[str] = []
    if gate and isolate_failures and coverage["gate_errors"]:
        problem_by_id = {p["id"]: p for p in coverage["problems"]}
        total_assets = coverage["verified_assets"] + coverage["unavailable_assets"]
        unavailable_ratio = (
            coverage["unavailable_assets"] / total_assets if total_assets else 1.0
        )
        global_failure = (
            not data["packages"]
            or bool(coverage["obsolete_ids"])
            or unavailable_ratio > max_unavailable_ratio
        )
        if not global_failure:
            remaining_errors: list[str] = []
            for pid in coverage["gate_errors"]:
                issues = problem_by_id.get(pid, {}).get("issues", [])
                if "missing_catalog" in issues or "missing_data" in issues:
                    remaining_errors.append(pid)
                else:
                    isolated_issues.append(pid)
            coverage["gate_errors"] = remaining_errors
    coverage["isolated_required_issues"] = isolated_issues
    if not coverage["gate_errors"]:
        data["verified_at"] = data["checked_at"]
    else:
        data.pop("verified_at", None)
    data["quality"] = {
        key: coverage[key]
        for key in (
            "required_total",
            "required_covered",
            "verified_assets",
            "unavailable_assets",
            "stale_packages",
            "publication_exceptions",
            "isolated_required_issues",
        )
    }
    failed = [p for p in data["packages"] if p.get("_stale")]
    data["stats"] = {
        "total": len(configs),
        "success": len(data["packages"]) - len(failed),
        "failed": len(failed),
        "failed_ids": [p["id"] for p in failed],
        "failures": [
            {"id": p["id"], "error": p.get("_stale_reason", "metadata stale")}
            for p in failed
        ],
    }
    report["gate_errors"] = coverage["gate_errors"]
    report["strict_gate_errors"] = coverage["strict_gate_errors"]
    report["isolated_required_issues"] = isolated_issues
    report["publication_exceptions"] = exceptions
    report["required_exemptions"] = coverage["required_exemptions"]
    report["coverage"] = data["quality"]
    report["stale_packages"] = data["stats"]["failures"]
    state["assets"] = {k: v for k, v in state["assets"].items() if k in active_keys}
    _write_json(DATA_FILE, data)
    _write_json(state_file, state)
    _write_json(LINK_HEALTH_FILE, report)
    _write_json(DATA_FILE.with_name("coverage-report.json"), coverage)
    print(json.dumps(report["stats"], ensure_ascii=True))
    if gate:
        return int(bool(coverage["gate_errors"]))
    return int(
        any(
            a["verification"]["status"] != "verified"
            for p in data["packages"]
            for a in p.get("assets", [])
            if p["id"] in configs
        )
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--force", action="store_true", help="Ignore the incremental check schedule"
    )
    parser.add_argument(
        "--budget",
        type=int,
        default=2000,
        help="Maximum HTTP verification operations per run",
    )
    parser.add_argument(
        "--gate",
        action="store_true",
        help="Block publication on missing required software/entrypoints",
    )
    parser.add_argument(
        "--isolate-failures",
        action="store_true",
        help="Isolate per-package failures instead of blocking the entire snapshot",
    )
    parser.add_argument(
        "--max-unavailable-ratio",
        type=float,
        default=0.25,
        help="Global outage safeguard ratio when --isolate-failures is enabled",
    )
    parser.add_argument(
        "--allow-unverified-required",
        default="",
        metavar="ID[,ID...]",
        help="Explicit per-run exception; entry stays present and unavailable",
    )
    parser.add_argument("--exception-reason", default="", help="Human approval reason")
    args = parser.parse_args(argv)
    if args.budget < 1:
        parser.error("budget must be positive")
    try:
        return validate_and_fix(
            force=args.force,
            budget=args.budget,
            gate=args.gate,
            isolate_failures=args.isolate_failures,
            max_unavailable_ratio=args.max_unavailable_ratio,
            allow_unverified_required={
                p.strip()
                for p in args.allow_unverified_required.split(",")
                if p.strip()
            },
            exception_reason=args.exception_reason,
        )
    except ValueError as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    sys.exit(main())
