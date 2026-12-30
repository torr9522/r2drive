# Changelog

本项目采用 `v主版本.次版本.补丁版本` 版本进位规则：次版本达到 `9` 后，下一次功能升级直接进位主版本并归零次版本（例如 `v1.9.1 -> v2.0.0`），同时保持对历史数据库、文件实体、账号与分享链接的向后兼容。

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
