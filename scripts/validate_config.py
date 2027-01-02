"""Validate packages/ config before running network-heavy sync tasks."""

from __future__ import annotations

import re
import sys
from pathlib import Path
from urllib.parse import urlparse

import yaml

# Windows runner 默认 cp1252，print 中文（"配置校验通过"等）会 UnicodeEncodeError
# 进而 exit 1，让本应通过的校验在 CI 上崩溃。与 sync.py / render.py 模式一致：
# 在最早机会 reconfigure stdio 为 UTF-8。
for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        try:
            _stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from scripts.fetchers import FETCHERS  # type: ignore
    from scripts.link_utils import LINK_KINDS  # type: ignore
    from scripts.editions import validate_editions  # type: ignore
    from scripts.config_loader import load_packages_config, PACKAGES_DIR  # type: ignore
else:
    from .fetchers import FETCHERS
    from .link_utils import LINK_KINDS
    from .editions import validate_editions
    from .config_loader import load_packages_config, PACKAGES_DIR


REPO_ROOT = Path(__file__).resolve().parents[1]
ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]*$")

FIXED_URL_FETCHERS = {
    "steam_official",
    "baidunetdisk",
    "download_page",
    "geek",
    "everything",
    "wechat_official",
}

REDIRECT_FETCHERS = {
    "wegame_official",
    "nvidia_app",
    "qq_official",
    "yy_official",
}


def _label(entry: dict, index: int) -> str:
    return str(entry.get("id") or f"#{index + 1}")


