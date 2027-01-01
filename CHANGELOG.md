# Changelog

本项目采用 `v主版本.次版本.补丁版本` 版本进位规则：次版本达到 `9` 后，下一次功能升级直接进位主版本并归零次版本（例如 `v1.9.1 -> v2.0.0`），同时保持对历史数据库、文件实体、账号与分享链接的向后兼容。

## [v2.1.0-rc.2 (Unreleased Local Candidate)] - 2027-01-01

> 在 `v2.1.0-rc.1` 基础上完成四项专项加固与真实公网 1 GiB 端到端验收，已创建本地冻结基线 `freeze/dx-wp-v2.1.0-rc2-accepted`；暂未推送远程仓库或发布正式 Release。

### 密钥与分享生命周期解耦（ADR-0023）
- 修复禁用用户时误清空 `files/folders` 的 `is_public` 与 `share_token` 问题：禁用与到期改为实时动态暂停对外访问，重新启用或延长有效期后原有效分享自动恢复；禁用期间管理员显式撤销的分享保持永久撤销；已吊销会话永不复活。
- 明确重置普通用户登录密钥仅吊销旧密钥与旧登录会话，不影响原有文件、目录、分享 Token、统计、限额与图床地址。
- 将 `/assets/v21_ui.*` 与 `/assets/dxwp.py` 调整为 `Cache-Control: no-cache`，网盘公开下载调整为 `no-store`，避免版本升级或分享撤销命中旧缓存。

### 公网大文件传输与 API/CLI 完备化
- `client/dxwp.py`（`2.1.0-rc.2`）升级为持久 HTTP/1.1 Keep-Alive 连接复用（1 GiB 128 分片实测仅建立 `1` 条 TLS 连接）、`256 KiB` 流式缓冲、默认 `8 MiB` 分片、新增 `--skip-existing` 幂等跳过与 `rename` / `mv` / `share` / `cancel` 子命令。
- 新增 `POST /api/v1/folders/{id}/share` 并同步更新 `docs/openapi.yaml`。
- 完成真实公网 1 GiB（`1,073,741,824 B`）三端传输（开发机公网 HTTPS 上传 `9.65 MiB/s` / `80.93 Mbps` -> 独立测试机落盘 -> Windows 真实 Chrome 下载 `1.60 MiB/s` / `13.44 Mbps` -> 三端独立 SHA-256 100% 一致）以及 30% 客户端中断、70% 受控断网自动重试、测试机 `r2-drive` 重启恢复、Chrome 1 GiB 暂停/继续/刷新重选/取消释放空间专项验收。

### 备份可靠性与全量历史回归归档
- 加固 `tools/dxwp_backup.py`：恢复时强制清空旧 `sessions` 表防止旧会话复活、新增 `SIGTERM` 清理钩子、root 首建 `.dxwp-write.lock` 属主镜像、只读目录权限位拦截与临时快照空间检查；通过全部 18 项 A–R 异常与并发恢复场景及 3 种压缩模式资源基准。
- 将历史遗漏的 `tests/round2_acceptance.mjs` 与 `tests/human_click_audit.mjs` 去硬编码、加生产护栏并归档入 Git，补齐 `tests/test_v21_rc2_hardening.py`；全量 23/23 Python 单元/集成测试与 7/7 Playwright 回归（含 Firefox/WebKit）全部通过。

## [v2.1.0-rc.1 (Unreleased Local Candidate)] - 2027-01-01

> 本地开发与独立测试机验收完成，已创建本地冻结基线 `freeze/dx-wp-v2.1.0-local-accepted`；暂未推送远程仓库或发布正式 Release。

