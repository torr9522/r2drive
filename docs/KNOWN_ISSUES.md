# 已知问题与后续工程积压

`v1.9.1` 已通过 Chromium、Playwright WebKit、Debian 12 测试机和生产原地升级验收；开发分支 `codex/dx-wp-design-system` 已在独立测试机完成第三轮 `dx-wp` 品牌、设计系统、分享页重构与多浏览器回归。下列已修复但未正式发布项、未覆盖环境与后续独立工程事项均如实记录，不隐藏风险。

## 已在开发分支修复、待正式合并发布

- **下载统计测试时序敏感**（`9d982c8`）：`tests/test_app.py` 的 `test_02` 已改为有界轮询；正式 `v1.9.1` Tag 仍为旧断言。
- **桌面端 `.mobile-header` 双顶栏重复**（`ee474a0`、`6ac5ef1`）：`>=921px` 强制隐藏 `.mobile-header`、`<=920px` 隐藏桌面 `<header>`，并固定桌面 `<header>` DOM 顺序在前，已通过 `919/920/921/922px` 全边界验收。
- **分享页面多余纵向滚动条**（`344be30`）：单文件/文件夹/错误分享页改用 `border-box` + `100dvh`，桌面与移动端单屏内容无多余滚动条。
- **小额流量限制回显精度丢失**（`ee474a0`）：流量限制弹窗支持 `B / KB / MB / GB` 自适应最适单位回显与精确字节保存，小额非零限额不再四舍五入归零。
- **反向代理头可信来源边界**（`27d61a3`）：`origin()` 与 `cookie_header()` 仅在请求来自本机回环（`127.0.0.1`/`::1`）或显式设置 `R2_DRIVE_TRUST_PROXY=1` 时信任 `X-Forwarded-*`。
- **`/public/` 方法门禁与恒定时间密码比对**（`c52b2d5`）：非 `GET/HEAD` 返回 405，登录比对改用 `hmac.compare_digest`。

## 未覆盖环境

- **真实 iPhone / macOS Safari 硬件**：Playwright WebKit 18.4 模拟测试已通过（含 `ui_regression_acceptance.mjs` 与 `round3_dxwp_acceptance.mjs`），但**不能替代真机 iPhone Safari 验收**；尤其是系统剪贴板权限弹窗、真机地址栏收起/展开与 Safari 下载体验仍需真机复核。
- **Python 3.13**：未做实机验收；仅通过移除 `cgi` 和依赖兼容声明处理。
- **高并发、压力、长时间运行和大规模故障注入**：尚未执行；单目录接近 5000 项排序上限的性能尚未压测。
- **既有部分浏览验收脚本清理**：`tests/browser_acceptance.mjs` 与 `tests/file_management_acceptance.mjs` 仍不自动清理夹具，必须仅对可丢弃测试环境运行（新增 `tests/dx_wp_design_acceptance.mjs` 与 `tests/ui_regression_acceptance.mjs` 已自带清理）。

## 后续独立工程事项（现状、影响、成熟方案与建议顺序）

下列事项涉及架构边界、安全模型或业务规则变化，本轮不在视觉升级中擅自改动，按建议实施顺序登记如下：

| 优先级 | 事项 | 现状与影响 | 成熟方案 |
|---|---|---|---|
| 1 | **CSRF 防护** | 认证仅依赖 `SameSite=Lax` Cookie，无显式 CSRF Token；同站子域或非标准客户端存在跨站状态变更风险。 | 引入 Double-Submit Cookie 或基于 Session 绑定的 `X-CSRF-Token` 请求头校验，前端 `api()` 自动注入，保持公开 `/public/`、`/share/` 免校验。 |
| 2 | **登录限速与锁定** | `/api/login` 无 IP/账号维度速率限制，公网暴露时存在暴力破解风险。 | 在后端增加内存滑动窗口令牌桶（按受信任来源 IP 与用户名双维度限速，返回 `429 Retry-After`），并配合 Caddy/fail2ban 规则文档。 |
| 3 | **CSP 与内联脚本兼容** | 单文件 HTML 使用大量内联 `<script>`、`onclick="..."` 与 `<style>`，尚无 Content-Security-Policy 头，XSS 纵深防御不足。 | 第一步抽离事件绑定为 `addEventListener` 委托并分离静态 JS/CSS 端点，第二步启用 `script-src 'self'` 或 per-request nonce 的严格 CSP。 |
| 4 | **同名规则统一评估** | 创建文件夹、上传文件与重命名当前允许同目录重名，而移动操作会检测冲突（中止/自动重命名/跳过），用户预期存在细微不一致。 | 先明确产品规则（维持允许重名 vs 统一自动重命名 `name (1).ext`），编写 ADR 确认是否影响既有批量上传工作流后再统一实施。 |
| 5 | **SQLite 关联完整性与 Schema 版本管理** | 无 `schema_migrations` 版本表，也未开启 `PRAGMA foreign_keys=ON` 外键约束，依赖代码事务维持父子引用一致。 | 引入显式 `schema_version` 迁移表与幂等迁移脚本，在离线备份校验通过后逐步补齐外键或启动自检。 |
| 6 | **孤立存储文件检查与备份恢复工具** | 无内建 CLI 用于扫描 `storage/` 孤立实体或执行一致性热备/恢复演练。 | 新增独立只读巡检脚本（比对 `files.storage_path` 与磁盘实体，默认只报告不删）与基于 SQLite Online Backup API 的手动备份/恢复命令（不擅自开启定时任务）。 |
| 7 | **图床目录未使用的 `share_token`** | `create_image_host_folder()` 仍写入 `share_token` 列（安全无越权，因 `/share/folder/` 严格过滤 `category='drive'`），但字段语义冗余。 | 经评估不破坏旧数据迁移后，新图床目录可置 `NULL` 或保持兼容不暴露。 |
| 8 | **`app.py` 模块化拆分** | 单文件已达 ~2170 行，阅读与局部维护成本上升。 | 在保持零前端构建链和单虚拟环境部署前提下，另立 ADR 将 `app.py` 拆分为 `db.py`、`routes_*.py`、`templates/` 与 `static/`，同步更新 `install.sh` 与 systemd 入口。 |
| 9 | **历史生产「分享链接错误」证据缺口** | 此前用户反馈的生产历史「分享链接错误」尚未取得原始失败 URL，且未连接生产机核查配置；代码层已修复可复现的 Token 意外轮换、空白容忍与代理头边界。 | 若生产后续再次复现，获取脱敏 URL 路径、HTTP 状态码与响应头后对照 Caddy 日志精准复查。 |

这些限制不得在发布说明中隐藏。修复后要同步本页、测试文档和 `docs/CURRENT_BASELINE.md`。
