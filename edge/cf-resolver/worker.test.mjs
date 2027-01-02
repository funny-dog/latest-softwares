import test from 'node:test';
import assert from 'node:assert/strict';
import worker, {
  buildAllowedHosts,
  resolveRedirectChain,
  validateTargetUrl,
} from './worker.js';

test('GET /health returns service metadata', async () => {
  const resp = await worker.fetch(new Request('https://resolver.example/health'));
  assert.equal(resp.status, 200);
  const body = await resp.json();
  assert.equal(body.ok, true);
  assert.equal(body.service, 'latest-softwares-edge-resolver');
  assert.ok(body.routes >= 1);
});

test('POST is rejected with 405', async () => {
  const resp = await worker.fetch(
    new Request('https://resolver.example/health', { method: 'POST' }),
  );
  assert.equal(resp.status, 405);
});

test('validateTargetUrl blocks private hosts, IP literals, non-http, and unlisted domains', () => {
  const hosts = buildAllowedHosts({ ALLOWED_HOSTS: 'cdn.example.com' });
  assert.equal(validateTargetUrl('https://cdn.example.com/app.exe', hosts).ok, true);
  assert.equal(validateTargetUrl('https://evil.example.com/app.exe', hosts).ok, false);
  assert.equal(validateTargetUrl('http://127.0.0.1/app.exe', hosts).ok, false);
  assert.equal(validateTargetUrl('http://localhost/app.exe', hosts).ok, false);
  assert.equal(validateTargetUrl('ftp://cdn.example.com/app.exe', hosts).ok, false);
});

test('resolveRedirectChain follows allowlisted redirects and returns final URL', async () => {
  const hosts = buildAllowedHosts({ ALLOWED_HOSTS: 'a.example.com,b.example.com' });
  const calls = [];
  const fakeFetch = async (url, opts) => {
    calls.push({ url, method: opts.method });
    if (url === 'https://a.example.com/latest') {
      return new Response(null, {
        status: 302,
        headers: { Location: 'https://b.example.com/app-1.2.3.exe' },
      });
    }
    return new Response(null, {
      status: 200,
      headers: {
        'Content-Type': 'application/octet-stream',
        'Content-Length': '12345',
      },
    });
  };

  const res = await resolveRedirectChain('https://a.example.com/latest', hosts, fakeFetch);
  assert.equal(res.ok, true);
  assert.equal(res.final_url, 'https://b.example.com/app-1.2.3.exe');
  assert.equal(res.redirects.length, 2);
  assert.equal(calls.length, 2);
});

test('resolveRedirectChain blocks redirect to non-allowlisted host', async () => {
  const hosts = buildAllowedHosts({ ALLOWED_HOSTS: 'a.example.com' });
  const fakeFetch = async () =>
    new Response(null, {
      status: 302,
      headers: { Location: 'https://evil.example.net/payload.exe' },
    });

  const res = await resolveRedirectChain('https://a.example.com/latest', hosts, fakeFetch);
  assert.equal(res.ok, false);
  assert.equal(res.status, 403);
});

test('GET /r/tailscale/win-x64 returns 302 or JSON', async () => {
  const fakeFetch = async () =>
    new Response(null, {
      status: 200,
      headers: { 'Content-Type': 'application/octet-stream' },
    });

  const redirectResp = await worker.fetch(
    new Request('https://resolver.example/r/tailscale/win-x64'),
    { _fetch: fakeFetch },
  );
  assert.equal(redirectResp.status, 302);
  assert.equal(
    redirectResp.headers.get('Location'),
    'https://pkgs.tailscale.com/stable/tailscale-setup-latest.exe',
  );

  const jsonResp = await worker.fetch(
    new Request('https://resolver.example/r/tailscale/win-x64?format=json'),
    { _fetch: fakeFetch },
  );
  assert.equal(jsonResp.status, 200);
  const body = await jsonResp.json();
  assert.equal(body.ok, true);
});
