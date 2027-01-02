/**
 * Cloudflare Worker 动态直链解析器（P2 边缘解析脚手架）。
 *
 * 适用场景：
 *   1. 官方仅提供固定稳定入口（302 动态跳转到带版本号/短效签名的 CDN 直链）
 *   2. 需要边缘缓存（Cache API）避免频繁触发上游限流，同时避免静态快照里的短效签名过期
 *
 * 安全护栏：
 *   - 仅允许白名单域名（ALLOWED_HOSTS）及显式注册的软件路由，严防开放代理/SSRF
 *   - 拒绝非 http(s)、IP 字面量、localhost / .local
 *   - 有界重定向追踪（最多 MAX_HOPS 跳），且每一跳的目标域名都必须经过安全检查
 */

export const MAX_HOPS = 6;
export const DEFAULT_CACHE_TTL_SECONDS = 300;
const REDIRECT_STATUSES = new Set([301, 302, 303, 307, 308]);

/** 内置受信任官方入口域名白名单；可通过 env.ALLOWED_HOSTS（逗号分隔）覆盖或追加。 */
export const DEFAULT_ALLOWED_HOSTS = new Set([
  'pkgs.tailscale.com',
  'download.wireguard.com',
  'dl.google.com',
  'download.mozilla.org',
  'code.visualstudio.com',
  'update.code.visualstudio.com',
  'downloads.plex.tv',
  'download.jetbrains.com',
  'releases.hashicorp.com',
  'go.dev',
  'www.python.org',
  'github.com',
  'objects.githubusercontent.com',
  'release-assets.githubusercontent.com',
]);

/** 内置命名路由示例：/r/<id>/<platform> -> 官方稳定跳转入口。 */
export const NAMED_ROUTES = {
  'tailscale/win-x64': 'https://pkgs.tailscale.com/stable/tailscale-setup-latest.exe',
  'wireguard/win-x64': 'https://download.wireguard.com/windows-client/wireguard-installer.exe',
  'chrome/win-x64': 'https://dl.google.com/chrome/install/standalonesetup64.exe',
  'chrome/mac-arm64': 'https://dl.google.com/chrome/mac/stable/GGRO/googlechrome.dmg',
  'chrome/linux-x64': 'https://dl.google.com/linux/direct/google-chrome-stable_current_amd64.deb',
};

function isPrivateOrInvalidHost(hostname) {
  if (!hostname) return true;
  const host = hostname.toLowerCase();
  if (host === 'localhost' || host.endsWith('.localhost') || host.endsWith('.local')) {
    return true;
  }
  // 拒绝 IPv4 / IPv6 字面量，仅放行域名
  if (/^\d{1,3}(\.\d{1,3}){3}$/.test(host) || host.includes(':')) {
    return true;
  }
  return false;
}

export function buildAllowedHosts(env) {
  const allowed = new Set(DEFAULT_ALLOWED_HOSTS);
  const extra = (env?.ALLOWED_HOSTS || '').trim();
  if (extra) {
    for (const part of extra.split(',')) {
      const h = part.trim().toLowerCase();
      if (h) allowed.add(h);
    }
  }
  return allowed;
}

export function validateTargetUrl(rawUrl, allowedHosts) {
  let parsed;
  try {
    parsed = new URL(rawUrl);
  } catch {
    return { ok: false, reason: 'invalid URL' };
  }
  if (parsed.protocol !== 'https:' && parsed.protocol !== 'http:') {
    return { ok: false, reason: 'unsupported scheme' };
  }
  if (isPrivateOrInvalidHost(parsed.hostname)) {
    return { ok: false, reason: 'private or IP host blocked' };
  }
  if (!allowedHosts.has(parsed.hostname.toLowerCase())) {
    return { ok: false, reason: `host not in allowlist: ${parsed.hostname}` };
  }
  return { ok: true, url: parsed.toString() };
}

async function discardBody(resp) {
  try {
    if (resp && resp.body && typeof resp.body.cancel === 'function') {
      await resp.body.cancel();
    }
  } catch {
    // ignore stream cancellation errors
  }
}

