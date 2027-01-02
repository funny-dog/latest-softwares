"""通用声明式官方 JSON API 抓取器。

零脚本执行，仅通过受限的字段路径、过滤条件、自然版本排序与模板拼接，
统一对接官方发布 JSON API（如 HashiCorp Releases、Go、JetBrains、Python、
Tailscale、Plex 等），替代逐软件编写重复的专属 fetcher。
"""

from __future__ import annotations

import fnmatch
import re
from datetime import datetime, timezone
from pathlib import PurePosixPath
from typing import Any
from urllib.parse import urljoin, urlsplit

from app_core.downloads import is_http_url
from ..link_utils import LINK_KIND_DIRECT
from ..net import get_json, github_headers
from .base import VERSION_KIND_RELEASE, AssetInfo, FetchError, FetchResult

TIMEOUT = 30
VALID_SELECTORS = frozenset({"first", "last", "max_version"})
_SHA256_RE = re.compile(r"[0-9a-fA-F]{64}")


def _natural_version_key(version: str) -> tuple[tuple[int, int | str], ...]:
    return tuple(
        (1, int(part)) if part.isdigit() else (0, part.casefold())
        for part in re.split(r"(\d+)", version)
        if part
    )


def _get_path(data: Any, path: str | None) -> Any:
    """按点路径（支持字典键与非负数组下标）安全取值；'.' 或空路径返回自身。"""
    if path is None or path == "" or path == ".":
        return data
    current = data
    for segment in path.split("."):
        if isinstance(current, dict):
            if segment not in current:
                return None
            current = current[segment]
        elif isinstance(current, list) and segment.isdigit():
            idx = int(segment)
            if idx >= len(current):
                return None
            current = current[idx]
        else:
            return None
    return current


_VALID_FILTER_OPS = frozenset({"exists", "regex", "glob", "in"})


def _matches_rule(value: Any, rule: Any) -> bool:
    if isinstance(rule, dict):
        if not rule or any(op not in _VALID_FILTER_OPS for op in rule):
            return False
        if "exists" in rule:
            expected = bool(rule["exists"])
            present = value is not None and value != ""
            if present is not expected:
                return False
        if "regex" in rule:
            if value is None or re.search(str(rule["regex"]), str(value)) is None:
                return False
        if "glob" in rule:
            if value is None or not fnmatch.fnmatchcase(str(value), str(rule["glob"])):
                return False
        if "in" in rule:
            choices = rule["in"]
            if not isinstance(choices, list):
                return False
            if not any(
                isinstance(value, bool) == isinstance(c, bool) and value == c
                for c in choices
            ):
                return False
        return True
    if isinstance(value, bool) != isinstance(rule, bool):
        return False
    return value == rule


def _matches_filter(item: Any, filters: dict[str, Any] | None) -> bool:
    if not filters:
        return True
    if not isinstance(item, dict):
        return False
    return all(
        _matches_rule(_get_path(item, field_path), rule)
        for field_path, rule in filters.items()
    )


def _extract_version(
    raw: Any,
    *,
    version_regex: str | None = None,
    prefix_strip: str | None = None,
) -> str:
    if raw is None:
        return ""
    text = str(raw).strip()
    if not text:
        return ""
    if prefix_strip and text.startswith(prefix_strip):
        text = text[len(prefix_strip) :].strip()
    if version_regex:
        match = re.search(version_regex, text)
        if not match:
            return ""
        if "version" in match.re.groupindex:
            text = match.group("version")
        elif match.re.groups >= 1:
            text = match.group(1)
        else:
            text = match.group(0)
        text = text.strip()
    return text


def _parse_released_at(raw: Any) -> str | None:
    if raw is None or isinstance(raw, bool):
        return None
    if isinstance(raw, (int, float)) and raw > 0:
        seconds = raw / 1000.0 if raw > 1e11 else float(raw)
        return datetime.fromtimestamp(seconds, tz=timezone.utc).isoformat(
            timespec="seconds"
        )
    if isinstance(raw, str):
        text = raw.strip()
        if not text:
            return None
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
            return f"{text}T00:00:00+00:00"
        return text
    return None