### 架构与低资源优化
- 拆分 `dxwp/` 核心模块包（配置、数据库、安全、有界 HTTP 服务、认证、分片存储、用户管理 API、`/api/v1` REST API），保留 `app.py` 兼容入口与零新增服务端依赖。
- 启用 `BoundedThreadingHTTPServer`（默认 `max_workers=16`、`max_queue=64`、`socket_timeout=30s`）与 `deploy/r2-drive.service` / `install.sh` 内存及 I/O 护栏（`MemoryHigh=384M`、`MemoryMax=512M`、`TasksMax=64`、`IOWeight=50`）。
- 1 GiB 不可压缩随机文件低内存压测实测：峰值 RSS `38.25 MB`（空闲 `28.05 MB`）、Swap 增量 `0.0 MB`、并发上传期间浏览延迟均值 `4.11 ms`、磁盘放大倍数 `1.001×`。

### 多用户、密钥认证与默认私密
- SQLite 非破坏式升级至 Schema v5（`schema_migrations` `[1,2,3,4,5]`）：扩展 `users` 表支持 `api_key_hash`/`api_key_prefix`/`note`/`quota_bytes`/`expires_at`/`disabled`/`last_used_at`/`api_key_rotated_at`，新增 `folders.is_public`（历史目录自动回填 `=1`）及 `upload_sessions` 表。
- 新增 `POST /api/login/key` 密钥登录、`/api/admin/users*` 管理员用户管理接口与 `X-Target-User` 跨用户视角操作。
- 新建网盘文件与目录默认私密；历史 `v2.0.0` 公开文件与公开目录保持兼容，且旧公开目录自动过滤其中的私密文件；禁用/过期/删除用户立即令会话、密钥与历史分享失效。

### 大文件断点续传、AI API 与官方 CLI
- 新增 `/api/drive/uploads*` 与 `/api/v1/*`（含 `/api/v1/uploads*`）单文件顺序偏移量断点续传协议，支持流式 SHA-256 校验、原子 `os.replace` 落盘、服务重启续传、过期清理与用户配额/全局磁盘预留保护。
- 新增 OpenAPI 3.1 规范 [docs/openapi.yaml](docs/openapi.yaml) 与零依赖 Python 3.9+ 官方 CLI [client/dxwp.py](client/dxwp.py)（同时由 `/assets/dxwp.py` 提供在线下载）。

### 前端界面与备份/巡检工具
- 新增 `web/v21_ui.css` 与 `web/v21_ui.js`：登录页「账号登录 / 密钥登录」切换、仅管理员可见的「用户管理」（桌面表格 + 移动端卡片 + 搜索 + 快捷新建）、显式跨用户管理横幅、一次性密钥弹窗与「复制 AI 使用说明」（不含完整密钥）、浏览器大文件分片上传暂停/继续/取消与刷新恢复横幅。
- 优化 `tools/dxwp_backup.py` 支持同文件系统硬链接流式快照（1 GiB `--compression none` 持 `LOCK_EX` 仅 `9.2 ms`）、`--compression none|fast|default`、备份嵌套路径拒绝、并发备份锁与 `os.nice(10)`（严格手动）。
- 扩展 `tools/dxwp_audit.py` 新增多用户状态与分片上传孤儿临时文件巡检项。

## [v2.0.0] - 2026-12-30

### 完整源码审计与稳定性修复（第一轮）
- 补齐 `PATCH /api/drive/folders/root`、`PATCH /api/drive/folders/root/public` 与 `PATCH /api/image-host/folders/root` 的 400 边界保护；`delete_folder`/`delete_image_host_folder` 改为 `BEGIN IMMEDIATE` 原子校验与删除。
- `read_json()` 拒绝非对象 JSON、`clean_name()` 拒绝非字符串；`/public/` 补齐显式 `GET/HEAD` 405 门禁；登录密码比对改为 `hmac.compare_digest`。
- 修复前端残留 `S.error`、上传后顶栏统计局部同步、重复选择同一文件、移动弹窗冲突下拉状态保留、`Escape` 关闭限额弹窗、防重复提交、图床剪贴板回退及移动端登出抽屉锁。
- 消除 `tests/test_app.py` 下载统计测试时序竞态。

