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

## v2.1.0-rc.1 多用户与密钥安全模型

- **密钥熵与存储**：普通用户访问密钥格式为 `dxwp_sk_<43位url-safe随机串>`（256 位密码学随机熵），数据库仅保存 SHA-256 十六进制摘要与前 12 位前缀，完整密钥仅在创建或重置时返回一次。
- **AI 说明脱敏**：`GET /api/admin/users/<id>/ai-prompt` 与前端「复制 AI 使用说明」仅输出站点地址、用户名、CLI 下载与环境变量占位符，严禁包含完整密钥。
- **跨用户隔离**：所有文件、目录、图床、上传会话、统计与配额查询均强制带 `user_id` 边界；普通用户传入 `X-Target-User` 或访问 `/api/admin/*` 一律拒绝 `403`。
- **防资源耗尽**：支持单用户 `quota_bytes` 硬配额（含在途分片预留字节）与全局磁盘安全预留 `max(512 MiB, 总容量 5%)`；`BoundedThreadingHTTPServer` 限制最大工作线程数与队列长度，防止并发请求打爆低内存 VPS。

### v2.1.0-rc.2 凭据与会话安全补充

- 重置用户访问密钥与禁用/到期均立即删除 `sessions` 表记录并取消在途分片上传；禁用/到期期间所有公开分享实时阻断（`404`），重新启用或延期后不复活历史会话。
- 备份恢复工具 `tools/dxwp_backup.py restore` 强制清空 `sessions` 表，避免历史备份回滚复活已登出或已撤销的会话。

## v2.1.0-rc.3 密钥加密保存与前端路由安全

1. **认证加密与独立主密钥**：
   - 普通用户访问密钥采用 `cryptography.hazmat.primitives.ciphers.aead.AESGCM`（AES-256-GCM，随机 96-bit Nonce，AAD=`dxwp:user-api-key:v1:{user_id}:{api_key_hash}`）落库，独立主密钥保存在 `<data_dir>/secrets/master.key`（目录 `0700`、文件 `0600`），严禁硬编码或提交 Git。
   - 仅管理员可调用 `GET /api/admin/users/<id>/key` 按需解密单条密钥；响应头强制 `Cache-Control: no-store, no-cache, must-revalidate`、`Pragma: no-cache`、`X-Robots-Tag: noindex`。普通用户调用返回 `403`。
   - `/api/admin/users` 列表接口与 `GET /api/admin/users/<id>` 永不返回明文密钥；前端查看后的明文仅暂存内存 `Map`，严禁写入 `localStorage` / `sessionStorage`，切换视图或登出即清空。
   - 主密钥缺失时触发防覆盖保护（拒绝静默生成新主密钥），普通 API 摘要认证仍可正常提供服务。
2. **URL 状态安全与跨用户隔离**：
   - 浏览器地址栏仅承载视图路径、稳定 `userId` / `folderId` 与非敏感查询参数（`q`/`view`/`sort`），入口自动剥离 `key`/`apiKey`/`token`/`password`/`cookie`/`secret`/`auth` 等敏感参数。
   - 站内路由仅作为 UI 导航提示，所有数据读写与跨用户管理均由服务端会话与 `resolve_target_user()` 强制校验权限。
   - 登出时清空地址栏路径与标签页级 `sessionStorage`，不同身份重新登录绝不继承原身份私有目录。

## v2.1.0-rc.4 匿名文档边界、纯密钥 ENV 与完整迁移归档安全

1. **匿名只读白名单隔离**：仅 `GET/HEAD` 访问 `/api/v1`、`/api/v1/`、`/api/v1/openapi.yaml`、`/api/v1/openapi.json`、`/api/v1/llms.txt` 可免登录读取；文档内绝不输出管理员接口、真实用户名、密钥、内部存储路径或数据库信息，且不拼接访客输入。其余所有 `/api/v1/*` 私有接口均在认证入口强制验证 Bearer 密钥、用户启用/到期状态与数据归属。
2. **纯密钥 `.env` 下载安全**：仅管理员通过 `GET /api/admin/users/<id>/key.env` 按需流式返回，不在磁盘生成公开临时文件，强制 `Cache-Control: no-store` 与 `X-Robots-Tag: noindex`；用户名经单段文件名净化与 Windows 保留设备名防护，杜绝路径穿越。
3. **完整迁移备份敏感分级**：`--mode full` 归档包含用户数据与 `secrets/master.key`，默认权限 `0600`，严禁进入 Git、公开目录或公共仓库；恢复前在隔离暂存区校验全量 SHA-256 与密文可解密性，校验失败拒绝覆盖目标目录且绝不静默生成新主密钥。


## v2.2.0 安全边界补充
- `/api/admin/settings/storage` 严格要求管理员会话 + CSRF Token；普通用户返回 `403`，Bearer Key 无法访问管理员设置接口。
- 运维显式设置的 `R2_DRIVE_MAX_UPLOAD_BYTES` 作为硬上限生效，无法被管理员 UI 绕过；非法环境变量值启动快速失败。
- 单次 multipart 直传在 `parse_form()` 落盘前即执行 `Content-Length` 预检，避免未授权或超限大请求撑爆 `/tmp`。