def _select_item(
    payload: Any,
    *,
    items_path: str | None,
    item_filter: dict[str, Any] | None,
    item_select: str,
    version_path: str | None,
    version_regex: str | None,
    prefix_strip: str | None,
) -> Any:
    if items_path is None:
        return payload
    items = _get_path(payload, items_path)
    if not isinstance(items, list):
        raise FetchError(
            f"json_api: items_path {items_path!r} did not resolve to a list"
        )
    filtered = [item for item in items if _matches_filter(item, item_filter)]
    if not filtered:
        raise FetchError("json_api: no items matched item_filter")
    if item_select == "first":
        return filtered[0]
    if item_select == "last":
        return filtered[-1]
    if item_select == "max_version":
        candidates: list[tuple[tuple[tuple[int, int | str], ...], Any]] = []
        for item in filtered:
            raw_ver = _get_path(item, version_path) if version_path else item
            ver = _extract_version(
                raw_ver,
                version_regex=version_regex,
                prefix_strip=prefix_strip,
            )
            if ver:
                candidates.append((_natural_version_key(ver), item))
        if not candidates:
            raise FetchError(
                "json_api: item_select='max_version' found no parseable version"
            )
        return max(candidates, key=lambda pair: pair[0])[1]
    raise FetchError(f"json_api: unsupported item_select {item_select!r}")


def _template_vars(
    item: Any,
    *,
    version: str,
    matched_file: dict[str, Any] | None = None,
    value: Any = None,
) -> dict[str, Any]:
    ctx: dict[str, Any] = {}
    if isinstance(item, dict):
        for k, v in item.items():
            if isinstance(v, (str, int, float)) and not isinstance(v, bool):
                ctx[k] = v
    if isinstance(matched_file, dict):
        for k, v in matched_file.items():
            if isinstance(v, (str, int, float)) and not isinstance(v, bool):
                ctx[k] = v
    # 始终以已解析/裁剪后的 version 为准，避免 matched_file 中的原始 version 字段（如 "go1.27.5"）覆盖
    ctx["version"] = version
    if value is not None:
        ctx["value"] = value
    return ctx


def _format_template(template: str, ctx: dict[str, Any]) -> str:
    try:
        return template.format(**ctx)
    except (KeyError, ValueError, IndexError) as exc:
        raise FetchError(
            f"json_api: invalid or missing template placeholder: {exc}"
        ) from exc


def _clean_sha256(raw: Any) -> str | None:
    if isinstance(raw, str) and _SHA256_RE.fullmatch(raw.strip()):
        return raw.strip().lower()
    return None


def _clean_size(raw: Any) -> int | None:
    if isinstance(raw, int) and not isinstance(raw, bool) and raw >= 0:
        return raw
    if isinstance(raw, str) and raw.strip().isdigit():
        return int(raw.strip())
    return None


def _url_filename(url: str) -> str | None:
    name = PurePosixPath(urlsplit(url).path).name
    return name or None