### 分享可靠性加固（第二轮）
- 修复已公开文件/目录重复 `PATCH {isPublic:true}` 意外轮换有效 `share_token` 的缺陷（保持幂等；私密再公开仍生成新 Token 且不复活旧链接）。
- 增加分享并发防重入锁、URL 前缀校验与剪贴板失败真实报错，容忍复制带入的首尾空白，并为失效/私密分享页提供友好 404/403 HTML。
- 完整保留四类历史公开与分享路径：`/public/<token>`、`/public/<token>/<filename>`、`/share/<token>`、`/share/folder/<token>`。

### `dx-wp` 品牌升级与全站视觉统一（第三轮）
- 全站展示品牌统一为严格小写 `dx-wp`（新增本地 `/favicon.svg` 与线性 SVG 品牌徽标，保留 `R2_DRIVE_SITE_NAME` 自定义能力）；运行层（`torr9522/r2drive`、`r2-drive`、`/opt/r2-drive`、SQLite 与 API）保持 100% 兼容。
- 建立统一设计系统（`docs/DESIGN_SYSTEM.md`），全站采用 `24×24` 本地内联线性 SVG（零外部 CDN、零 Emoji 操作图标），桌面文件操作按「组织 | 分享与下载 | 编辑 | 危险」4 组细竖线分隔（`>=1680px` 展示短中文文字标签）。
- 修复桌面端（`>=921px`）`.mobile-header` 双顶栏重复、长文件名/长 MIME 省略防溢出、图床图片模式紧凑网格与列表模式防重叠、移动端 `36×36px` 触控区及居中对齐。
- 重构单文件分享页、文件夹分享页与分享异常页，引入中文文件类型显示、`100dvh` 消除单屏多余纵向滚动条；登录页新增密码显隐切换与输错密码保留用户名。
- 升级流量限制弹窗支持 `B / KB / MB / GB` 自适应精确回显与字节保存。

### 安全加固（第四轮）
- 新增会话绑定 CSRF 防护（`sessions.csrf_token` + `X-CSRF-Token` + `dx_csrf` + `Origin`/`Referer`/`Sec-Fetch-Site` 同源校验），旧会话首次 `/api/me` 自动无感升级。
- 新增内存有界线程安全登录失败限速（HTTP `429` + `Retry-After`，按 `(IP, username)` 与单 IP 双桶冷却，不引入 Redis 且不跨 IP 锁死管理员）。
- 仅信任回环/内网可信代理或 `R2_DRIVE_TRUST_PROXY=1` 的 `X-Forwarded-*` 请求头；新增分层安全响应头与 CSP（分享页严格零脚本 CSP + `Referrer-Policy: no-referrer`）。

### 文件管理同名规则统一（第四轮）
- 统一文件夹创建（409）、文件/文件夹重命名（409，自命名幂等，保留弹窗输入）与文件上传冲突处理（后端支持 `cancel`/`skip`/`rename`/`auto_rename`，前端提供「同名文件冲突」弹窗及批次同选）。
- 绝不静默覆盖，完整兼容历史数据库已有重名记录；清理新建图床目录冗余 `share_token`。

### 数据维护、并发一致备份与共存安装（第四轮 & v2.0.0）
- 新增事务化幂等 `schema_migrations` 表与 `PRAGMA user_version = 4`。
- 新增严格只读 13 项巡检工具 `tools/dxwp_audit.py`。
- 新增手动全量备份与安全恢复工具 `tools/dxwp_backup.py`（SQLite Online Backup API + 跨进程 `fcntl.flock` 点时间一致性快照 + 全文件 SHA256 清单 + 默认拒覆非空目录 + 路径重写，不启用自动定时备份），通过 Scenarios A–K 并发写入与空白灾难恢复实测。
- 增强 `install.sh` 共存保护：支持 `R2_DRIVE_SKIP_CADDY=1`、非破坏性 80/443 与 `APP_PORT` 冲突预检、自定义端口/站名渲染至 systemd、已运行 Caddy 平滑 `reload` 以及 `tools/` 编译校验。