def _is_nonempty_string(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _is_valid_url(value: object) -> bool:
    if not _is_nonempty_string(value):
        return False
    parsed = urlparse(str(value))
    return parsed.scheme in {"http", "https"} and bool(parsed.netloc)


def _require_string(errors: list[str], label: str, data: dict, key: str) -> None:
    if not _is_nonempty_string(data.get(key)):
        errors.append(f"{label}: 缺少或为空字段 {key}")


def _require_url(errors: list[str], label: str, data: dict, key: str) -> None:
    if not _is_valid_url(data.get(key)):
        errors.append(f"{label}: {key} 不是有效 URL")


def _validate_unique_platforms(
    errors: list[str],
    label: str,
    items: list[dict],
) -> None:
    seen: set[str] = set()
    for item in items:
        platform = item.get("platform")
        if not _is_nonempty_string(platform):
            continue
        if platform in seen:
            errors.append(f"{label}: 重复 platform: {platform}")
        seen.add(platform)


def _validate_link_kind(errors: list[str], label: str, item: dict) -> None:
    value = item.get("link_kind")
    if value is not None and value not in LINK_KINDS:
        errors.append(f"{label}: link_kind 必须是 direct 或 landing_page")


def _validate_list(
    errors: list[str],
    label: str,
    args: dict,
    key: str,
) -> list[dict]:
    items = args.get(key)
    if not isinstance(items, list) or not items:
        errors.append(f"{label}: args.{key} 必须是非空列表")
        return []
    bad_indexes = [i + 1 for i, item in enumerate(items) if not isinstance(item, dict)]
    if bad_indexes:
        errors.append(f"{label}: args.{key} 第 {bad_indexes} 项不是对象")
        return [item for item in items if isinstance(item, dict)]
    return items


def _validate_github_release(errors: list[str], label: str, args: dict) -> None:
    repo = args.get("repo")
    if not _is_nonempty_string(repo) or "/" not in str(repo):
        errors.append(f"{label}: args.repo 必须形如 owner/repo")

    tag_pattern = args.get("tag_pattern")
    if tag_pattern is not None:
        if not _is_nonempty_string(tag_pattern):
            errors.append(f"{label}: tag_pattern 不能为空")
        else:
            try:
                re.compile(str(tag_pattern))
            except re.error as exc:
                errors.append(f"{label}: tag_pattern 不是有效正则: {exc}")

    scan_pages = args.get("release_scan_pages")
    if scan_pages is not None:
        if (
            isinstance(scan_pages, bool)
            or not isinstance(scan_pages, int)
            or scan_pages < 1
        ):
            errors.append(f"{label}: release_scan_pages 必须是正整数")

    assets = _validate_list(errors, label, args, "assets")
    _validate_unique_platforms(errors, label, assets)
    for asset in assets:
        _require_string(errors, label, asset, "platform")
        _require_string(errors, label, asset, "pattern")
        _validate_link_kind(errors, label, asset)


def _validate_windows11_fido(errors: list[str], label: str, args: dict) -> None:
    _require_string(errors, label, args, "lang")
    _require_string(errors, label, args, "edition")
    arch = args.get("arch")
    if arch is not None and not _is_nonempty_string(arch):
        errors.append(f"{label}: arch 不能为空")


def _validate_vscode(errors: list[str], label: str, args: dict) -> None:
    builds = _validate_list(errors, label, args, "builds")
    _validate_unique_platforms(errors, label, builds)
    for build in builds:
        _require_string(errors, label, build, "platform")
        _require_string(errors, label, build, "build")
        _validate_link_kind(errors, label, build)


def _validate_chrome(errors: list[str], label: str, args: dict) -> None:
    platforms = _validate_list(errors, label, args, "platforms")
    _validate_unique_platforms(errors, label, platforms)
    for platform in platforms:
        _require_string(errors, label, platform, "platform")
        _require_string(errors, label, platform, "os_key")
        _require_string(errors, label, platform, "channel")
        _require_url(errors, label, platform, "download_url")
        _validate_link_kind(errors, label, platform)


def _validate_firefox(errors: list[str], label: str, args: dict) -> None:
    platforms = _validate_list(errors, label, args, "platforms")
    _validate_unique_platforms(errors, label, platforms)
    for platform in platforms:
        _require_string(errors, label, platform, "platform")
        _require_string(errors, label, platform, "os")
        _validate_link_kind(errors, label, platform)


def _validate_nodejs(errors: list[str], label: str, args: dict) -> None:
    platforms = _validate_list(errors, label, args, "platforms")
    _validate_unique_platforms(errors, label, platforms)
    for platform in platforms:
        _require_string(errors, label, platform, "platform")
        _require_string(errors, label, platform, "file_key")
        _require_string(errors, label, platform, "filename")
        _validate_link_kind(errors, label, platform)


def _validate_release_directory(errors: list[str], label: str, args: dict) -> None:
    platforms = _validate_list(errors, label, args, "platforms")
    _validate_unique_platforms(errors, label, platforms)
    for platform in platforms:
        _require_string(errors, label, platform, "platform")
        _require_string(errors, label, platform, "pattern")
        _validate_link_kind(errors, label, platform)

    edition_path = args.get("edition_path")
    if edition_path is not None and not _is_nonempty_string(edition_path):
        errors.append(f"{label}: edition_path 不能为空")


def _validate_fixed_url_platforms(errors: list[str], label: str, args: dict) -> None:
    platforms = _validate_list(errors, label, args, "platforms")
    _validate_unique_platforms(errors, label, platforms)
    for platform in platforms:
        _require_string(errors, label, platform, "platform")
        _require_url(errors, label, platform, "download_url")
        _validate_link_kind(errors, label, platform)


def _validate_redirect_platforms(errors: list[str], label: str, args: dict) -> None:
    platforms = args.get("platforms", [])
    if platforms is None:
        platforms = []
    if not isinstance(platforms, list):
        errors.append(f"{label}: args.platforms 必须是列表")
        return
    bad_indexes = [
        i + 1 for i, item in enumerate(platforms) if not isinstance(item, dict)
    ]
    if bad_indexes:
        errors.append(f"{label}: args.platforms 第 {bad_indexes} 项不是对象")
        platforms = [item for item in platforms if isinstance(item, dict)]
    _validate_unique_platforms(errors, label, platforms)
    for platform in platforms:
        _require_string(errors, label, platform, "platform")
        if "download_url" in platform:
            _require_url(errors, label, platform, "download_url")
        _validate_link_kind(errors, label, platform)


_MANIFEST_PROVIDERS = frozenset({"winget", "brew", "scoop", "flathub", "snapcraft"})
_LINUX_STORE_PROVIDERS = frozenset({"flathub", "snapcraft"})
_UPDATER_FORMATS = frozenset({"electron", "sparkle", "json", "tauri"})
_JSON_API_SELECTORS = frozenset({"first", "last", "max_version"})


def _validate_package_manifest_source(
    errors: list[str],
    label: str,
    spec: dict,
    *,
    allowed_providers: frozenset[str] = _MANIFEST_PROVIDERS,
) -> list[dict]:
    provider = spec.get("provider")
    if provider not in allowed_providers:
        allowed_text = " / ".join(sorted(allowed_providers))
        errors.append(f"{label}: manifest provider 必须是 {allowed_text}")
    package = spec.get("package", "")
    if (
        not isinstance(package, str)
        or not re.fullmatch(
            r"[A-Za-z0-9][A-Za-z0-9_.+-]*(?:/[A-Za-z0-9_.+-]+)?", package
        )
        or ".." in package
    ):
        errors.append(f"{label}: 无效的 manifest package 标识符")
    elif (
        (provider == "winget" and ("." not in package or "/" in package))
        or (provider == "brew" and "/" in package)
        or (
            provider == "scoop"
            and not re.fullmatch(r"(?:main|extras)/[A-Za-z0-9_.+-]+", package)
        )
        or (provider == "flathub" and ("." not in package or "/" in package))
        or (
            provider == "snapcraft"
            and not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]*[a-z0-9])?", package)
        )
    ):
        errors.append(f"{label}: manifest package 与 provider 不匹配")
    for opt_key in ("installer_locale", "installer_type", "channel", "track"):
        if opt_key in spec and not _is_nonempty_string(spec[opt_key]):
            errors.append(f"{label}: {opt_key} 必须是非空字符串")
    _validate_link_kind(errors, label, spec)
    platforms = _validate_list(errors, label, spec, "platforms")
    if provider == "brew":
        allowed = {"mac", "mac-universal", "mac-x64", "mac-arm64"}
    elif provider in _LINUX_STORE_PROVIDERS:
        allowed = {"linux", "linux-x64", "linux-arm64"}
    else:
        allowed = {"win", "win-x86", "win-x64", "win-arm64"}
    for platform in platforms:
        _require_string(errors, label, platform, "platform")
        if platform.get("platform") not in allowed:
            errors.append(f"{label}: manifest platform 与 provider 不匹配")
    return platforms


