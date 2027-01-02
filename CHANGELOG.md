# Changelog

本项目采用 `v主版本.次版本.补丁版本` 版本进位规则：次版本达到 `9` 后，下一次功能升级直接进位主版本并归零次版本（例如 `v1.9.1 -> v2.0.0`），同时保持对历史数据库、文件实体、账号与分享链接的向后兼容。

## v2.2.0 (2027-01-02)

### 核心升级
- **默认不限制单文件大小**：取消默认 10 GiB 固定上限；`R2_DRIVE_MAX_UPLOAD_BYTES` 未设置或为 `0` 时表示不限制，显式设为正整数时作为运维级硬上限，非法值启动即报错。
- **统一动态容量管理（Schema v7）**：新增 `app_settings` 表持久化管理员单文件限制；`dxwp/storage.py` 统一实现 `compute_upload_capacity()` 与 `check_upload_capacity()`，每次动态读取 `shutil.disk_usage(BASE_DIR)`，实时扣除安全预留（默认 `max(512 MiB, 5%)`）与并发上传未落盘余量。
- **管理员「存储设置」界面（`/settings/storage`）**：新增仅管理员可见的侧边栏与移动端抽屉入口，提供服务器磁盘概况、dx-wp 占用拆分与免重启即时生效的单文件大小限制配置，完整支持刷新、浏览器前进后退与权限隔离。
- **分片上传与直传保护解耦**：单次 multipart 直传新增独立技术保护上限 `R2_DRIVE_MAX_DIRECT_UPLOAD_BYTES`（默认 256 MiB，含 1 MiB 表单头余量，落盘前预检）；大文件通过 `/api/v1/uploads` 与 `/api/drive/uploads` 恒定 O(1) 内存流式分片续传，新增 `Upload-Chunk-SHA256` 服务端校验与 `ENOSPC` 回滚（507）。
- **API、文档与 CLI 同步**：更新 `/api/v1/` 公开 Markdown/JSON 文档、OpenAPI 3.1 与 `client/dxwp.py`（`2.2.0`，默认 `--timeout 300`），精确区分单文件上限 / 用户配额 / 服务器磁盘余量不足。
- **兼容性与安装修复**：修复 `install.sh` 自定义 `R2_DRIVE_APP_DIR` 下 `verify_service()` 校验失败问题；所有 multipart 入口兼容 Debian 11 Python 3.9 `python-multipart 0.0.20` 缺少 `File.content_type` 的情形。

## [v2.1.0] - 2027-01-02

> 经过 `v2.1.0-rc.1` 至 `v2.1.0-rc.4` 连续研发、1 GiB 公网三端传输实测、4 轮无历史上下文独立黑盒 AI 验收以及统一「密钥管理」弹窗 34 项真实 Chrome 验收后正式发布；完整兼容 `v2.0.0` 无损原地升级（Schema `v4 -> v5 -> v6`）。

### 统一密钥管理弹窗与用户管理列表重构
- 简化桌面端用户管理列表：移除用户名下方常驻的掩码密钥条与重复内联按钮，仅保留简短无敏感状态标识（`密钥已设置` / `历史密钥` / `暂不可查看`）；右侧操作栏统一整理为 `[网盘] [图床] [密钥管理] | [编辑] [禁用/启用] [删除]`，移除重复的独立 `AI接入` 菜单与无文字重置图标。
- 优化移动端用户卡片：保留 `网盘`、`图床`、`密钥管理`、`更多`（收纳编辑/禁用/删除）四个触控按钮，在 `375/390/430px` 视口下零横向溢出、无拥挤重叠。
- 统一复用同一套「密钥管理」弹窗组件覆盖「新建用户成功」「列表点击密钥管理」「重置密钥成功」三类入口：默认掩码显示并提供按需「查看/隐藏」、2×3 六项功能按钮（`复制密钥`、`下载 <用户名>.env`、`AI 接入（含 Key）`、`AI 接入（ENV 文件）`、`复制 CLI 配置`、`复制 API 地址`）与底部分隔线保护的独立「重置密钥」二次确认流程；确认重置后原地更新同一弹窗，绝不叠加重复弹窗。
- 补齐 `tests/browser/v210_key_manager_34point_acceptance.mjs`（34/34 项可见 Windows Google Chrome 实测通过，`pageErrors=0`）。

