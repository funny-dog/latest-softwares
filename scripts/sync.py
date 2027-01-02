"""主同步入口。

读 packages/ 配置 → 派发到 fetcher → 汇总写入 data/latest.json。

设计原则：
  - 单个 fetcher 失败不中断流程（其它软件继续）
  - 失败的软件复用上一次 latest.json 中的旧数据，README 中由 _stale 字段标记
  - 退出码：全部失败时为 1，部分失败为 0（CI 仍认为成功，但可在日志看到 ✗）

运行方式：
  python -m scripts.sync         # 推荐（包导入）
  或在仓库根目录：
  python scripts/sync.py
"""

from __future__ import annotations

import json
import sys
import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import yaml

# Windows runner 默认用 cp1252，输出 ✓/✗/中文会 UnicodeEncodeError 进而崩掉整个脚本。
# 在最早机会重置 stdout/stderr 为 UTF-8，保证后续所有 print 安全。
for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        try:
            _stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass

# 兼容两种运行方式：作为模块（python -m scripts.sync）或作为脚本（python scripts/sync.py）
if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from scripts.fetchers import FETCHERS, FetchResult
    from scripts.validate_config import validate_config
    from scripts.editions import filter_by_edition, VALID_EDITIONS
    from scripts.catalog import fallback_record, load_baseline
    from scripts.schedule import next_sync, sync_due
else:
    from .fetchers import FETCHERS, FetchResult
    from .validate_config import validate_config
    from .editions import filter_by_edition, VALID_EDITIONS
    from .catalog import fallback_record, load_baseline
    from .schedule import next_sync, sync_due


REPO_ROOT = Path(__file__).resolve().parents[1]
PACKAGES_FILE = REPO_ROOT / "packages.yaml"
PACKAGES_DIR = REPO_ROOT / "packages"
DATA_FILE = REPO_ROOT / "data" / "latest.json"
MAX_WORKERS = 10  # API 请求 I/O 密集型，10-15 线程可获得最佳吞吐


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _display_path(path: Path) -> str:
    try:
        return str(path.relative_to(REPO_ROOT))
    except ValueError:
        return str(path)


def _parse_id_filter(values: list[str] | None) -> set[str]:
    """Parse comma-separated/repeated package id filter flags."""
    ids: set[str] = set()
    for value in values or []:
        ids.update(item.strip() for item in value.split(",") if item.strip())
    return ids


def _normalize_version_semantics(entry: dict[str, Any]) -> dict[str, Any]:
    """Backfill version semantics for freshly fetched or stale legacy entries."""
    entry.setdefault("version_kind", "release_version")
    entry.setdefault(
        "version_source",
        entry.get("source") or "previous latest.json entry",
    )
    return entry


_YAML_LOADER = getattr(yaml, "CSafeLoader", yaml.SafeLoader)


def _load_packages_dir(packages_dir: Path) -> dict[str, Any]:
    """从 packages/ 目录加载并合并所有 yaml 文件"""
    all_packages: list[dict[str, Any]] = []
    for yaml_file in sorted(packages_dir.glob("*.yaml")):
        if yaml_file.name.startswith("_"):
            continue
        with open(yaml_file, "r", encoding="utf-8") as f:
            data = yaml.load(f, Loader=_YAML_LOADER)
        all_packages.extend(data.get("packages", []))
    return {"packages": all_packages}


def load_packages_config() -> dict[str, Any]:
    """加载软件包配置，支持目录或单文件"""
    if PACKAGES_DIR.is_dir():
        return _load_packages_dir(PACKAGES_DIR)
    else:
        result: dict[str, Any] = yaml.load(
            PACKAGES_FILE.read_text(encoding="utf-8"),
            Loader=_YAML_LOADER,
        )
        return result


def _filter_entries(
    entries: list[dict[str, Any]],
    *,
    only: set[str],
    skip: set[str],
) -> list[dict[str, Any]]:
    configured = {entry["id"] for entry in entries}
    unknown = sorted((only | skip) - configured)
    if unknown:
        raise ValueError(f"过滤条件包含未知软件 id: {', '.join(unknown)}")
    filtered = entries
    if only:
        filtered = [entry for entry in filtered if entry["id"] in only]
    if skip:
        filtered = [entry for entry in filtered if entry["id"] not in skip]
    return filtered