def _validate_package_manifest(
    errors: list[str],
    label: str,
    args: dict,
    *,
    allowed_providers: frozenset[str] = _MANIFEST_PROVIDERS,
) -> None:
    if "sources" in args:
        sources = _validate_list(errors, label, args, "sources")
        all_platforms: list[dict] = []
        for spec in sources:
            all_platforms.extend(
                _validate_package_manifest_source(
                    errors, label, spec, allowed_providers=allowed_providers
                )
            )
        _validate_unique_platforms(errors, label, all_platforms)
    else:
        platforms = _validate_package_manifest_source(
            errors, label, args, allowed_providers=allowed_providers
        )
        _validate_unique_platforms(errors, label, platforms)


def _validate_regex_field(errors: list[str], label: str, data: dict, key: str) -> None:
    value = data.get(key)
    if value is None:
        return
    if not _is_nonempty_string(value):
        errors.append(f"{label}: {key} 不能为空")
        return
    try:
        re.compile(str(value))
    except re.error as exc:
        errors.append(f"{label}: {key} 不是有效正则: {exc}")


def _validate_updater_feed(errors: list[str], label: str, args: dict) -> None:
    default_format = args.get("format")
    if default_format is not None and default_format not in _UPDATER_FORMATS:
        errors.append(f"{label}: format 必须是 electron / sparkle / json / tauri")
    for top_key in ("url_key", "version_key"):
        if top_key in args and not _is_nonempty_string(args[top_key]):
            errors.append(f"{label}: {top_key} 必须是非空字符串")
    platforms = _validate_list(errors, label, args, "platforms")
    _validate_unique_platforms(errors, label, platforms)
    for platform in platforms:
        _require_string(errors, label, platform, "platform")
        _require_url(errors, label, platform, "feed_url")
        _validate_link_kind(errors, label, platform)
        fmt = platform.get("format", default_format)
        if fmt not in _UPDATER_FORMATS:
            errors.append(
                f"{label}: updater_feed format 必须是 electron / sparkle / json / tauri"
            )
        if fmt == "tauri":
            _require_string(errors, label, platform, "target")
        for opt_key in ("pattern", "os", "url_key", "version_key", "target"):
            if opt_key in platform and not _is_nonempty_string(platform[opt_key]):
                errors.append(f"{label}: {opt_key} 必须是非空字符串")


