from __future__ import annotations

import json
import re

from scripts import build_web


def test_json_injection_escapes_script_end_tag(tmp_path, monkeypatch):
    dist = tmp_path / "dist"
    dist.mkdir()
    index = dist / "index.html"
    index.write_text(
        f"<script>window.__PKG_DATA__ = {build_web.DATA_PLACEHOLDER};</script>",
        encoding="utf-8",
    )
    data_file = tmp_path / "latest.json"
    data_file.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "packages": [{"id": "x", "name": "</script><script>alert(1)</script>"}],
                "stats": {},
            }
        ),
        encoding="utf-8",
    )

    monkeypatch.setattr(build_web, "DIST", dist)
    monkeypatch.setattr(build_web, "DATA_FILE", data_file)

    build_web.inject_data()

    html = index.read_text(encoding="utf-8")
    assert "</script><script>alert(1)</script>" not in html
    assert "<\\/script><script>alert(1)<\\/script>" in html


def test_json_injection_records_requested_edition(tmp_path, monkeypatch):
    dist = tmp_path / "dist"
    dist.mkdir()
    index = dist / "index.html"
    index.write_text(
        f"<script>window.__PKG_DATA__ = {build_web.DATA_PLACEHOLDER};</script>",
        encoding="utf-8",
    )
    data_file = tmp_path / "latest.json"
    data_file.write_text(
        json.dumps(
            {
                "schema_version": 2,
                "packages": [
                    {"id": "cn-only", "editions": ["cn"]},
                    {"id": "intl-only", "editions": ["intl"]},
                ],
                "stats": {},
            }
        ),
        encoding="utf-8",
    )

    monkeypatch.setattr(build_web, "DIST", dist)
    monkeypatch.setattr(build_web, "DATA_FILE", data_file)

    build_web.inject_data(edition="intl")

    html = index.read_text(encoding="utf-8")
    assert '"edition":"intl"' in html
    assert '"public_site_url":"https://intl.erhu8.dpdns.org"' in html
    assert '"id":"intl-only"' in html
    assert '"id":"cn-only"' not in html


def test_cn_build_keeps_downloads_direct_but_reports_metrics(tmp_path, monkeypatch):
    """国内版是纯静态站：下载必须走直链（public_site_url 为空），
    同时仍把统计上报指向国际版后端（metrics_url）。"""
    dist = tmp_path / "dist"
    dist.mkdir()
    index = dist / "index.html"
    index.write_text(
        f"<script>window.__PKG_DATA__ = {build_web.DATA_PLACEHOLDER};</script>",
        encoding="utf-8",
    )
    data_file = tmp_path / "latest.json"
    data_file.write_text(
        json.dumps(
            {
                "schema_version": 2,
                "packages": [{"id": "cn-only", "editions": ["cn"]}],
                "stats": {},
            }
        ),
        encoding="utf-8",
    )

    monkeypatch.setattr(build_web, "DIST", dist)
    monkeypatch.setattr(build_web, "DATA_FILE", data_file)
    monkeypatch.setattr(build_web, "CN_PUBLIC_SITE_URL", "")
    monkeypatch.setattr(build_web, "CN_METRICS_URL", "https://metrics.example.test")

    build_web.inject_data(edition="cn")

    html = index.read_text(encoding="utf-8")
    assert '"edition":"cn"' in html
    # 下载走直链：不能出现非空的 public_site_url
    assert '"public_site_url":""' in html
    # 统计仍上报到国际版后端
    assert '"metrics_url":"https://metrics.example.test"' in html


def test_web_source_uses_local_vendor_assets():
    html = (build_web.WEB_SRC / "index.html").read_text(encoding="utf-8")

    assert "https://cdn.tailwindcss.com" not in html
    assert "https://cdn.jsdelivr.net" not in html
    assert "https://fonts.googleapis.com" not in html
    assert "https://fonts.gstatic.com" not in html
    assert 'src="vendor/tailwindcss.js"' in html
    assert 'src="vendor/alpinejs.min.js"' in html
    assert 'src="vendor/fuse.min.js"' in html


def test_copy_static_copies_vendor_directory(tmp_path, monkeypatch):
    web_src = tmp_path / "web"
    vendor = web_src / "vendor"
    dist = tmp_path / "dist"
    vendor.mkdir(parents=True)
    dist.mkdir()
    (web_src / "index.html").write_text("index", encoding="utf-8")
    (vendor / "library.js").write_text("console.log('ok')", encoding="utf-8")

    monkeypatch.setattr(build_web, "WEB_SRC", web_src)
    monkeypatch.setattr(build_web, "DIST", dist)

    copied = build_web.copy_static()

    assert copied == 2
    assert (dist / "index.html").read_text(encoding="utf-8") == "index"
    assert (dist / "vendor" / "library.js").read_text(
        encoding="utf-8"
    ) == "console.log('ok')"