### 测试覆盖与已知限制
- 已通过：16/16 隔离 HTTP/SQLite/灾备/并发一致性单元测试、8 套 Playwright 跨浏览器套件（Chromium、Firefox 135、Playwright WebKit 18.4）、Windows 桌面真实 Google Chrome 159（桌面 + 390×844 移动触摸模拟）及独立 Debian 12 HTTPS 实机验收（页面错误均为 0）。
- 未覆盖：物理 iPhone / Android 手机真机 Chrome & Safari（`NOT_TESTED_NO_DEVICE`，不以模拟替代真机）；SPA CSP 暂保留 `'unsafe-inline'`（已禁用 `'unsafe-eval'`）。

## [v1.9.1] - 2026-10-30
- 修复 `[hidden]` 被组件样式覆盖导致的误显空状态、补齐移动端网盘 Action Sheet 分享入口、为文件夹分享页增加每文件独立下载按钮。

## [v1.9.0] - 2026-10-30
- 新增分组手动排序（SortableJS 1.15.7 MIT）、网盘与图床通用单项/批量移动、同名冲突策略与循环防护。

## [Unreleased - v2.1.0-rc.4] - 2027-01-01（本地候选验收，未发布）

### Added
- **API 根地址公开操作文档与 OpenAPI 3.1**（[ADR-0026](docs/decisions/ADR-0026-api-root-docs-pure-key-env-and-ai-onboarding.md)）：
  - 新增 `dxwp/api_docs.py`：`GET/HEAD /api/v1` 与 `/api/v1/` 默认返回面向 AI 与开发者的 UTF-8 Markdown 文档，`?format=json` 返回机器可读发现清单；同步提供用户级公开 `GET /api/v1/openapi.yaml`、`GET /api/v1/openapi.json` 及 `GET /api/v1/llms.txt`。
  - 实施严格匿名只读白名单，所有私有业务接口维持独立 Bearer 认证与账号/归属校验。
- **纯密钥 ENV 文件下载与极简双模式 AI 接入提示词**：
  - 新增管理员受保护接口 `GET /api/admin/users/<id>/key.env`（`no-store`、`noindex`、安全文件名与 Windows 保留名过滤、RFC 5987 中文文件名），输出严格为 UTF-8 无 BOM 原始 Key（无变量名、无换行、无空格）；支持 1 字符用户名（如 `a` → `a.env`）。
  - 用户管理界面新增 `[⬇ ENV]` 按钮与紧凑 `[AI接入]` 下拉菜单，提供「ENV 文件模式（不含明文 Key）」与「直接 Key 模式（含敏感 Key）」极简提示词（末行固定 `下面是我的要求：`），并保留复制 API 地址与旧版 CLI 完整配置。
- **REST API 与 CLI 增强**：
  - `POST /api/v1/upload` 支持通过 `multipart/form-data` 表单字段传递 `path` / `sha256` 及 `conflictPolicy=fail`。
  - `client/dxwp.py`（`2.1.0-rc.4`）新增 `--url` 与 `--key-file` 支持纯密钥文件，保留旧版 `--config`/`--profile` 兼容，并通过 Linux 与 Windows 便携 Python 实测。
- **单归档完整迁移备份与自动恢复**（[ADR-0027](docs/decisions/ADR-0027-single-archive-full-migration-backup.md)）：
  - `tools/dxwp_backup.py backup --mode full` 在同一写锁快照内自动打包 `secrets/master.key`（输出 `0600` 敏感归档）；`restore --archive <归档>` 在暂存区先验证全部哈希与密文解密，再自动恢复数据与内部主密钥，无需额外提供 `--master-key-file`。
- **测试与脚本入库**：新增 `tests/test_v21_rc4_ai_integration.py` 与参数化脱敏浏览器脚本 `tests/browser/rc4_chrome_30point_acceptance.mjs`。

### Fixed
- 修复 `app.py` 路由未匹配无尾斜杠 `/api/v1` 及 `send_bytes()` 缺少可选 `headers` 参数与状态码兼容的问题。
- 修复 `dxwp/admin_api.py` 缺少模块顶层 `import re` 的问题。

