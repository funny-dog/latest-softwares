# Cloudflare Workers 动态直链解析器（Edge Resolver）

独立于 `dist-cn` 纯静态站点的边缘动态链接解析脚手架，用于按需解析官方固定入口的 302 重定向链与短效签名直链，并借助 Cloudflare Edge Cache 降低上游请求频率。

## 端点

- `GET /health` — 健康检查与已注册路由数量
- `GET /r/<id>/<platform>` — 按内置命名路由解析并 302 跳转到最终直链（加 `?format=json` 返回解析详情）
- `GET /resolve?target=<url>` — 仅允许命中 `ALLOWED_HOSTS` 白名单的 URL，追踪有界 302 重定向链（最多 6 跳）

## 安全设计

- **域名白名单**：默认仅放行 `DEFAULT_ALLOWED_HOSTS`，可通过环境变量 `ALLOWED_HOSTS`（逗号分隔）追加可信官方域名。
- **防 SSRF**：拒绝非 `http(s)` 协议、IPv4/IPv6 字面量、`localhost` / `.local`，且重定向链的**每一跳**均强制校验白名单。
- **边缘缓存**：默认缓存 300 秒（可通过 `wrangler.jsonc` 中的 `CACHE_TTL_SECONDS` 或部署环境变量调整）。

## 本地验证与部署

目录内已提供最小化 [`wrangler.jsonc`](./wrangler.jsonc) 配置，与仓库现有 Cloudflare 部署方式（`cloudflare/wrangler-action@v4`，参见 `.github/workflows/deploy-cn-cloudflare.yml`）及 `cf` CLI 兼容：

```bash
# 本地验证脚本语法与单元测试
node --check edge/cf-resolver/worker.js
node --test edge/cf-resolver/worker.test.mjs

# 本地部署（支持 cf CLI 或 wrangler）
cd edge/cf-resolver
cf deploy
# 或在 GitHub Actions 中使用 cloudflare/wrangler-action@v4 执行：
# wrangler deploy --config edge/cf-resolver/wrangler.jsonc
```