### 多用户、AI 极简接入、断点续传与单归档完整迁移（汇总 rc.1 – rc.4）
- **双角色多用户与跨用户管理**：仅保留 `admin` 与 `user`，支持空间配额、有效期、禁用/启用与显式 `X-Target-User` 跨用户网盘/图床管理（Schema `v4 -> v5 -> v6`）。
- **可查看加密密钥与纯密钥 ENV**：采用 `cryptography` `AESGCM` + 独立 `0600` 服务器主密钥（`<data_dir>/secrets/master.key`）加密保存普通用户密钥，列表不批量解密、按需单用户读取（`no-store`）、关闭弹窗即时清理前端引用；支持 `GET /api/admin/users/<id>/key.env` 下载 UTF-8 无 BOM 纯原始密钥文件与极简双模式 AI 提示词。
- **API 根地址公开操作文档**：`GET/HEAD /api/v1/` 默认返回 UTF-8 Markdown 文档，`?format=json` 返回发现清单，并提供公开 `openapi.yaml`、`openapi.json`、`llms.txt`；严格匿名只读白名单，私有接口独立 Bearer 鉴权。
- **官方零依赖 CLI 与大文件断点续传**：`client/dxwp.py`（`2.1.0`）支持 `--url` + `--key-file`、HTTP/1.1 Keep-Alive、`--rate-limit`、`--skip-existing` 与 `tus 1.0` 偏移量语义分片续传（1× 磁盘占用、流式 SHA-256、原子落盘、全局磁盘安全预留）。
- **默认私密与分享生命周期解耦**：新建网盘文件/目录默认私密，兼容 `v2.0.0` 历史公开链接；重置密钥仅吊销旧密钥与旧会话、不破坏原有分享；禁用/到期暂停分享并在恢复后自动生效。
- **全站 History API 路由与局部刷新**：F5 刷新与前进/后退保持当前管理用户、多级目录、搜索条件与视图模式，多标签页彻底隔离；网盘/图床工具栏新增 SVG 局部刷新按钮与 `_navSeq + AbortController` 防旧响应覆盖。
- **单归档完整迁移备份与低资源保护**：`tools/dxwp_backup.py backup --mode full` 在同一写锁快照内自动打包 `secrets/master.key`（输出 `0600`），换机仅凭单个归档执行 `restore --archive ...` 即可完整恢复数据与可查看密钥能力；`BoundedThreadingHTTPServer` 与 systemd 内存/I/O 护栏保障 1GB 内存 VPS 稳定运行。

### 历史候选阶段记录（rc.1 – rc.4）

#### [v2.1.0-rc.4] - 2027-01-01（历史本地候选记录）
- 实现 `dxwp/api_docs.py` 公开只读 API 根文档与 OpenAPI 3.1 / `llms.txt`、`GET /api/admin/users/<id>/key.env` 纯密钥下载、`POST /api/v1/upload` 表单 `path` 支持、`client/dxwp.py --url --key-file` 以及 `tools/dxwp_backup.py --mode full` 单归档完整迁移备份；通过 28/28 单元测试、30 项 Chrome 验收与 4 轮无上下文独立黑盒 AI 实测。

#### [v2.1.0-rc.3] - 2027-01-01（历史本地候选记录）
- 实现 Schema v6 + `dxwp/keystore.py` AES-256-GCM 加密可查看密钥、History API 全站路由状态保持、多标签页视角隔离、局部刷新按钮与 CLI `--rate-limit`。

#### [v2.1.0-rc.2] - 2027-01-01（历史本地候选记录）
- 完成登录密钥与公开分享生命周期解耦（ADR-0023）、CLI Keep-Alive 与子命令补齐、备份 18 场景 A–R 加固，以及 188 → 192 → Windows 真实公网 1 GiB 三端传输与断点续传验收。

#### [v2.1.0-rc.1] - 2027-01-01（历史本地候选记录）
- 完成 `dxwp/` 模块化拆分、`BoundedThreadingHTTPServer`、Schema v5 多用户系统、`/api/v1/*` REST API、分片断点续传协议、默认私密策略与零依赖 CLI 初版。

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