def _extract_asset(
    spec: dict[str, Any],
    item: Any,
    *,
    api_url: str,
    version: str,
) -> AssetInfo:
    platform = spec["platform"]
    files_path = spec.get("files_path")
    url_path = spec.get("url_path")
    url_template = spec.get("url_template")

    asset_url: str | None = None
    filename: str | None = None
    sha256: str | None = None
    size: int | None = None

    if files_path is not None:
        files = _get_path(item, str(files_path))
        if not isinstance(files, list):
            raise FetchError(
                f"json_api: files_path {files_path!r} is not a list for {platform}"
            )
        match_rules = spec.get("match")
        matches = [
            f for f in files if isinstance(f, dict) and _matches_filter(f, match_rules)
        ]
        if not matches:
            raise FetchError(f"json_api: no file matched for {platform}")
        if len(matches) > 1:
            raise FetchError(
                f"json_api: multiple files ({len(matches)}) matched for {platform}"
            )
        chosen = matches[0]
        if url_template:
            raw_url = _format_template(
                str(url_template),
                _template_vars(item, version=version, matched_file=chosen),
            )
        else:
            url_key = str(spec.get("url_key") or "")
            if url_key:
                raw_val = _get_path(chosen, url_key)
            else:
                raw_val = chosen.get("url") or chosen.get("link")
            raw_url = str(raw_val).strip() if raw_val is not None else ""
        if not raw_url:
            raise FetchError(f"json_api: matched file missing URL for {platform}")
        asset_url = urljoin(api_url, raw_url)
        fn_key = spec.get("filename_key", "filename")
        raw_fn = _get_path(chosen, str(fn_key)) if fn_key else None
        filename = (
            str(raw_fn).strip() if isinstance(raw_fn, str) and raw_fn.strip() else None
        )
        sha_key = spec.get("sha256_key", "sha256")
        sha256 = _clean_sha256(_get_path(chosen, str(sha_key))) if sha_key else None
        size_key = spec.get("size_key", "size")
        size = _clean_size(_get_path(chosen, str(size_key))) if size_key else None

    elif url_path is not None:
        raw_val = _get_path(item, str(url_path))
        if raw_val is None or not str(raw_val).strip():
            raise FetchError(f"json_api: url_path {url_path!r} empty for {platform}")
        raw_str = str(raw_val).strip()
        if url_template:
            raw_url = _format_template(
                str(url_template),
                _template_vars(item, version=version, value=raw_str),
            )
        else:
            raw_url = raw_str
        asset_url = urljoin(api_url, raw_url)
        if spec.get("filename_path"):
            raw_fn = _get_path(item, str(spec["filename_path"]))
            filename = (
                str(raw_fn).strip()
                if isinstance(raw_fn, str) and raw_fn.strip()
                else None
            )
        if spec.get("sha256_path"):
            sha256 = _clean_sha256(_get_path(item, str(spec["sha256_path"])))
        if spec.get("size_path"):
            size = _clean_size(_get_path(item, str(spec["size_path"])))

    elif url_template is not None:
        raw_url = _format_template(
            str(url_template),
            _template_vars(item, version=version),
        )
        asset_url = urljoin(api_url, raw_url)
    else:
        raise FetchError(
            f"json_api: platform {platform} requires url_path, files_path, or url_template"
        )

    if not asset_url or not is_http_url(asset_url):
        raise FetchError(
            f"json_api: resolved asset URL is invalid for {platform}: {asset_url}"
        )

    return AssetInfo(
        platform=platform,
        url=asset_url,
        link_kind=spec.get("link_kind", LINK_KIND_DIRECT),
        filename=filename or _url_filename(asset_url),
        size=size,
        sha256=sha256,
    )


