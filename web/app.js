/* Latest Softwares frontend logic (Alpine.js component). */

function app() {
  return {
    // ==== state ====
    edition: 'cn',
    query: '',
    activeCategory: 'all',
    activePlatform: 'all',
    dark: false,
    detectedOs: null,
    detectedArch: null,
    copiedKey: '',
    _copyTimer: null,
    fuse: null,
    packages: [],
    stats: {},
    siteMetrics: { loaded: false, visits: 0, downloads: 0 },
    publicSiteUrl: '',
    lastUpdated: '—',
    directFileExtensions: ['.exe', '.dmg', '.iso', '.zip', '.tar.gz', '.msi', '.pkg', '.deb', '.rpm', '.appimage', '.7z'],

    // ==== i18n dictionary ====
    i18n: {
      cn: {
        all: '全部',
        app_title: 'Latest Softwares',
        status: ({ count, updated }) => `共 ${count} 项 · 最后同步 ${updated}`,
        total_software: '软件总数',
        total_software_value: ({ count }) => `${count} 项`,
        site_visits: '访问',
        site_downloads: '下载',
        site_metrics_title: '站点累计访问量与下载点击次数',
        category: '分类',
        platform: '平台',
        result_count: ({ shown, total }) => `显示 ${shown} / ${total} 项`,
        win: 'Windows',
        mac: 'macOS',
        linux: 'Linux',
        search_placeholder: '搜索软件…  (vsc / win11 / chrome / 游戏)',
        theme_light: '浅色模式',
        theme_dark: '深色模式',
        repo_title: '查看源仓库',
        no_results: '未找到匹配软件',
        no_results_hint: '试试其它关键词，或',
        clear_filter: '清除筛选',
        direct_download: ({ platform, size }) => `直链下载 · ${platform}${size ? ` (${size})` : ''}`,
        landing_download: ({ platform }) => `跳转下载页 · ${platform}`,
        release_notes: '发行说明 →',
        stale: ({ reason }) => `本次抓取失败，复用上次数据${reason ? `：${reason}` : ''}`,
        warnings: ({ warnings }) => warnings.join('；'),
        footer: '由 GitHub Actions 每日同步上游官方源 · 仅记录元数据，不托管二进制',
        version: '版本',
        release_version: '发布版本',
        release_label: '发行标签',
        build_date: '构建日期',
        page_date: '页面日期',
        sync_date: '同步日期',
        detected_device: ({ label }) => `本机：${label}`,
        filter_my_device: '仅看本机',
        recommended_badge: '推荐 · 当前设备',
        copy_cli: '复制命令',
        copied_cli: '已复制',
        copy_cli_title: ({ cmd }) => `点击复制安装命令：${cmd}`,
      },
      intl: {
        all: 'All',
        app_title: 'Latest Softwares',
        status: ({ count, updated }) => `Total ${count} items · Last synced ${updated}`,
        total_software: 'Total',
        total_software_value: ({ count }) => `${count} items`,
        site_visits: 'Visits',
        site_downloads: 'Downloads',
        site_metrics_title: 'Cumulative site visits and download-click counts',
        category: 'Category',
        platform: 'Platform',
        result_count: ({ shown, total }) => `Showing ${shown} / ${total} items`,
        win: 'Windows',
        mac: 'macOS',
        linux: 'Linux',
        search_placeholder: 'Search apps...  (vscode / chrome / media / ai)',
        theme_light: 'Switch to light mode',
        theme_dark: 'Switch to dark mode',
        repo_title: 'View source repository',
        no_results: 'No matching apps found',
        no_results_hint: 'Try another keyword, or',
        clear_filter: 'clear all filters',
        direct_download: ({ platform, size }) => `Direct download · ${platform}${size ? ` (${size})` : ''}`,
        landing_download: ({ platform }) => `Download page · ${platform}`,
        release_notes: 'Release Notes →',
        stale: () => 'Fetch failed; using the previous successful result',
        warnings: ({ warnings }) => warnings.join('; '),
        footer: 'Synced daily from official upstream sources by GitHub Actions · Metadata only, no binaries hosted',
        version: 'Version',
        release_version: 'Release Version',
        release_label: 'Release Label',
        build_date: 'Build Date',
        page_date: 'Page Date',
        sync_date: 'Sync Date',
        detected_device: ({ label }) => `Device: ${label}`,
        filter_my_device: 'My OS',
        recommended_badge: 'Recommended for your device',
        copy_cli: 'Copy CLI',
        copied_cli: 'Copied',
        copy_cli_title: ({ cmd }) => `Click to copy install command: ${cmd}`,
      }
    },

    t(key) {
      const dict = this.i18n[this.edition] || this.i18n.cn;
      return dict[key] || key;
    },

    msg(key, values = {}) {
      const value = this.t(key);
      return typeof value === 'function' ? value(values) : value;
    },

    // ==== lifecycle ====
    init() {
      // Theme: localStorage first, then the system preference.
      const saved = localStorage.getItem('theme');
      if (saved) {
        this.dark = saved === 'dark';
      } else {
        this.dark = window.matchMedia('(prefers-color-scheme: dark)').matches;
      }
      document.documentElement.classList.toggle('dark', this.dark);

      // Data is injected by build_web.py.
      const data = window.__PKG_DATA__ || { packages: [], stats: {} };
      this.edition = data.edition || 'cn';
      document.documentElement.lang = this.edition === 'intl' ? 'en' : 'zh-CN';
      document.title = this.t('app_title');
      // Keep packages.yaml order so categories remain predictable.
      this.packages = data.packages || [];
      this.stats = data.stats || {};
      this.publicSiteUrl = (data.public_site_url || '').replace(/\/$/, '');
      // 统计上报地址可与下载中转地址不同：国内版是纯静态站
      // （public_site_url 为空、下载走直链），但统计仍打向国际版后端。
      this.metricsUrl = (data.metrics_url || this.publicSiteUrl || '').replace(/\/$/, '');
      this.directFileExtensions = data.direct_file_extensions || this.directFileExtensions;
      this.detectClientPlatform();
      this.recordVisit();

      // Prefer the top-level generated_at written by sync.py.
      const ts = data.generated_at || this.packages
        .map(p => p.fetched_at)
        .filter(Boolean)
        .sort()
        .pop();
      this.lastUpdated = ts ? this.formatDateTime(ts) : '—';

      // Fuse fuzzy search.
      this.fuse = new Fuse(this.packages, {
        keys: [
          { name: 'name',     weight: 0.45 },
          { name: 'id',       weight: 0.25 },
          { name: 'category', weight: 0.1 },
          { name: 'desc_cn',  weight: 0.1 },
          { name: 'desc_en',  weight: 0.05 },
          { name: 'version',  weight: 0.05 },
        ],
        threshold: 0.4,
        ignoreLocation: true,
        minMatchCharLength: 1,
      });
    },

    // ==== derived state ====
    get categories() {
      const set = new Set();
      this.packages.forEach(p => p.category && set.add(p.category));
      return ['all', ...set];
    },

    getCategoryLabel(c) {
      if (c === 'all') return this.t('all');
      const catI18n = {
        cn: {
          'AI Tools': 'AI 工具',
          'Browsers': '浏览器',
          'Cloud & DevOps': '云服务与运维',
          'Developer Tools': '开发工具',
          'Download Tools': '下载工具',
          'Gaming': '游戏',
          'Media Players': '媒体与创作',
          'Messaging': '通讯',
          'Network & Proxy': '网络与代理',
          'Operating Systems': '操作系统',
          'Productivity': '效率办公',
          'Security & Privacy': '安全与隐私',
          'System Utilities': '系统工具',
          'Utilities': '实用工具',
        },
      };
      return (catI18n[this.edition] || {})[c] || c;
    },

    get platforms() {
      // Detect platform families in a stable display order.
      const present = new Set();
      this.packages.forEach(p =>
        p.assets?.forEach(a => present.add(a.platform.split('-')[0]))
      );
      const order = [
        { key: 'all',   label: this.t('all'), show: true },
        { key: 'win',   label: 'Windows', show: present.has('win') },
        { key: 'mac',   label: 'macOS',   show: present.has('mac') },
        { key: 'linux', label: 'Linux',   show: present.has('linux') },
      ];
      return order.filter(p => p.show);
    },

    get filtered() {
      let list = this.query.trim()
        ? this.fuse.search(this.query.trim()).map(r => r.item)
        : [...this.packages];

      if (this.activeCategory !== 'all') {
        list = list.filter(p => p.category === this.activeCategory);
      }
      if (this.activePlatform !== 'all') {
        list = list.filter(p =>
          p.assets?.some(a => a.platform.startsWith(this.activePlatform))
        );
      }
      return list;
    },

    // ==== actions ====
    detectClientPlatform() {
      const uaData = navigator.userAgentData;
      const ua = navigator.userAgent || '';
      const uaLower = ua.toLowerCase();
      const rawPlat = (uaData?.platform || navigator.platform || ua).toLowerCase();

      if (rawPlat.includes('win')) {
        this.detectedOs = 'win';
      } else if (rawPlat.includes('mac') || rawPlat.includes('darwin')) {
        this.detectedOs = 'mac';
      } else if (
        rawPlat.includes('linux') &&
        !rawPlat.includes('android') &&
        !uaLower.includes('android')
      ) {
        this.detectedOs = 'linux';
      }

      if (/arm64|aarch64/i.test(ua)) {
        this.detectedArch = 'arm64';
      } else if (/x86_64|x64|win64|wow64|amd64/i.test(ua)) {
        this.detectedArch = 'x64';
      }

      if (uaData && typeof uaData.getHighEntropyValues === 'function') {
        uaData.getHighEntropyValues(['architecture', 'bitness', 'platform'])
          .then(info => {
            const p = (info.platform || '').toLowerCase();
            if (p.includes('win')) this.detectedOs = 'win';
            else if (p.includes('mac')) this.detectedOs = 'mac';
            else if (p.includes('linux') && !p.includes('android')) this.detectedOs = 'linux';

            const arch = (info.architecture || '').toLowerCase();
            const bitness = String(info.bitness || '');
            if (arch === 'arm') {
              this.detectedArch = bitness === '32' ? null : 'arm64';
            } else if (arch === 'x86') {
              this.detectedArch = bitness === '32' ? 'x86' : 'x64';
            }
          })
          .catch(() => {});
      }
    },

    detectedDeviceLabel() {
      if (!this.detectedOs) return '';
      const osNames = { win: 'Windows', mac: 'macOS', linux: 'Linux' };
      const base = osNames[this.detectedOs] || this.detectedOs;
      return this.detectedArch ? `${base} (${this.detectedArch})` : base;
    },

    isRecommendedAsset(pkg, asset) {
      if (!this.detectedOs || !asset?.platform || !this.assetAvailable(asset)) return false;
      const plat = asset.platform;
      const family = plat.split('-')[0];
      if (family !== this.detectedOs) return false;

      if (this.detectedArch) {
        const exact = `${this.detectedOs}-${this.detectedArch}`;
        if (plat === exact) return true;
        const hasExact = (pkg?.assets || []).some(
          a => a.platform === exact && this.assetAvailable(a)
        );
        if (hasExact) return false;
      }
      return plat === this.detectedOs || plat === `${this.detectedOs}-universal` || !this.detectedArch;
    },

    installCommands(pkg) {
      const ids = pkg?.source_ids;
      if (!ids || typeof ids !== 'object') return [];
      const defs = [
        { provider: 'winget',    os: 'win',   label: 'winget',  build: id => `winget install -e --id ${id}` },
        { provider: 'scoop',     os: 'win',   label: 'scoop',   build: id => `scoop install ${id}` },
        { provider: 'brew',      os: 'mac',   label: 'brew',    build: id => `brew install --cask ${id}` },
        { provider: 'flathub',   os: 'linux', label: 'flatpak', build: id => `flatpak install -y flathub ${id}` },
        { provider: 'snapcraft', os: 'linux', label: 'snap',    build: id => `sudo snap install ${id}` },
      ];
      const items = defs
        .filter(d => typeof ids[d.provider] === 'string' && ids[d.provider].trim())
        .map(d => ({
          provider: d.provider,
          os: d.os,
          label: d.label,
          cmd: d.build(ids[d.provider].trim()),
        }));
      if (this.detectedOs) {
        items.sort((a, b) => (b.os === this.detectedOs ? 1 : 0) - (a.os === this.detectedOs ? 1 : 0));
      }
      return items;
    },

    isCopied(pkg, provider) {
      return this.copiedKey === `${pkg.id}:${provider}`;
    },

    copyInstallCommand(pkg, item) {
      const text = item.cmd;
      const done = () => {
        this.copiedKey = `${pkg.id}:${item.provider}`;
        if (this._copyTimer) clearTimeout(this._copyTimer);
        this._copyTimer = setTimeout(() => { this.copiedKey = ''; }, 1800);
      };
      if (navigator.clipboard && typeof navigator.clipboard.writeText === 'function') {
        navigator.clipboard.writeText(text).then(done).catch(() => {
          if (this._fallbackCopy(text)) done();
        });
      } else if (this._fallbackCopy(text)) {
        done();
      }
    },

    _fallbackCopy(text) {
      const el = document.createElement('textarea');
      el.value = text;
      el.setAttribute('readonly', '');
      el.style.position = 'fixed';
      el.style.opacity = '0';
      document.body.appendChild(el);
      el.select();
      let ok = false;
      try { ok = Boolean(document.execCommand('copy')); } catch {}
      document.body.removeChild(el);
      return ok;
    },

    toggleDark() {
      this.dark = !this.dark;
      document.documentElement.classList.toggle('dark', this.dark);
      localStorage.setItem('theme', this.dark ? 'dark' : 'light');
    },

    resetFilters() {
      this.query = '';
      this.activeCategory = 'all';
      this.activePlatform = 'all';
      this.$refs.search?.focus();
    },

    downloadUrl(pkg, asset) {
      if (!this.assetAvailable(asset)) return null;
      if (this.publicSiteUrl && pkg?.id && asset?.platform) {
        return `${this.publicSiteUrl}/api/download/${encodeURIComponent(pkg.id)}/${encodeURIComponent(asset.platform)}`;
      }
      return asset.url;
    },

    assetAvailable(asset) {
      const verification = asset.verification;
      if (!verification) return true;
      return verification.status === 'verified' &&
        Date.parse(verification.valid_until) > Date.now();
    },

    recordVisit() {
      if (!this.metricsUrl) return;
      fetch(`${this.metricsUrl}/api/visit`, {
        method: 'POST',
        keepalive: true,
      })
        .then(response => response.ok ? response.json() : null)
        .then(payload => {
          const metrics = payload?.metrics || payload;
          if (!this.applySiteMetrics(metrics)) this.fetchSiteMetrics();
        })
        .catch(() => this.fetchSiteMetrics());
    },

    fetchSiteMetrics() {
      if (!this.metricsUrl) return;
      fetch(`${this.metricsUrl}/api/metrics`)
        .then(response => response.ok ? response.json() : null)
        .then(metrics => this.applySiteMetrics(metrics))
        .catch(() => {});
    },

    applySiteMetrics(metrics) {
      if (!metrics?.visits || !metrics?.downloads) return false;
      this.siteMetrics = {
        loaded: true,
        visits: Number(metrics.visits.total) || 0,
        downloads: Number(metrics.downloads.total) || 0,
      };
      return true;
    },

    noteDownloadClick() {
      if (!this.publicSiteUrl || !this.siteMetrics.loaded) {
        return;
      }
      this.siteMetrics = {
        ...this.siteMetrics,
        downloads: this.siteMetrics.downloads + 1,
      };
    },

    // ==== direct-link detection ====
    // Strip query/hash before checking the file extension.
    isDirectLink(url, linkKind = null) {
      if (linkKind === 'direct') return true;
      if (linkKind === 'landing_page') return false;
      if (!url) return false;
      const path = url.toLowerCase().split(/[?#]/)[0];
      return this.directFileExtensions.some(ext => path.endsWith(ext));
    },

    // ==== platform badge colors (filled=direct, outline=landing page) ====
    badgeClass(platform, url, linkKind = null, recommended = false) {
      const family = platform.split('-')[0];
      const direct = this.isDirectLink(url, linkKind);
      const colorMap = {
        win: {
          direct: 'bg-blue-50   text-blue-700  hover:bg-blue-100  dark:bg-blue-950/40  dark:text-blue-300  dark:hover:bg-blue-900/40',
          page:   'ring-1 ring-blue-300   text-blue-600  hover:bg-blue-50   dark:ring-blue-700   dark:text-blue-400  dark:hover:bg-blue-950/30',
        },
        mac: {
          direct: 'bg-zinc-100  text-zinc-700  hover:bg-zinc-200  dark:bg-zinc-800     dark:text-zinc-300  dark:hover:bg-zinc-700',
          page:   'ring-1 ring-zinc-300   text-zinc-600  hover:bg-zinc-100  dark:ring-zinc-600   dark:text-zinc-400  dark:hover:bg-zinc-800/50',
        },
        linux: {
          direct: 'bg-orange-50 text-orange-700 hover:bg-orange-100 dark:bg-orange-950/40 dark:text-orange-300 dark:hover:bg-orange-900/40',
          page:   'ring-1 ring-orange-300 text-orange-600 hover:bg-orange-50 dark:ring-orange-700 dark:text-orange-400 dark:hover:bg-orange-950/30',
        },
      };
      const colors = colorMap[family] || {
        direct: 'bg-violet-50  text-violet-700 hover:bg-violet-100 dark:bg-violet-950/40 dark:text-violet-300 dark:hover:bg-violet-900/40',
        page:   'ring-1 ring-violet-300 text-violet-600 hover:bg-violet-50 dark:ring-violet-700 dark:text-violet-400 dark:hover:bg-violet-950/30',
      };
      const base = colors[direct ? 'direct' : 'page'];
      if (!recommended) return base;
      // 去掉 page 变体自带的 ring-1/ring-*，避免与推荐高亮 ring-2 ring-violet-* 发生 Tailwind 样式冲突
      const cleaned = base
        .split(/\s+/)
        .filter(cls => cls && !/^(?:dark:)?ring(?:-\S+)?$/.test(cls))
        .join(' ');
      return `${cleaned} ring-2 ring-violet-500/80 dark:ring-violet-400/80`;
    },

    statusText() {
      return this.msg('status', { count: this.totalCount(), updated: this.lastUpdated });
    },

    resultCountText() {
      return this.msg('result_count', {
        shown: this.filtered.length,
        total: this.totalCount(),
      });
    },

    totalCount() {
      return Number.isFinite(this.stats.total) ? this.stats.total : this.packages.length;
    },

    totalSoftwareText() {
      return this.msg('total_software_value', { count: this.totalCount() });
    },

    siteMetricsSummary() {
      if (!this.siteMetrics.loaded) return '';
      const visits = this.formatCount(this.siteMetrics.visits);
      const downloads = this.formatCount(this.siteMetrics.downloads);
      return `${this.t('site_visits')} ${visits} · ${this.t('site_downloads')} ${downloads}`;
    },

    themeTitle() {
      return this.dark ? this.t('theme_light') : this.t('theme_dark');
    },

    staleTitle(pkg) {
      if (pkg._stale) {
        return this.msg('stale', { reason: pkg._stale_reason });
      }
      return this.msg('warnings', { warnings: pkg.warnings || [] });
    },

    assetTitle(asset, recommended = false) {
      if (!this.assetAvailable(asset)) {
        return this.edition === 'intl' ? 'Unavailable; pending verification' : '暂不可用，待核验';
      }
      const prefix = recommended ? `${this.t('recommended_badge')} · ` : '';
      if (this.isDirectLink(asset.url, asset.link_kind)) {
        return prefix + this.msg('direct_download', {
          platform: asset.platform,
          size: asset.size ? this.formatSize(asset.size) : '',
        });
      }
      return prefix + this.msg('landing_download', { platform: asset.platform });
    },

    // ==== formatting helpers ====
    formatDate(iso) {
      if (!iso) return '';
      try {
        const d = new Date(iso.replace('Z', '+00:00'));
        return d.toISOString().slice(0, 10);
      } catch {
        return iso;
      }
    },

    formatDateTime(iso) {
      if (!iso) return '—';
      try {
        const d = new Date(iso.replace('Z', '+00:00'));
        const pad = n => String(n).padStart(2, '0');
        return `${d.getUTCFullYear()}-${pad(d.getUTCMonth() + 1)}-${pad(d.getUTCDate())} ${pad(d.getUTCHours())}:${pad(d.getUTCMinutes())} UTC`;
      } catch {
        return iso;
      }
    },

    formatSize(bytes) {
      if (!bytes) return '';
      const units = ['B', 'KB', 'MB', 'GB'];
      let i = 0, v = bytes;
      while (v >= 1024 && i < units.length - 1) { v /= 1024; i++; }
      return `${v.toFixed(v < 10 && i > 0 ? 1 : 0)} ${units[i]}`;
    },

    formatCount(value) {
      const locale = this.edition === 'intl' ? 'en-US' : 'zh-CN';
      return new Intl.NumberFormat(locale).format(Number(value) || 0);
    },

    versionKindLabel(kind) {
      return this.t(kind) || this.t('version');
    },

    // 根据当前 edition 返回对应语言的描述
    editionDesc(pkg) {
      if (this.edition === 'intl') return pkg.desc_en || pkg.desc_cn || '';
      return pkg.desc_cn || pkg.desc_en || '';
    },

    // 卡片底部的来源说明：数据层是英文开发者备注，国内版翻译成中文。
    // 覆盖方式 = 精确映射（少数一次性文案）+ 模式匹配（批量生成的文案）。
    sourceText(source) {
      if (!source) return '';
      if (this.edition !== 'cn' || !/[a-zA-Z]/.test(source)) return source;
      const exact = {
        'Microsoft Software Download (via Fido)': '微软官方下载（Fido）',
        'Mozilla product-details API': 'Mozilla 产品信息 API',
        'Node.js official dist index': 'Node.js 官方分发索引',
        'VSCode Build Manifest': 'VSCode 构建清单',
        'Google Version History API': 'Google 版本历史 API',
        'Valve Client Update API': 'Valve 客户端更新 API',
        'Ubuntu official releases index': 'Ubuntu 官方发布索引',
        'Fedora official release directory': 'Fedora 官方发布目录',
        'Aliyun Drive official client download configuration': '阿里云盘官方客户端下载配置',
        'Official Kakao CDN installer (latest build)': 'Kakao 官方 CDN 安装包（最新构建）',
        'Official Flathub listing (no release binaries on GitHub)': 'Flathub 官方页面（GitHub 无 Release 二进制）',
        'Microsoft retired Skype downloads; official entry redirects to Teams Free': '微软已停用 Skype 下载；官方入口跳转到 Teams Free',
        'Official Docker Desktop installation documentation': 'Docker Desktop 官方安装文档',
        'Official latest Apple Silicon installer; macOS Tahoe or newer required': '官方 Apple Silicon 安装包（需 macOS Tahoe 及以上）',
        'Official Microsoft Sysinternals download; suite version is not exposed as a public API': '微软 Sysinternals 官方下载（套件版本无公开 API）',
        'GitHub project page; no public release API': 'GitHub 项目页 · 无公开 Release API',
        'Geek Uninstaller official download page': 'Geek Uninstaller 官方下载页',
        'voidtools official download page': 'voidtools 官方下载页',
        'Official Chatbox download page': 'Chatbox 官方下载页',
        'Official Sub-Store project page; deployed via script or container': 'Sub-Store 官方项目页；通过脚本或容器部署',
        'Official Vaultwarden project page; deployed as container': 'Vaultwarden 官方项目页；以容器部署',
        'Official n8n project page; deployed via npm or docker': 'n8n 官方项目页；通过 npm 或 Docker 部署',
        'Official Appsmith project page; deployed as container': 'Appsmith 官方项目页；以容器部署',
        'Official NocoDB project page; deployed via npm or docker': 'NocoDB 官方项目页；通过 npm 或 Docker 部署',
        'HashiCorp Releases API': 'HashiCorp 官方发布 API',
        'Go official releases JSON API': 'Go 官方发布 JSON API',
        'JetBrains Data Services API': 'JetBrains 官方发布 API',
        'Python.org official releases API': 'Python.org 官方发布 API',
        'Tailscale official packages JSON API': 'Tailscale 官方包索引 API',
        'Plex official downloads JSON API': 'Plex 官方下载 JSON API',
        'HTTP redirect/header probe': '官方直链重定向探测',
        'Official JSON API': '官方 JSON API',
      };
      if (exact[source]) return exact[source];
      const patterns = [
        [/^Self-update feed \((.+)\)$/, '客户端自更新源 ($1)'],
        [/^flathub store: (.+)$/, 'Flathub 商店: $1'],
        [/^snapcraft store: (.+)$/, 'Snapcraft 商店: $1'],
        [/^Official (.+?) download page; no public version API$/, '$1 官方下载页 · 无公开版本 API'],
        [/^Official (.+?) downloads page; no public version API$/, '$1 官方下载页 · 无公开版本 API'],
        [/^Official (.+?) download endpoint; no public version API$/, '$1 官方下载直链 · 无公开版本 API'],
        [/^Official (.+?) (?:installation|install) page(?:; no public version API)?$/, '$1 官方安装页'],
        [/^Official (.+?) project page/, '$1 官方项目页'],
        [/^Official (.+?) (?:download|installation) documentation$/, '$1 官方安装文档'],
        [/^Official project download page; no stable public release asset API$/, '官方项目下载页 · 无稳定 Release 资产 API'],
        [/^Official community download page; no stable public release asset API$/, '官方社区下载页 · 无稳定 Release 资产 API'],
        [/^Official download page; no public version API$/, '官方下载页 · 无公开版本 API'],
        [/^Official latest installer endpoint; version label is sync date$/, '官方安装包直链 · 版本取自同步日期'],
        [/^brew manifest: (.+)$/, 'Homebrew 清单: $1'],
        [/^scoop manifest: (.+)$/, 'Scoop 清单: $1'],
        [/^winget manifest: (.+)$/, 'winget 清单: $1'],
      ];
      for (const [re, replacement] of patterns) {
        if (re.test(source)) return source.replace(re, replacement);
      }
      // GitHub Release: owner/repo 等品牌名开头的信息保留原文
      return source;
    },

    // 从 homepage 提取图标 URL；GitHub 仓库主页用 owner 头像，
    // 避免 N 个仓库都取到同一张 github.com 站点图标（深色模式下近乎纯色块）
    faviconUrl(homepage) {
      if (!homepage) return '';
      try {
        const url = new URL(homepage);
        if (url.hostname === 'github.com') {
          const owner = url.pathname.split('/').filter(Boolean)[0];
          if (owner) return `https://github.com/${encodeURIComponent(owner)}.png?size=64`;
        }
        return `https://favicon.im/${url.hostname}`;
      } catch {
        return '';
      }
    },
  };
}