def load_previous() -> dict[str, dict[str, Any]]:
    """读上一次的 latest.json，返回 id -> entry 的映射。"""
    if not DATA_FILE.exists():
        return {}
    try:
        data = json.loads(DATA_FILE.read_text(encoding="utf-8"))
        return {entry["id"]: entry for entry in data.get("packages", [])}
    except Exception as e:
        print(f"⚠ 无法读取旧数据 {DATA_FILE}: {e}", file=sys.stderr)
        return {}


def _stale_from_previous(previous_entry: dict[str, Any], reason: str) -> dict[str, Any]:
    stale = dict(previous_entry)
    stale["_stale"] = True
    stale["_stale_reason"] = reason
    stale["last_success_at"] = previous_entry.get(
        "last_success_at"
    ) or previous_entry.get("fetched_at")
    return _normalize_version_semantics(stale)


def _apply_config_metadata(
    result: dict[str, Any], entry: dict[str, Any]
) -> dict[str, Any]:
    """Apply package metadata that comes from packages.yaml, not the fetcher."""
    result["name"] = entry.get("name", result.get("name"))
    result["category"] = entry.get("category", result.get("category"))
    result["homepage"] = entry.get("homepage", result.get("homepage"))
    if "editions" in entry:
        result["editions"] = entry["editions"]
    else:
        result.pop("editions", None)
    # 传递双语描述（可选字段）
    for desc_key in ("desc_cn", "desc_en"):
        if desc_key in entry:
            result[desc_key] = entry[desc_key]
    return result


LOG_FILE = REPO_ROOT / "data" / "sync_errors.jsonl"


def _write_sync_log(eid: str, fetcher: str, status: str, error: str | None) -> None:
    """追加同步结果到 JSONL 日志文件"""
    log_entry = {
        "id": eid,
        "fetcher": fetcher,
        "status": status,
        "error": error,
        "timestamp": _utc_now_iso(),
    }
    LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
    with open(LOG_FILE, "a", encoding="utf-8") as f:
        f.write(json.dumps(log_entry, ensure_ascii=False) + "\n")