def test_inject_asset_versions_adds_content_hash_queries(tmp_path, monkeypatch):
    dist = tmp_path / "dist"
    vendor = dist / "vendor"
    vendor.mkdir(parents=True)
    (dist / "index.html").write_text(
        '<link rel="stylesheet" href="styles.css">'
        '<script src="vendor/fuse.min.js"></script>'
        '<script src="app.js"></script>',
        encoding="utf-8",
    )
    (dist / "styles.css").write_text("body{}", encoding="utf-8")
    (dist / "app.js").write_text("console.log('app')", encoding="utf-8")
    (vendor / "fuse.min.js").write_text("console.log('fuse')", encoding="utf-8")

    monkeypatch.setattr(build_web, "DIST", dist)

    versions = build_web.inject_asset_versions()

    html = (dist / "index.html").read_text(encoding="utf-8")
    assert f'href="styles.css?v={versions["styles.css"]}"' in html
    assert f'src="vendor/fuse.min.js?v={versions["vendor/fuse.min.js"]}"' in html
    assert f'src="app.js?v={versions["app.js"]}"' in html
    assert all(re.fullmatch(r"[0-9a-f]{12}", version) for version in versions.values())


def test_vendor_manifest_checksums_match_real_files():
    verified = build_web.verify_vendor_assets()

    assert {entry["path"] for entry in verified} == {
        "vendor/tailwindcss.js",
        "vendor/alpinejs.min.js",
        "vendor/fuse.min.js",
    }
    for entry in verified:
        assert re.fullmatch(r"[0-9a-f]{64}", entry["sha256"])


def test_web_app_uses_generated_at_for_last_updated():
    app_js = (build_web.WEB_SRC / "app.js").read_text(encoding="utf-8")

    assert "data.generated_at" in app_js


def test_web_shows_visible_version_kind_label():
    html = (build_web.WEB_SRC / "index.html").read_text(encoding="utf-8")

    assert 'x-text="versionKindLabel(pkg.version_kind)"' in html
    assert "pkg.version_source" in html


def test_web_index_uses_i18n_for_visible_copy():
    html = (build_web.WEB_SRC / "index.html").read_text(encoding="utf-8")

    assert "statusText()" in html
    assert "totalSoftwareText()" in html
    assert "resultCountText()" in html
    assert "assetTitle(asset)" in html
    app = (build_web.WEB_SRC / "app.js").read_text(encoding="utf-8")
    assert "msg('direct_download'" in app
    assert "t('footer')" in html
    assert "downloadUrl(pkg, asset)" in html


def test_web_app_uses_stats_total_for_visible_total():
    app_js = (build_web.WEB_SRC / "app.js").read_text(encoding="utf-8")

    assert "this.stats = data.stats || {}" in app_js
    assert "totalCount()" in app_js
    assert "this.stats.total" in app_js


def test_web_app_routes_intl_downloads_through_public_api():
    app_js = (build_web.WEB_SRC / "app.js").read_text(encoding="utf-8")

    assert "publicSiteUrl" in app_js
    assert "/api/download/" in app_js


def test_web_app_records_intl_visits_through_public_api():
    app_js = (build_web.WEB_SRC / "app.js").read_text(encoding="utf-8")

    assert "recordVisit()" in app_js
    assert "/api/visit" in app_js


def test_web_app_displays_site_visit_and_download_counts():
    app_js = (build_web.WEB_SRC / "app.js").read_text(encoding="utf-8")
    html = (build_web.WEB_SRC / "index.html").read_text(encoding="utf-8")

    assert "siteMetrics" in app_js
    assert "applySiteMetrics" in app_js
    assert "noteDownloadClick()" in app_js
    assert "siteMetricsSummary()" in html
    assert "noteDownloadClick()" in html


def test_download_badge_has_one_click_handler_and_disabled_semantics():
    from html.parser import HTMLParser

    class Links(HTMLParser):
        badges = []

        def handle_starttag(self, tag, attrs):
            if tag == "a" and dict(attrs).get(":href") == "downloadUrl(pkg, asset)":
                self.badges.append(attrs)

    parser = Links()
    parser.feed((build_web.WEB_SRC / "index.html").read_text())
    assert len(parser.badges) == 1
    attributes = parser.badges[0]
    assert sum(key == "@click" for key, _ in attributes) == 1
    assert ":aria-disabled" in dict(attributes)
    assert "assetAvailable(asset)" in dict(attributes)["@click"]