def _validate_probe_options(errors: list[str], label: str, data: dict) -> None:
    _validate_regex_field(errors, label, data, "version_regex")
    method = data.get("method")
    if method is not None and method not in {"head", "get"}:
        errors.append(f"{label}: method 必须是 head 或 get")
    user_agent = data.get("user_agent")
    if user_agent is not None and user_agent not in {"browser", "sync"}:
        errors.append(f"{label}: user_agent 必须是 browser 或 sync")
    max_hops = data.get("max_hops")
    if max_hops is not None and (
        isinstance(max_hops, bool)
        or not isinstance(max_hops, int)
        or not 1 <= max_hops <= 10
    ):
        errors.append(f"{label}: max_hops 必须是 1-10 的整数")


def _validate_redirect_probe(errors: list[str], label: str, args: dict) -> None:
    _validate_probe_options(errors, label, args)
    platforms = _validate_list(errors, label, args, "platforms")
    _validate_unique_platforms(errors, label, platforms)
    for platform in platforms:
        _require_string(errors, label, platform, "platform")
        url_val = (
            platform.get("url") if "url" in platform else platform.get("download_url")
        )
        if not _is_valid_url(url_val):
            errors.append(f"{label}: url 不是有效 URL")
        _validate_link_kind(errors, label, platform)
        _validate_probe_options(errors, label, platform)


_JSON_API_FILTER_OPS = frozenset({"exists", "regex", "glob", "in"})


def _validate_json_api_filter(
    errors: list[str], label: str, data: dict, key: str
) -> None:
    value = data.get(key)
    if value is None:
        return
    if not isinstance(value, dict):
        errors.append(f"{label}: {key} 必须是对象")
        return
    for field_name, rule in value.items():
        if isinstance(rule, dict):
            if not rule:
                errors.append(f"{label}: {key}.{field_name} 过滤规则不能为空对象")
                continue
            unknown = sorted(set(rule) - _JSON_API_FILTER_OPS)
            if unknown:
                errors.append(
                    f"{label}: {key}.{field_name} 包含不支持的过滤操作符: {', '.join(unknown)}"
                )
            if "exists" in rule and not isinstance(rule["exists"], bool):
                errors.append(f"{label}: {key}.{field_name}.exists 必须是布尔值")
            if "in" in rule and not isinstance(rule["in"], list):
                errors.append(f"{label}: {key}.{field_name}.in 必须是列表")
            if "regex" in rule:
                try:
                    re.compile(str(rule["regex"]))
                except re.error as exc:
                    errors.append(
                        f"{label}: {key}.{field_name}.regex 不是有效正则: {exc}"
                    )