export async function resolveRedirectChain(startUrl, allowedHosts, fetchFn = fetch) {
  let current = startUrl;
  const chain = [];

  for (let hop = 0; hop <= MAX_HOPS; hop++) {
    const check = validateTargetUrl(current, allowedHosts);
    if (!check.ok) {
      return { ok: false, status: 403, reason: check.reason, redirects: chain };
    }
    chain.push(current);

    let resp = await fetchFn(current, {
      method: 'HEAD',
      redirect: 'manual',
      headers: { 'User-Agent': 'latest-softwares-edge-resolver' },
    });

    if (resp.status === 405 || resp.status === 403 || resp.status === 501) {
      await discardBody(resp);
      resp = await fetchFn(current, {
        method: 'GET',
        redirect: 'manual',
        headers: {
          'User-Agent': 'latest-softwares-edge-resolver',
          Range: 'bytes=0-0',
        },
      });
    }

    if (REDIRECT_STATUSES.has(resp.status)) {
      const location = resp.headers.get('location');
      await discardBody(resp);
      if (!location) {
        return { ok: false, status: 502, reason: 'redirect missing Location', redirects: chain };
      }
      current = new URL(location, current).toString();
      continue;
    }

    const result =
      resp.status >= 200 && resp.status < 400
        ? {
            ok: true,
            status: resp.status,
            final_url: current,
            redirects: chain,
            content_type: resp.headers.get('content-type') || null,
            content_disposition: resp.headers.get('content-disposition') || null,
            content_length: resp.headers.get('content-length') || null,
          }
        : {
            ok: false,
            status: 502,
            reason: `upstream returned HTTP ${resp.status}`,
            redirects: chain,
          };
    await discardBody(resp);
    return result;
  }

  return { ok: false, status: 502, reason: `exceeded max hops (${MAX_HOPS})`, redirects: chain };
}

function jsonResponse(payload, status = 200, extraHeaders = {}) {
  return new Response(JSON.stringify(payload, null, 2), {
    status,
    headers: {
      'Content-Type': 'application/json; charset=utf-8',
      ...extraHeaders,
    },
  });
}

export default {
  async fetch(request, env = {}, ctx = null) {
    if (request.method !== 'GET' && request.method !== 'HEAD') {
      return jsonResponse({ error: 'Method Not Allowed' }, 405);
    }

    const reqUrl = new URL(request.url);
    if (reqUrl.pathname === '/health') {
      return jsonResponse({
        ok: true,
        service: 'latest-softwares-edge-resolver',
        routes: Object.keys(NAMED_ROUTES).length,
      });
    }

    const allowedHosts = buildAllowedHosts(env);
    let targetUrl = null;

    if (reqUrl.pathname.startsWith('/r/')) {
      const key = reqUrl.pathname.slice(3).replace(/^\/+|\/+$/g, '');
      targetUrl = Object.hasOwn(NAMED_ROUTES, key) ? NAMED_ROUTES[key] : null;
      if (!targetUrl) {
        return jsonResponse({ error: `Unknown route: ${key}` }, 404);
      }
    } else if (reqUrl.pathname === '/resolve') {
      targetUrl = reqUrl.searchParams.get('target');
      if (!targetUrl) {
        return jsonResponse({ error: 'Missing query parameter: target' }, 400);
      }
    } else {
      return jsonResponse({ error: 'Not Found' }, 404);
    }

    const initialCheck = validateTargetUrl(targetUrl, allowedHosts);
    if (!initialCheck.ok) {
      return jsonResponse({ error: initialCheck.reason }, 403);
    }

    const isCacheableMethod = request.method === 'GET';
    const cache = isCacheableMethod && typeof caches !== 'undefined' ? caches.default : null;
    if (cache) {
      const cached = await cache.match(request);
      if (cached) return cached;
    }

    const result = await resolveRedirectChain(initialCheck.url, allowedHosts, env._fetch || fetch);
    if (!result.ok) {
      return jsonResponse({ error: result.reason, redirects: result.redirects }, result.status);
    }

    const parsedTtl = Number(env.CACHE_TTL_SECONDS);
    const ttl = Number.isFinite(parsedTtl) && parsedTtl > 0
      ? Math.floor(parsedTtl)
      : DEFAULT_CACHE_TTL_SECONDS;
    const format = reqUrl.searchParams.get('format');
    const response =
      format === 'json'
        ? jsonResponse(result, 200, { 'Cache-Control': `public, max-age=${ttl}` })
        : new Response(null, {
            status: 302,
            headers: {
              Location: result.final_url,
              'Cache-Control': `public, max-age=${ttl}`,
            },
          });

    if (cache && ctx && typeof ctx.waitUntil === 'function') {
      ctx.waitUntil(cache.put(request, response.clone()));
    }
    return response;
  },
};