def test_build_web_extracts_and_merges_source_ids():
    entry = {
        "id": "demo",
        "fetcher": "package_manifest",
        "source_ids": {"winget": "Vendor.Demo"},
        "args": {
            "sources": [
                {
                    "provider": "winget",
                    "package": "Vendor.Demo",
                    "platforms": [{"platform": "win-x64"}],
                },
                {
                    "provider": "brew",
                    "package": "demo",
                    "platforms": [{"platform": "mac-arm64"}],
                },
            ]
        },
    }
    ids = build_web._extract_source_ids(entry)
    assert ids == {"winget": "Vendor.Demo", "brew": "demo"}


def test_frontend_cli_copy_os_detection_and_edge_worker_via_node():
    import shutil
    import subprocess

    app_js = (build_web.WEB_SRC / "app.js").read_text(encoding="utf-8")
    html = (build_web.WEB_SRC / "index.html").read_text(encoding="utf-8")

    assert "detectClientPlatform()" in app_js
    assert "installCommands(pkg)" in html
    assert "copyInstallCommand(pkg, item)" in html
    assert "isRecommendedAsset(pkg, asset)" in html
    assert "t('recommended_badge')" in html

    if not shutil.which("node"):
        return

    # 1. 在 Node 中验证前端 app() 的包管理器命令排序、本机架构推荐逻辑及边界修复
    js_test = r"""
const fs = require('fs');
const vm = require('vm');
const code = fs.readFileSync('web/app.js', 'utf8');

function createInstance(navigatorObj, docObj = {}) {
  const ctx = { navigator: navigatorObj, window: {}, document: docObj, localStorage: {} };
  vm.createContext(ctx);
  vm.runInContext(code, ctx);
  return ctx.app();
}

const instance = createInstance({ userAgent: 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7)' });
instance.detectedOs = 'mac';
instance.detectedArch = 'arm64';

const cmds = instance.installCommands({
  id: 'demo',
  source_ids: { winget: 'Vendor.Demo', brew: 'demo', flathub: 'org.demo.App' }
});
if (cmds[0].provider !== 'brew' || cmds[0].cmd !== 'brew install --cask demo') {
  throw new Error('Expected brew first for macOS: ' + JSON.stringify(cmds));
}
if (!cmds.some(c => c.cmd === 'winget install -e --id Vendor.Demo')) {
  throw new Error('Missing winget command');
}
if (!cmds.some(c => c.cmd === 'flatpak install -y flathub org.demo.App')) {
  throw new Error('Missing flatpak command');
}

const pkg = {
  assets: [
    { platform: 'mac-arm64' },
    { platform: 'mac-x64' },
    { platform: 'win-x64' },
  ]
};
if (!instance.isRecommendedAsset(pkg, pkg.assets[0])) throw new Error('Expected mac-arm64 recommended');
if (instance.isRecommendedAsset(pkg, pkg.assets[1])) throw new Error('Expected mac-x64 NOT recommended when arm64 exists');
if (instance.isRecommendedAsset(pkg, pkg.assets[2])) throw new Error('Expected win-x64 NOT recommended');

// 不可用资产不能被高亮推荐
const unverifiedPkg = {
  assets: [
    { platform: 'mac-arm64', verification: { status: 'failed', valid_until: '2099-01-01T00:00:00Z' } },
  ]
};
if (instance.isRecommendedAsset(unverifiedPkg, unverifiedPkg.assets[0])) {
  throw new Error('Unavailable asset must NOT be recommended');
}

// 推荐的 landing_page 徽章不能同时携带 ring-1 和 ring-2 冲突类
const badgeCls = instance.badgeClass('win-x64', 'https://example.test/dl', 'landing_page', true);
if (badgeCls.includes('ring-1') || !badgeCls.includes('ring-2')) {
  throw new Error('Unexpected ring classes on recommended landing badge: ' + badgeCls);
}

// Android Firefox（platform=Linux armv8l）不能误判为桌面 Linux
const androidInst = createInstance({
  platform: 'Linux armv8l',
  userAgent: 'Mozilla/5.0 (Android 14; Mobile; rv:130.0) Gecko/130.0 Firefox/130.0',
});
androidInst.detectClientPlatform();
if (androidInst.detectedOs !== null) {
  throw new Error('Android Firefox misidentified as: ' + androidInst.detectedOs);
}

// 32-bit Windows Chrome 应识别为 x86 而非 x64
let resolveEntropy;
const win32Inst = createInstance({
  userAgent: 'Mozilla/5.0 (Windows NT 10.0) AppleWebKit/537.36',
  userAgentData: {
    platform: 'Windows',
    getHighEntropyValues: () => new Promise(r => { resolveEntropy = r; }),
  },
});
win32Inst.detectClientPlatform();
resolveEntropy({ platform: 'Windows', architecture: 'x86', bitness: '32' });
await Promise.resolve();
if (win32Inst.detectedArch !== 'x86') {
  throw new Error('Expected x86 for 32-bit Windows, got: ' + win32Inst.detectedArch);
}

// _fallbackCopy 失败时不能误报 copiedKey
const failCopyInst = createInstance(
  { userAgent: '' },
  {
    createElement: () => ({ setAttribute() {}, style: {}, select() {} }),
    body: { appendChild() {}, removeChild() {} },
    execCommand: () => false,
  }
);
failCopyInst.copyInstallCommand({ id: 'demo' }, { provider: 'brew', cmd: 'brew install --cask demo' });
if (failCopyInst.copiedKey !== '') {
  throw new Error('Should not mark copied when execCommand returns false');
}

console.log('app.js ok');
"""
    res = subprocess.run(
        [
            "node",
            "--input-type=module",
            "-e",
            f"import {{ createRequire }} from 'module'; const require = createRequire(import.meta.url);\n{js_test}",
        ],
        cwd=build_web.REPO_ROOT,
        capture_output=True,
        text=True,
        check=True,
    )
    assert "app.js ok" in res.stdout

    # 2. 在 Node 中验证 Cloudflare Edge Worker 的白名单/SSRF 防护、原型链安全、HEAD 与 302 解析
    worker_test = r"""
import worker from './edge/cf-resolver/worker.js';

const health = await worker.fetch(new Request('https://edge.test/health'));
if (health.status !== 200) throw new Error('health failed');

// 拦截 SSRF 与未授权域名
const ssrf = await worker.fetch(new Request('https://edge.test/resolve?target=http://127.0.0.1/secret'));
if (ssrf.status !== 403) throw new Error('SSRF should be 403, got ' + ssrf.status);

const unlisted = await worker.fetch(new Request('https://edge.test/resolve?target=https://evil.example/file.exe'));
if (unlisted.status !== 403) throw new Error('Unlisted host should be 403, got ' + unlisted.status);

// 原型链键必须返回 404 而非 403/500
const protoRoute = await worker.fetch(new Request('https://edge.test/r/toString'));
if (protoRoute.status !== 404) throw new Error('Prototype route should be 404, got ' + protoRoute.status);

// 模拟 302 链解析
const fakeFetch = async (url) => {
  if (url === 'https://pkgs.tailscale.com/stable/tailscale-setup-latest.exe') {
    return new Response(null, { status: 302, headers: { Location: '/stable/tailscale-setup-1.106.6.exe' } });
  }
  return new Response(null, { status: 200, headers: { 'Content-Length': '12345' } });
};
const resolved = await worker.fetch(
  new Request('https://edge.test/r/tailscale/win-x64?format=json'),
  { _fetch: fakeFetch, CACHE_TTL_SECONDS: '-10' }
);
const body = await resolved.json();
if (!body.ok || body.final_url !== 'https://pkgs.tailscale.com/stable/tailscale-setup-1.106.6.exe') {
  throw new Error('Unexpected resolve body: ' + JSON.stringify(body));
}
if (resolved.headers.get('Cache-Control') !== 'public, max-age=300') {
  throw new Error('Negative TTL should fall back to 300, got: ' + resolved.headers.get('Cache-Control'));
}

// HEAD 请求在存在 caches.default 时不得调用 cache.put（会触发 Workers TypeError）
let cachePutCalled = false;
globalThis.caches = {
  default: {
    match: async () => null,
    put: async () => { cachePutCalled = true; throw new TypeError('Cannot cache HEAD'); },
  },
};
const headResp = await worker.fetch(
  new Request('https://edge.test/r/tailscale/win-x64', { method: 'HEAD' }),
  { _fetch: fakeFetch },
  { waitUntil: (p) => p }
);
if (headResp.status !== 302 || cachePutCalled) {
  throw new Error('HEAD request should return 302 without calling cache.put');
}

const redirectResp = await worker.fetch(
  new Request('https://edge.test/r/tailscale/win-x64'),
  { _fetch: fakeFetch }
);
if (redirectResp.status !== 302 || redirectResp.headers.get('Location') !== body.final_url) {
  throw new Error('Expected 302 redirect');
}
console.log('worker.js ok');
"""
    res2 = subprocess.run(
        ["node", "--input-type=module", "-e", worker_test],
        cwd=build_web.REPO_ROOT,
        capture_output=True,
        text=True,
        check=True,
    )
    assert "worker.js ok" in res2.stdout