def fetch(args: dict[str, Any]) -> FetchResult:
    """从声明式 JSON API 抓取版本与多平台下载资产。"""
    platforms = args.get("platforms")
    if not isinstance(platforms, list) or not platforms:
        raise FetchError("json_api: platforms must be a non-empty list")

    default_url = args.get("url")
    default_headers = args.get("headers")
    default_impersonate = args.get("impersonate")
    conditional_cache = args.get("conditional_cache", True)

    payload_cache: dict[tuple[str, tuple[tuple[str, str], ...], Any], Any] = {}
    assets: list[AssetInfo] = []
    versions: list[str] = []
    released_at: str | None = None
    notes_url: str | None = args.get("notes_url")

    for spec in platforms:
        if not isinstance(spec, dict):
            raise FetchError("json_api: platform entry must be an object")
        platform = spec.get("platform")
        if not isinstance(platform, str) or not platform.strip():
            raise FetchError("json_api: missing platform")

        api_url = spec.get("url") or default_url
        if not isinstance(api_url, str) or not is_http_url(api_url):
            raise FetchError(f"json_api: invalid url for {platform}")

        raw_headers = spec.get("headers") or default_headers
        is_github_api = (urlsplit(api_url).hostname or "").lower() == "api.github.com"
        effective_headers: dict[str, str] | None = None
        if is_github_api:
            effective_headers = github_headers(
                {str(k): str(v) for k, v in raw_headers.items()}
                if isinstance(raw_headers, dict) and raw_headers
                else None
            )
        elif isinstance(raw_headers, dict) and raw_headers:
            effective_headers = {str(k): str(v) for k, v in raw_headers.items()}

        headers_key = (
            tuple(sorted(effective_headers.items())) if effective_headers else ()
        )
        impersonate = spec.get("impersonate", default_impersonate)
        cache_key = (api_url, headers_key, impersonate)

        if cache_key not in payload_cache:
            req_kwargs: dict[str, Any] = {
                "timeout": TIMEOUT,
                "conditional_cache": conditional_cache,
            }
            if effective_headers:
                req_kwargs["headers"] = effective_headers
            if impersonate is not None:
                req_kwargs["impersonate"] = impersonate
            payload_cache[cache_key] = get_json(api_url, **req_kwargs)

        payload = payload_cache[cache_key]
        items_path = spec.get("items_path", args.get("items_path"))
        item_filter = spec.get("item_filter", args.get("item_filter"))
        item_select = str(spec.get("item_select") or args.get("item_select") or "first")
        version_path = spec.get("version_path", args.get("version_path"))
        version_regex = spec.get("version_regex", args.get("version_regex"))
        prefix_strip = spec.get(
            "version_prefix_strip", args.get("version_prefix_strip")
        )

        item = _select_item(
            payload,
            items_path=str(items_path) if items_path is not None else None,
            item_filter=item_filter if isinstance(item_filter, dict) else None,
            item_select=item_select,
            version_path=str(version_path) if version_path is not None else None,
            version_regex=str(version_regex) if version_regex else None,
            prefix_strip=str(prefix_strip) if prefix_strip else None,
        )

        if not version_path:
            raise FetchError(f"json_api: missing version_path for {platform}")
        version = _extract_version(
            _get_path(item, str(version_path)),
            version_regex=str(version_regex) if version_regex else None,
            prefix_strip=str(prefix_strip) if prefix_strip else None,
        )
        if not version:
            raise FetchError(
                f"json_api: could not extract version at {version_path!r} for {platform}"
            )

        if released_at is None:
            rel_path = spec.get("released_at_path", args.get("released_at_path"))
            if rel_path:
                released_at = _parse_released_at(_get_path(item, str(rel_path)))

        if notes_url is None:
            notes_path = spec.get("notes_url_path", args.get("notes_url_path"))
            notes_tmpl = spec.get("notes_url_template", args.get("notes_url_template"))
            if notes_path:
                raw_notes = _get_path(item, str(notes_path))
                if isinstance(raw_notes, str) and is_http_url(raw_notes.strip()):
                    notes_url = raw_notes.strip()
            elif notes_tmpl:
                candidate_notes = _format_template(
                    str(notes_tmpl), _template_vars(item, version=version)
                )
                if is_http_url(candidate_notes):
                    notes_url = candidate_notes

        asset = _extract_asset(spec, item, api_url=api_url, version=version)
        versions.append(version)
        assets.append(asset)

    if len(set(versions)) > 1:
        for asset, ver in zip(assets, versions):
            asset.version = ver

    source_label = str(args.get("source") or "Official JSON API")
    version_source = str(args.get("version_source") or source_label)
    return FetchResult(
        id="",
        name=str(args.get("name") or ""),
        version=versions[0],
        source=source_label,
        version_kind=VERSION_KIND_RELEASE,
        version_source=version_source,
        homepage=args.get("homepage"),
        released_at=released_at,
        notes_url=notes_url or args.get("homepage"),
        assets=assets,
    )
