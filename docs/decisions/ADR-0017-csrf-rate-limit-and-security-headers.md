# ADR-0017: 会话绑定 CSRF 防护、登录失败限速与分层安全响应头

- 状态：Accepted（开发分支 `codex/dx-wp-hardening-and-acceptance`，待正式发布）
- 日期：2026-12-30

## 问题与背景

在第三轮完成 `dx-wp` 视觉统一后，系统认证与响应头仍存在以下安全缺口：
1. 状态变更接口仅依赖 `SameSite=Lax` Cookie，缺少显式 CSRF 令牌校验。
2. `/api/login` 缺少失败限速，公网暴露时容易遭受口令试探。
3. 缺少显式 `X-Frame-Options`、`Permissions-Policy` 与分层 `Content-Security-Policy` 响应头，且 `/share/*` 存在通过 `Referer` 泄露分享 Token 的潜在风险。

## 研究的成熟方案

参考 OWASP CSRF Prevention Cheat Sheet、OWASP Authentication Cheat Sheet 与 OWASP Content Security Policy Cheat Sheet：
- CSRF：Synchronizer Token Pattern（服务端会话绑定随机令牌）叠加 Fetch Metadata（`Sec-Fetch-Site`）与 `Origin`/`Referer` 同源校验。
- 登录限速：按 `(受信任来源 IP, 用户名)` 与单 IP 双桶滑动窗口冷却，避免引入 Redis，同时确保单一异常来源不会永久锁死其他正常 IP 的管理员登录。
- CSP：区分零脚本的静态分享页与内联脚本 SPA，避免为形式合规破坏上传、图床预览、SortableJS 或剪贴板，也不使用 `'unsafe-eval'` 削弱防护。

## 决策

1. **会话绑定 CSRF**：`sessions` 表增量新增 `csrf_token` 列（Migration v3）；创建会话时生成 32 字节随机令牌，由 `/api/login`、`/api/initialize`、`/api/me` 返回 `csrfToken` 并同步写入非 HttpOnly `dx_csrf` Cookie（`r2_drive_session` 保持 `HttpOnly` 且位于最后一个 `Set-Cookie`）。所有认证态 `POST/PUT/PATCH/DELETE`（含上传 XHR 与 `/api/logout`）必须携带匹配的 `X-CSRF-Token` 请求头并通过同源检查；旧库已有 `csrf_token IS NULL` 会话在首次 `/api/me` 时自动补发令牌，不强制踢出旧登录态。匿名 `/public/*` 与 `/share/*` 保持免登录。
2. **内存滑动窗口登录限速**：内置线程安全且内存有界（`MAX_KEYS=4096` 自动淘汰）的 `LoginRateLimiter`，默认单 `(IP, username)` 5 分钟内连续失败 5 次触发 60 秒短期冷却（阶梯上限 300 秒），单 IP 全用户名 15 次触发冷却；登录成功即清除对应失败计数；返回 HTTP `429` 与 `Retry-After`。通过环境变量可配置参数以便隔离测试。
3. **分层安全响应头**：统一附加 `X-Content-Type-Options: nosniff`、`X-Frame-Options: DENY` 与 `Permissions-Policy`；`/share/*` 与 `/public/*` 发送 `Referrer-Policy: no-referrer`；`/share/*` 启用严格零脚本 CSP（`default-src 'none'; style-src 'unsafe-inline'; img-src 'self' data:; base-uri 'none'; form-action 'none'; frame-ancestors 'none'`）；SPA 首页启用不含 `'unsafe-eval'` 的 CSP（`default-src 'self'; script-src 'self' 'unsafe-inline'; ...; frame-ancestors 'none'; object-src 'none'`），并如实记录 `'unsafe-inline'` 待未来静态脚本抽离后进一步收紧。

## 兼容与回滚影响

- 旧数据库可通过幂等迁移自动升级；所有既有公开分享链接和 Cookie 属性保持兼容。
- 直接调用写接口的自动化测试需在请求头附加 `X-CSRF-Token`（可从登录响应或 `dx_csrf` Cookie 读取）。