## [Unreleased - v2.1.0-rc.3] - 2027-01-01（本地候选验收，未发布）

### Added
- **可查看与随时复制普通用户访问密钥**（[ADR-0024](docs/decisions/ADR-0024-encrypted-viewable-user-api-keys.md)）：
  - 新增 `dxwp/keystore.py`：基于 `cryptography` `AESGCM`（256-bit + 96-bit Nonce + AAD 绑定 `user_id` 与 `api_key_hash`）加密保存普通用户访问密钥，独立主密钥默认位于 `<data_dir>/secrets/master.key`（目录 `0700`、文件 `0600`），支持 `R2_DRIVE_MASTER_KEY_FILE` / `R2_DRIVE_MASTER_KEY` 并内建防静默覆盖保护。
  - 数据库升级至 Schema v6（`users.api_key_encrypted`、`users.api_key_key_id`），完整兼容历史仅存摘要的用户且不自动重置。
  - 新增管理员受保护接口：`GET /api/admin/users/<id>`（单用户元数据，不含明文密钥）、`GET /api/admin/users/<id>/key`（`no-store` 按需读取密钥与完整配置）、`POST /api/admin/users/<id>/backfill-key`（摘要精确比对后补录密文）。
  - 用户管理界面新增默认掩码密钥条、inline「查看/隐藏」、一键「复制密钥」、一键「复制配置（含敏感密钥）」、与不含密钥的「AI说明」分离，以及独立的重置密钥二次确认弹窗 `#resetKeyModal`。
  - `tools/dxwp_backup.py` 新增 `export-master-key` 与 `restore --master-key-file`，普通数据归档排除 `secrets/` 目录；`tools/dxwp_audit.py` 新增只读 `masterKey` 状态巡检段。
- **全站 History API 状态保持、多标签页隔离与局部刷新**（[ADR-0025](docs/decisions/ADR-0025-history-api-state-routing-and-multitab-isolation.md)）：
  - 引入干净无敏感信息的 SPA URL 路由（`/drive`、`/drive/folders/<id>`、`/images`、`/images/folders/<id>`、`/users`、`/users/<uid>/drive[/folders/<id>]`、`/users/<uid>/images[/folders/<id>]` 及 `?q=`、`&view=`），全面支持 F5 刷新保持当前用户/目录/搜索/视图模式、浏览器前进后退与复制链接新标签恢复。
  - 4 个及以上标签页同时浏览管理员自己、用户 A、用户 B 与用户管理时彻底隔离，滚动位置保存在标签页级 `sessionStorage`。
  - 网盘与图床工具栏新增统一 SVG 风格「刷新」按钮（`localRefresh()`），仅局部更新当前目录列表、统计、配额条与面包屑，保持滚动与上传任务并防止并发重复点击。
  - 引入单调 `_navSeq` + `AbortController` 取消过期导航请求，杜绝旧响应覆盖新页面状态。
  - `client/dxwp.py` 升级至 `2.1.0-rc.3`，为 `upload` / `resume` 新增 `--rate-limit` 可选限速参数。

### Fixed
- 修复前端 `api()` 未在异常对象上附加 `err.status` 与 `err.code` 的缺陷（同时修复分片上传 `409` 同名冲突检测与结构化异常回退）。
- 修复 `v21_ui.js` 中 `_revealedKeys` 误声明在 `logout()` 作用域内及 `mk-warn-banner` 误置于 `initForm` 的缺陷。
- 修复 `submitLogin` / `submitInit` 登录后未立即同步 `S.userId` 与配额信息的缺陷，并确保切换不同身份登录不继承上一身份的私有 URL。
- 修复重命名/删除/切换公开状态后页面滚动位置跳回顶部、用户搜索框重绘失焦，以及桌面端密钥操作条换行与移动端深层路径面包屑被裁切等全站交互细节。