def _sync_one(
    entry: dict[str, Any],
    previous: dict[str, dict[str, Any]],
    due_only: bool = False,
) -> tuple[str, dict[str, Any] | None, bool, tuple[str, str] | None]:
    """运行单个 fetcher，返回 (index, result_dict, ok, error_info)。

    此函数由 ThreadPoolExecutor 并发调用，只读 previous，无副作用。
    """
    eid = entry["id"]
    fetcher_name = entry["fetcher"]
    fetcher = FETCHERS.get(fetcher_name)
    prior = previous.get(eid, {})
    if due_only and prior and not sync_due(prior, entry):
        cached = _apply_config_metadata(dict(prior), entry)
        cached_stale = bool(cached.get("_stale"))
        _write_sync_log(
            eid,
            fetcher_name,
            "cached_fail" if cached_stale else "cached",
            cached.get("_stale_reason"),
        )
        return (
            eid,
            cached,
            not cached_stale,
            (eid, cached.get("_stale_reason", "previous fetch failed"))
            if cached_stale
            else None,
        )

    if fetcher is None:
        msg = f"未知 fetcher: {fetcher_name}"
        print(f"✗ {eid}: {msg}", file=sys.stderr)
        _write_sync_log(eid, fetcher_name, "fail", msg)
        if eid in previous:
            stale = _stale_from_previous(previous[eid], msg)
            _apply_config_metadata(stale, entry)
            return (eid, stale, False, (eid, msg))
        return (eid, None, False, (eid, msg))

    try:
        res: FetchResult = fetcher(entry.get("args", {}))
        res.id = eid
        res.name = entry.get("name", res.name)
        res.category = entry.get("category", res.category)
        res.homepage = entry.get("homepage", res.homepage)
        result = res.to_dict()
        _normalize_version_semantics(result)
        result["last_success_at"] = result.get("fetched_at")
        result["_sync"] = next_sync(entry)
        # Keep packages.yaml-owned metadata authoritative even when fetchers
        # return their own default labels.
        _apply_config_metadata(result, entry)
        print(f"✓ {eid}: {res.version} ({len(res.assets)} 个平台)")
        _write_sync_log(eid, fetcher_name, "ok", None)
        return (eid, result, True, None)
    except Exception as e:
        msg = str(e)
        print(f"✗ {eid}: {msg}", file=sys.stderr)
        _write_sync_log(eid, fetcher_name, "fail", msg)
        if eid in previous:
            stale = _stale_from_previous(previous[eid], msg)
            stale["_sync"] = next_sync(
                entry, int(prior.get("_sync", {}).get("failures", 0)) + 1
            )
            _apply_config_metadata(stale, entry)
            print(
                f"  ↳ 复用上次数据（{previous[eid].get('version')}）", file=sys.stderr
            )
            return (eid, stale, False, (eid, msg))
        fallback = fallback_record(entry, msg)
        if fallback is not None:
            fallback["_sync"] = next_sync(entry, 1)
        return (eid, fallback, False, (eid, msg))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--due", action="store_true", help="只请求已到期的软件，其余保留上一轮记录"
    )
    parser.add_argument(
        "--only",
        action="append",
        metavar="ID[,ID...]",
        help="只同步指定软件 id，可逗号分隔或重复传入。",
    )
    parser.add_argument(
        "--skip",
        action="append",
        metavar="ID[,ID...]",
        help="跳过指定软件 id，可逗号分隔或重复传入。",
    )
    parser.add_argument(
        "--edition",
        choices=sorted(VALID_EDITIONS),
        default=None,
        help="只同步指定版本的软件（cn=国内版，intl=国际版）。",
    )
    args = parser.parse_args([] if argv is None else argv)

    cfg = load_packages_config()
    errors = validate_config(cfg)
    if errors:
        print("配置校验失败：", file=sys.stderr)
        for error in errors:
            print(f"- {error}", file=sys.stderr)
        return 1

    entries = cfg.get("packages", [])
    important = {p["id"] for p in load_baseline()["required"]}
    for entry in entries:
        entry.setdefault(
            "priority", "critical" if entry["id"] in important else "standard"
        )
    try:
        entries = _filter_entries(
            entries,
            only=_parse_id_filter(args.only),
            skip=_parse_id_filter(args.skip),
        )
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 1

    if not entries:
        print("过滤后没有任何软件需要同步", file=sys.stderr)
        return 1

    # edition 过滤（在 --only/--skip 之后）
    entries = filter_by_edition(entries, args.edition)
    if not entries:
        print(f"edition='{args.edition}' 过滤后没有任何软件需要同步", file=sys.stderr)
        return 1

    previous = load_previous()
    LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
    LOG_FILE.write_text("", encoding="utf-8")
    total = len(entries)
    success = 0
    failures: list[tuple[str, str]] = []

    # 保存 entries 的有序结果，按 index 重建（因为 as_completed 无序）
    result_map: dict[str, dict[str, Any]] = {}
    # entries 的位置 → id 的有序映射
    order: list[str] = [e["id"] for e in entries]

    with ThreadPoolExecutor(max_workers=MAX_WORKERS) as executor:
        futures = [
            executor.submit(_sync_one, entry, previous, args.due) for entry in entries
        ]
        for future in as_completed(futures):
            eid, result, ok, error_info = future.result()
            if result is not None:
                result_map[eid] = result
            if ok:
                success += 1
            elif error_info:
                failures.append(error_info)

    # 按 packages.yaml 顺序重建结果列表
    results = [result_map[eid] for eid in order if eid in result_map]

    # 写出
    DATA_FILE.parent.mkdir(parents=True, exist_ok=True)
    output = {
        "schema_version": 2,
        "generated_at": _utc_now_iso(),
        "packages": results,
        "stats": {
            "total": total,
            "success": success,
            "failed": len(failures),
            "failed_ids": [eid for eid, _ in failures],
            "failures": [
                {
                    "id": eid,
                    "error": msg,
                }
                for eid, msg in failures
            ],
        },
    }
    DATA_FILE.write_text(
        json.dumps(output, ensure_ascii=False, indent=2, sort_keys=False) + "\n",
        encoding="utf-8",
    )
    print(f"\n写入 {_display_path(DATA_FILE)}：成功 {success}/{total}")

    return 0 if success > 0 else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