def _validate_json_api(errors: list[str], label: str, args: dict) -> None:
    default_url = args.get("url")
    if default_url is not None and not _is_valid_url(default_url):
        errors.append(f"{label}: url 不是有效 URL")
    default_select = args.get("item_select")
    if default_select is not None and default_select not in _JSON_API_SELECTORS:
        errors.append(f"{label}: item_select 必须是 first / last / max_version")
    _validate_regex_field(errors, label, args, "version_regex")
    _validate_json_api_filter(errors, label, args, "item_filter")

    platforms = _validate_list(errors, label, args, "platforms")
    _validate_unique_platforms(errors, label, platforms)
    for platform in platforms:
        _require_string(errors, label, platform, "platform")
        plat_url = platform.get("url") or default_url
        if not _is_valid_url(plat_url):
            errors.append(f"{label}: json_api platform 缺少有效 url")
        ver_path = platform.get("version_path") or args.get("version_path")
        if not _is_nonempty_string(ver_path):
            errors.append(f"{label}: json_api 缺少 version_path")
        plat_select = platform.get("item_select")
        if plat_select is not None and plat_select not in _JSON_API_SELECTORS:
            errors.append(f"{label}: item_select 必须是 first / last / max_version")
        _validate_regex_field(errors, label, platform, "version_regex")
        _validate_json_api_filter(errors, label, platform, "item_filter")
        _validate_json_api_filter(errors, label, platform, "match")
        _validate_link_kind(errors, label, platform)
        if not any(
            _is_nonempty_string(platform.get(k))
            for k in ("url_path", "files_path", "url_template")
        ):
            errors.append(
                f"{label}: json_api platform 必须指定 url_path / files_path / url_template 之一"
            )


def _validate_fetcher_args(
    errors: list[str],
    label: str,
    fetcher_name: str,
    args: dict,
) -> None:
    if fetcher_name == "github_release":
        _validate_github_release(errors, label, args)
    elif fetcher_name == "package_manifest":
        _validate_package_manifest(errors, label, args)
    elif fetcher_name == "linux_store":
        _validate_package_manifest(
            errors, label, args, allowed_providers=_LINUX_STORE_PROVIDERS
        )
    elif fetcher_name == "updater_feed":
        _validate_updater_feed(errors, label, args)
    elif fetcher_name == "redirect_probe":
        _validate_redirect_probe(errors, label, args)
    elif fetcher_name == "json_api":
        _validate_json_api(errors, label, args)
    elif fetcher_name == "windows11_fido":
        _validate_windows11_fido(errors, label, args)
    elif fetcher_name == "vscode_official":
        _validate_vscode(errors, label, args)
    elif fetcher_name == "chrome_official":
        _validate_chrome(errors, label, args)
    elif fetcher_name == "firefox_official":
        _validate_firefox(errors, label, args)
    elif fetcher_name == "nodejs_official":
        _validate_nodejs(errors, label, args)
    elif fetcher_name in {
        "ubuntu_releases",
        "fedora_releases",
        "blender_official",
        "virtualbox_official",
    }:
        _validate_release_directory(errors, label, args)
    elif fetcher_name == "aliyundrive_official":
        platforms = _validate_list(errors, label, args, "platforms")
        _validate_unique_platforms(errors, label, platforms)
        for platform in platforms:
            if platform.get("platform") not in ("win-x64", "mac-x64", "mac-arm64"):
                errors.append(f"{label}: unsupported Aliyun Drive platform")
    elif fetcher_name in FIXED_URL_FETCHERS:
        _validate_fixed_url_platforms(errors, label, args)
    elif fetcher_name in REDIRECT_FETCHERS:
        _validate_redirect_platforms(errors, label, args)


def validate_cross_file_uniqueness(packages_dir: Path) -> list[str]:
    """检查 packages/ 目录下所有文件的 id 唯一性"""
    errors: list[str] = []
    seen_ids: set[str] = set()

    for yaml_file in sorted(packages_dir.glob("*.yaml")):
        if yaml_file.name.startswith("_"):
            continue
        with open(yaml_file, "r", encoding="utf-8") as f:
            data = yaml.safe_load(f)
        if not isinstance(data, dict):
            continue
        for pkg in data.get("packages", []):
            if not isinstance(pkg, dict):
                continue
            pkg_id = pkg.get("id")
            if pkg_id in seen_ids:
                errors.append(f"重复的 id '{pkg_id}' 在 {yaml_file.name} 中")
            seen_ids.add(pkg_id)

    return errors


