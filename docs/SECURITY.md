# 安全模型

## 已有控制

- **密码与认证**：PBKDF2-HMAC-SHA256 210000 次与每用户随机 salt，`hmac.compare_digest` 恒定时间比对；Session 数据库只存 Token SHA-256，Cookie 具备 `HttpOnly`、`SameSite=Lax`，受信任 HTTPS 代理下附带 `Secure`。
- **会话绑定 CSRF 防护**（ADR-0017）：`sessions.csrf_token` 与当前会话绑定；所有认证态状态变更请求（`POST/PUT/PATCH/DELETE`，含上传 XHR 与 `/api/logout`）均校验 `X-CSRF-Token` 请求头，并结合 `Sec-Fetch-Site` 与 `Origin`/`Referer` 同源校验。旧库已有无令牌会话在首次 `/api/me` 时自动平滑补发，不强制下线；公开 `/public/*` 与 `/share/*` 保持免登录。
- **登录失败限速**：内置线程安全、内存有界（`MAX_KEYS=4096`）的滑动窗口 `LoginRateLimiter`。默认单 `(受信任来源 IP, 用户名)` 5 分钟内失败 5 次触发 60 秒短期冷却（阶梯上限 300 秒，登录成功即清除），单 IP 全用户名 15 次触发冷却；返回 HTTP `429` 与 `Retry-After`，避免单一异常来源导致其他正常 IP 的管理员被永久封禁。
- **可信反向代理边界**：`origin()`、`forwarded_proto()`、`cookie_header()` 与 `client_ip()` 仅在请求来自本机回环/内网代理或显式设置 `R2_DRIVE_TRUST_PROXY=1` 时信任 `X-Forwarded-*` 头，防止公网直连伪造分享链接域名或来源 IP。
- **分层安全响应头与 CSP**：统一输出 `X-Content-Type-Options: nosniff`、`X-Frame-Options: DENY`、`Permissions-Policy`；`/share/*` 与 `/public/*` 使用 `Referrer-Policy: no-referrer` 防止分享 Token 通过 Referer 外泄；`/share/*` 执行严格零脚本 CSP（`default-src 'none'`），SPA 执行不含 `'unsafe-eval'` 的 CSP（`frame-ancestors 'none'; object-src 'none'`）。
- **权限、隔离与输入校验**：私有 API 绑定当前用户并按 `drive`/`image_host` 分类隔离；`/public/` 仅允许 `GET/HEAD`（其他方法 405）；参数化 SQL；名称拒绝路径分隔符与 NUL；图床同时校验扩展名、MIME 与文件头并拒绝 SVG inline；上传与 JSON 大小上限及失败实体自动清理。
- **运行环境隔离**：systemd 专用非 root `r2-drive` 用户、严格文件系统保护、私有临时目录与 `0077` umask；Caddy 终止 TLS。

## 边界和限制

- **SPA 内联脚本与 CSP**：单文件 SPA 仍使用内联 `<script>` 与事件属性，因此 SPA 的 CSP 当前包含 `script-src 'self' 'unsafe-inline'`（已禁用 `'unsafe-eval'` 与外域脚本）；彻底移除 `'unsafe-inline'` 需未来抽离静态脚本与事件委托。
- **其他边界**：Session 最长 30 天，尚无「退出所有设备」界面、审计日志、MFA 或病毒扫描；`ThreadingHTTPServer` 必须置于 Caddy 反向代理之后监听回环地址；分享 Token 等同公开访问凭证，禁止写入公开日志、Git 或 Issue。

## 密钥和数据纪律

禁止提交密码、密码哈希、Session/Cookie、CSRF Token、API Token、SSH 密钥、TLS/ACME 私钥、数据库、真实文件、生产日志和 `.env`。文档只写变量名与占位符。发布前须执行工作树与完整 diff 的敏感模式扫描并人工复核。