def validate_config(config: dict) -> list[str]:
    """Return validation errors for a loaded packages.yaml document."""
    errors: list[str] = []
    if not isinstance(config, dict):
        return ["packages.yaml 必须是 YAML 对象"]

    packages = config.get("packages")
    if not isinstance(packages, list) or not packages:
        return ["packages 必须是非空列表"]

    seen_ids: set[str] = set()
    for index, entry in enumerate(packages):
        if not isinstance(entry, dict):
            errors.append(f"#{index + 1}: package 条目必须是对象")
            continue

        label = _label(entry, index)
        package_id = entry.get("id")
        if not _is_nonempty_string(package_id):
            errors.append(f"{label}: 缺少或为空字段 id")
        elif not ID_RE.fullmatch(str(package_id)):
            errors.append(f"{label}: id 只能包含小写字母、数字和连字符")
        elif package_id in seen_ids:
            errors.append(f"{label}: 重复 id: {package_id}")
        else:
            seen_ids.add(str(package_id))

        _require_string(errors, label, entry, "name")
        _require_string(errors, label, entry, "category")

        editions_err = validate_editions(entry.get("editions"))
        if editions_err:
            errors.append(f"{label}: {editions_err}")

        if "homepage" in entry:
            _require_url(errors, label, entry, "homepage")
        if "source_ids" in entry:
            mapping = entry["source_ids"]
            if not isinstance(mapping, dict) or any(
                provider not in _MANIFEST_PROVIDERS or not _is_nonempty_string(ident)
                for provider, ident in mapping.items()
            ):
                errors.append(f"{label}: source_ids 必须是来源到稳定标识符的映射")

        if "priority" in entry and entry["priority"] not in {
            "critical",
            "standard",
            "long_tail",
        }:
            errors.append(f"{label}: priority 必须是 critical / standard / long_tail")
        verification = entry.get("verification", {})
        if not isinstance(verification, dict):
            errors.append(f"{label}: verification 必须是对象")
        else:
            for key in ("allowed_hosts", "identity_terms"):
                values = verification.get(key, [])
                if not isinstance(values, list) or any(
                    not _is_nonempty_string(v) for v in values
                ):
                    errors.append(f"{label}: verification.{key} 必须是非空字符串列表")
                elif key == "allowed_hosts" and any(
                    not re.fullmatch(r"[a-zA-Z0-9.-]+", v) for v in values
                ):
                    errors.append(
                        f"{label}: allowed_hosts 只接受域名，不接受 URL 或通配符"
                    )

        fetcher_name = entry.get("fetcher")
        if not _is_nonempty_string(fetcher_name):
            errors.append(f"{label}: 缺少或为空字段 fetcher")
            continue
        if fetcher_name not in FETCHERS:
            errors.append(f"{label}: 未知 fetcher: {fetcher_name}")
            continue

        args = entry.get("args", {})
        if args is None:
            args = {}
        if not isinstance(args, dict):
            errors.append(f"{label}: args 必须是对象")
            continue
        _validate_fetcher_args(errors, label, str(fetcher_name), args)

    return errors


def main() -> int:
    config = load_packages_config()
    errors = validate_config(config)

    # 检查 packages/ 目录下跨文件 id 唯一性
    if PACKAGES_DIR.is_dir():
        cross_file_errors = validate_cross_file_uniqueness(PACKAGES_DIR)
        errors.extend(cross_file_errors)

    if errors:
        print("packages.yaml 配置校验失败：", file=sys.stderr)
        for error in errors:
            print(f"- {error}", file=sys.stderr)
        return 1
    print("packages.yaml 配置校验通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
