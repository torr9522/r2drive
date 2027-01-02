# 当前交接基线

更新时间：2026-12-31。

## 版本身份

- 仓库：`https://github.com/torr9522/r2drive`
- 当前正式版本：`v2.0.0`（展示品牌 `dx-wp`），2026-12-31 发布
- APPLICATION_BASELINE：`3b4bc3c94645b191a5249dceae4efd5fd496e2db`
- `v2.0.0` annotated tag 对象：`ef5990f749ca0a975196b650949665a5fe8ea0e7`
- `v2.0.0^{}`：`3b4bc3c94645b191a5249dceae4efd5fd496e2db`
- GitHub Release：`https://github.com/torr9522/r2drive/releases/tag/v2.0.0`（标题 `dx-wp v2.0.0`，正式、非 prerelease、Latest）
- 上一正式版本：`v1.9.1`（`v1.9.1^{}` = `8a9ecd1902677e96982c2b56a88d7e45b34d94d7`，保持冻结不变）
- 历史正式版本：`v1.9.0`（`63e0c7ebaedcab0730e1b7faf53297dbb9dfa4b7`）、`v1.8.3`（`a321eb47cf9a5686285d3e78ea4c47c262224073`）
- 版本进位规则（见 [ADR-0019](decisions/ADR-0019-version-rollover-and-backup-lock.md)）：次版本达到 `9` 后下一次功能升级进位主版本并归零次版本（`v1.9.1 -> v2.0.0`，后续补丁 `v2.0.1`、功能 `v2.1.0`），同时 100% 保持历史数据、API 与分享路径向后兼容
- Tag 后的知识库交接提交仅进入 `main`，属于文档基线，不改变或移动 `v2.0.0` annotated tag

知识库主体首次归档 commit 为 `d5c2b3e042b3165a5695708b4d5cf4a05abc4daf`。其后的独立 Clone 验收记录也属于知识库提交；未来维护者应以本文件所在的最新 `main` HEAD 作为知识库基线，以 `APPLICATION_BASELINE` 作为当前应用基线。

## 当前结构

```text
app.py                     前端、路由、业务逻辑、迁移和服务入口
vendor/sortablejs/         SortableJS 1.15.7 及 MIT LICENSE
requirements.txt           python-multipart 版本范围
install.sh                 Debian 安装和正式 Tag 选择
deploy/r2-drive.service    systemd 模板
deploy/Caddyfile           示例站点配置，不应直接覆盖共享 Caddyfile
tests/test_app.py           隔离 HTTP/数据库回归
tests/browser_acceptance.mjs Chromium/移动视口验收
tests/file_management_acceptance.mjs 排序、移动、分享和 Range 实机验收
tests/ui_regression_acceptance.mjs 空状态、桌面/移动分享和分享页专项验收
tests/dx_wp_design_acceptance.mjs dx-wp 品牌、19 断点、限额精度、匿名分享与多浏览器验收
tests/round4_hardening_acceptance.mjs CSRF、安全响应头与创建/上传/重命名冲突专项验收
tools/dxwp_audit.py        13 项只读数据与孤立文件巡检 CLI
tools/dxwp_backup.py       手动全量备份（Online Backup API）与安全恢复 CLI
docs/                      项目知识库
```

## 数据结构基线

SQLite 自 `v2.0.0` 起引入事务化幂等 `schema_migrations` 表与 `PRAGMA user_version = 4`，由 `init_db()` 自动从历史库（v1.8.3 / v1.9.0 / v1.9.1）平滑升级，保留全部既有 `users`、`sessions`、`folders`、`files` 行、ID、`storage_path`、分享 Token、统计和流量限额。`sessions` 新增 `csrf_token` 列（历史空值会话可无感补发）；`folders` 和 `files` 均有按用户、分类和父目录隔离的 `sort_order`。

## 当前正式功能

- 文件夹始终在文件之上，两组分别保存手动顺序。
- 桌面使用本地 SortableJS 手柄；移动端使用上移/下移。
- 网盘和图床共用多级目标选择器、混合批量移动和冲突策略。
- 移动只改 SQLite 逻辑关系，保留实体、ID、Token、统计和限额。
- 排序请求串行，拖拽后立即操作不会读旧列表状态。

## 已验证状态

2026-10-30 对 `v1.8.3` 完成：

- 6 组隔离 HTTP/SQLite 回归在开发和独立测试环境通过
- Chromium 桌面验收：上传滚动 710px 保持、搜索焦点保持、shell 节点未替换
- 队列切换目录后仍写入入队时目录；失败项不阻断后续项
- 图床预览、复制、选择、删除和失败后继续队列通过
- 375/390/430px 无横向溢出，移动 Modal 滚动保持
- HEAD、Range 206/416、流量限制、统计和旧分享路径通过
- 旧 SQLite 增量迁移保留旧行通过
- HTTPS Cookie 的 `Secure`、`HttpOnly`、`SameSite=Lax` 通过
- 正式生产运行于 Debian 12，公开入口为 `https://wp.68362596.xyz/`

2026-10-30 对文件管理候选完成：

- 开发机和重装后 Debian 12 测试机的 9/9 HTTP/SQLite 回归通过
- 桌面文件夹/文件拖排、快速连续排序和移动持久化通过
- 单文件、混合文件/文件夹批量移动、自动重命名和循环防护通过
- 图床图片/文件夹移动、预览与复制回归通过
- 移动前后文件/文件夹分享 URL 不变，HEAD 200、Range 206/416 通过
- 375/390/430px 无横向溢出，页面 JavaScript 错误 0
- 原上传验收重跑：滚动 710px、搜索焦点、`.shell` 节点和入队目标均保持
- 服务重启前后 89 个目录、48 条文件记录和 48 个实体的联合摘要一致，SQLite `integrity_check=ok`
- 测试部署最终 commit 为 `63e0c7ebaedcab0730e1b7faf53297dbb9dfa4b7`，Debian 12、R2 Drive 和 Caddy 均正常

2026-10-30 正式发布和生产升级完成：

- GitHub `main` 快进到 `63e0c7e`，创建 annotated tag `v1.9.0` 和 Latest Release；`v1.8.3` 未移动
- 生产 Debian 12 从 `v1.8.3` / `a321eb4` 原地切换到 `v1.9.0` / `63e0c7e`，未运行安装脚本或重建系统
- 升级前一致性备份保留在生产机 `/root/r2-drive-backups/pre-v1.9.0-20261030T100541Z`，权限 `700`
- 生产数据库副本迁移预演与正式迁移均通过；原用户、Session、文件/文件夹 ID、`storage_path`、分享 Token、实体内容和限额保持
- 原管理员账号和密码完成真实 Chromium 登录；Cookie 仍为 `Secure`、`HttpOnly`、`SameSite=Lax`
- 生产临时目录内完成排序、单项/混合批量移动、冲突、循环拒绝、图床、分享、375/390/430px 和服务重启验收，随后按创建 ID 清理
- 旧分享四类路径 HEAD 200，Range 206/416；验收读取使既有累计流量按设计增加 1 字节，未增加完整下载次数
- SQLite `integrity_check=ok`，数据库与实体引用差异为 0；验收清理后业务记录和实体数量/容量回到升级前基线
- HTTPS 证书 SHA256 指纹前后均为 `E3:84:70:D1:E7:C4:66:88:37:5D:54:62:0D:D8:08:BA:3E:32:24:04:48:43:76:93:B1:54:A2:61:F9:C4:80:20`
- `r2-drive`、Caddy、x-ui 均为 active，Caddy/ACME 文件和其他监听端口未改动

2026-10-30 对 `v1.9.1` 界面修复完成验证和正式发布：

- 根因是 `.empty { display:grid }`、`.row { display:grid }` 等作者样式覆盖浏览器内置 `[hidden] { display:none }`，数据加载和 API 数量判断本身没有丢失记录
- 恢复全局 `[hidden]` 语义，并将目录空状态与搜索无结果状态分开计算；局部刷新后重新基于当前 DOM 项目数和查询匹配数更新
- 网盘移动端文件/文件夹行增加“更多操作”Action Sheet；桌面原按钮和路由未重写
- 文件夹分享页增加独立下载按钮并修复窄屏 content-box 溢出；单文件分享页未修改
- 9/9 HTTP/SQLite、原上传 Chromium、文件管理 Chromium 和专项 Chromium 验收通过；专项覆盖 375/390/430px，页面错误 0
- Debian 12 测试机 `45.77.169.189` 部署并实测 `8792d0577501acc81ba67c2dfc11ff77b792c012`：HTTPS、`r2-drive`、Caddy、9/9 回归和三组 Chromium 验收均通过
- 发布候选进一步通过 Playwright WebKit 的空状态、分享页及 375/390/430px 专项验收；iPhone Safari 无真机条件，真机剪贴板授权行为仍列为未验证
- 最终 commit `8a9ecd1902677e96982c2b56a88d7e45b34d94d7` 在测试机通过 9/9 HTTP/SQLite、Chromium 界面/上传/文件管理和 WebKit 界面回归后，创建 annotated tag `v1.9.1` 与 GitHub Latest Release
- 生产从 `v1.9.0` 原地切换至 `v1.9.1`，未改变数据库 schema、requirements、systemd 或 Caddy 配置；`r2-drive`、Caddy、x-ui 均保持 active
- 新回滚点 `/root/r2-drive-backups/pre-v1.9.1-20261030T121906Z` 约 779 MiB，包含 SQLite Backup API 快照、原始 WAL/SHM、完整 storage、源码、虚拟环境及服务配置；旧 `pre-v1.9.0` 回滚点保持不变
- 升级前后用户、文件夹、文件、分享、统计/限额、实体数量和实体容量保持；所有原 Session ID 保留，验收登录新增 Session；SQLite `integrity_check=ok`
- 生产验收覆盖原凭据登录、Cookie 属性、空状态、移动分享、文件夹/单文件分享、排序、混合移动、循环拒绝、上传、图床、HEAD、Range 206/416 和服务重启；临时数据已按 ID 清理
- HTTPS 证书 SHA256 指纹仍为 `E3:84:70:D1:E7:C4:66:88:37:5D:54:62:0D:D8:08:BA:3E:32:24:04:48:43:76:93:B1:54:A2:61:F9:C4:80:20`；ACME/Caddy 文件摘要、Caddy PID、x-ui PID 和监听端口未改变

生产凭据、SSH 信息、数据库、证书私钥和真实文件不属于仓库知识库。

## 独立二次开发分支状态（2026-12-30）

- 开发分支：`codex/antigravity-audit-v1.9.1`（基于 `origin/main` `4c267273ef6f6800f3e60e79f75c2d6556933b5e`）
- 正式应用基线仍为 `v1.9.1`（`8a9ecd1902677e96982c2b56a88d7e45b34d94d7`），本轮未发布新 Tag 或修改生产
- 第一轮审计修复提交：`c52b2d5`（后端 API 与安全加固）、`252948c`（前端状态与交互修复）、`9d982c8`（测试竞态修复与审计回归）、`6df98a8`（知识库记录）
- 第二轮图标与分享页专项提交：`7abe24e` & `51b8eda`（分组 SVG 操作图标与语义层级）、`9818ea5`（分享 Token 幂等保护、URL/代理与剪贴板加固）、`2d1fc3a`（分享回归与语义选择器）
- 独立 Debian 12 测试机先以 `install.sh v1.9.1` 完成基线安装和 HTTPS 验收，再切换部署精确开发提交 `51b8eda`（保留 `v1.9.1` Tag 可随时回滚）
- 第二轮回归证据：11/11 HTTP/SQLite 单元测试、Round-2 图标与无痕分享页/SHA256 专项验收（1366/1440/1920 与 375/390/430px）、10 场景真人点击测试（0 缺陷、0 页面错误）及官方三套 Playwright Chromium 验收全部通过；SQLite `integrity_check=ok`

### 第三轮：`dx-wp` 品牌升级、全站视觉统一与多浏览器验收（2026-12-30）

- 改造前冻结基线：`freeze/pre-dx-wp-ui` 指向 `3e2163e62485275d8888af9117d245a8a40f6f36`（完整保留前两轮全部 9 个提交，已完成离线 Git Bundle 校验与独立目录恢复验证）
- 当前开发分支：`codex/dx-wp-design-system`（从 `3e2163e` 派生，保留全部前两轮提交；尚未推送远程、未修改 `main`、未移动 `v1.9.1` Tag、未触碰生产服务器）
- 应用与测试提交：
  - `27d61a3`：全站展示品牌统一为严格小写 `dx-wp`，新增 `/favicon.svg` 与受信任回环代理 `X-Forwarded-*` 校验，保持运行层兼容
  - `ee474a0`：建立 `dx-wp` 全站 CSS 变量与内联 SVG 体系、修复桌面端 `.mobile-header` 重复顶栏、新增分类文件图标、登录密码显隐、统一弹窗及 `B/KB/MB/GB` 小额流量限制精度修复
  - `cbce684`：统一「我的图床」（图片模式/列表模式/工具栏/预览/移动 Action Sheet）与网盘视觉风格
  - `344be30`：重构单文件分享页、文件夹分享页与友好 404/403 分享错误页（`dx-wp` 品牌、中文文件类型 + MIME tooltip、`100dvh` 零多余滚动条）
  - `d309d8b`：新增 `test_12_dx_wp_brand_favicon_share_types_and_small_limits` 单元测试
  - `6ac5ef1`：真实截图目视复查后补齐 `.name small` 省略防溢出、图床图片模式紧凑网格（`220–260px`）、图床列表模式防重叠轨道及桌面 `<header>` 位于 `.mobile-header` 之前的 DOM 顺序修复
- 独立 Debian 12 测试机部署精确开发提交 `6ac5ef1`（保留测试管理员与原用户测试文件、保留原 HTTPS 证书与数据库，服务与 Caddy 均 active，`/api/status` 返回 `siteName="dx-wp"`）
- 完整多浏览器与视觉验收结果（页面错误全部为 0）：
  - `tests/test_app.py`：12/12 PASS
  - `round3_dxwp_acceptance.mjs`：品牌、19 组桌面/边界/移动视口（`768/919/920/921/922/1024/1280/1366/1440/1536/1679/1680/1920/2560` 与 `320×568`～`430×932`）零溢出且严格单顶栏、小额流量限额（`5120 B -> 5 KB` 未改动保存不丢精度）、18 步匿名分享/SHA256/幂等/改名移动/私密再公开全链路、Chromium + Firefox 135 + Playwright WebKit 18.4 全部 PASS，并完成全部 18 张真实页面截图目视核验
  - `tests/ui_regression_acceptance.mjs`：Chromium PASS + Playwright WebKit PASS
  - `tests/file_management_acceptance.mjs`：Chromium PASS
  - `tests/browser_acceptance.mjs`：Chromium PASS
  - `round2_acceptance.mjs` & `human_click_audit.mjs`（10 场景）：Chromium PASS（0 缺陷、0 页面错误）
  - 测试后按新建 ID 清理全部测试夹具，保留用户既有文件与测试管理员，SQLite `integrity_check=ok`，磁盘实体数与数据库记录数完全一致（无孤立文件）
  - 如实说明：Playwright WebKit 自动化模拟验收已通过，真实 iPhone Safari 硬件设备尚未实机验收

### 第四轮：安全加固、同名规则统一、灾备工具与 Chrome 验收（2026-12-30）

- 继承基线：从第三轮冻结分支 `freeze/dx-wp-ui-accepted`（`11cfbf3ddb5e867c3f302ec4960da15090245872`）派生 `codex/dx-wp-hardening-and-acceptance`，完整保留前三轮全部 17 个提交与两套历史冻结备份
- 本轮应用、工具与测试提交：
  - `1fd24a9`：会话绑定 CSRF 防护（`sessions.csrf_token` + `X-CSRF-Token` + 同源/Fetch Metadata 校验 + 旧会话平滑升级）、内存有界登录失败限速（429 + `Retry-After`，跨 IP 不互相锁死）与分层安全响应头/CSP（分享页严格零脚本 CSP + `no-referrer`）
  - `a9a5a80`：统一文件夹创建、文件/目录重命名与文件上传的同名冲突规则（409 保留用户输入、上传冲突弹窗支持「自动重命名 / 跳过 / 取消 / 批量同选」、历史重名兼容）、清理新建图床目录冗余 `share_token`、移动端操作按钮增至 `36×36px`
  - `8e7f54c`：新增事务化幂等 `schema_migrations` 表与 `PRAGMA user_version = 4`
  - `c07e1b6`：新增严格只读 13 项巡检 CLI `tools/dxwp_audit.py` 与手动全量备份/恢复 CLI `tools/dxwp_backup.py`（SQLite Online Backup API + SHA256 清单 + 路径重写 + 独立空白灾难恢复单元测试）
  - `142612a` & `b0bc49e`：为全部 Playwright 测试补齐 `X-CSRF-Token` 转发并新增可复用 `tests/round4_hardening_acceptance.mjs`
  - `34a6c8d`：基于真实 Windows Google Chrome 159 截图复查修复两项体验问题——登录失败保留已输入用户名、修复移动端图床卡片按钮 `display:block!important` 导致的图标文字错行
- 独立 Debian 12 测试机部署精确提交 `34a6c8d`：升级前通过 `tools/dxwp_backup.py` 完成一致性备份；升级后 `r2-drive` 与 Caddy 保持 active，`schema_migrations=[1,2,3,4]`，`tools/dxwp_audit.py` 报告 `0` 异常，用户既有文件 `地址.txt` 与测试管理员完好保留
- 完整回归矩阵（全部 0 页面错误）：
  - `tests/test_app.py`：15/15 PASS（含独立源实例 -> 备份 -> 删源 -> 空白恢复 -> 独立启服 SHA256/Token/统计/限额/排序灾备实测）
  - 真实 Windows 桌面 Google Chrome `159.0.8154.112`：桌面端全流程 + 390×844 移动触摸模拟 PASS（0 错误，截图复查通过）
  - 全部 8 套 Playwright 套件（`round4_hardening_acceptance`、`dx_wp_design_acceptance`、`ui_regression_acceptance` Chromium & WebKit、`file_management_acceptance`、`browser_acceptance`、`round2_acceptance`、`human_click_audit` 10 场景）：全绿 PASS（涵盖 Chromium、Firefox 135、Playwright WebKit 18.4）
- 如实标注设备缺口：当前环境无物理 iPhone、物理 Android 或已授权 Android 云手机，`iPhone Google Chrome`、`Android Google Chrome` 与 `Android 云手机 Google Chrome` 均明确记录为 `NOT_TESTED`

### v2.0.0 发布准备与备份并发一致性补验（2026-12-30）

- 发布分支：`codex/release-v2.0.0`（继承全部前四轮 25 个提交与 3 套冻结基线）
- 版本规则：按用户自定义规则 `v1.9.1 -> v2.0.0`（次版本达 9 后进位主版本并归零次版本，保持 100% 向后兼容，见 ADR-0019）
- 备份并发一致性：为 `app.py` 与 `tools/dxwp_backup.py` 增加跨进程 `fcntl.flock`（`LOCK_SH` / `LOCK_EX`）点时间快照协调，并新增 `test_16_backup_concurrency_consistency` 覆盖 Scenarios A–K（静止、并发上传/删除/移动/重命名/建删目录/分享切换/下载统计/排序、异常中断与空间不足），单元测试扩至 **16/16 PASS**
- 安装脚本加固：`install.sh` 新增 `R2_DRIVE_SKIP_CADDY=1`、非破坏性 80/443 与 `APP_PORT` 冲突预检、自定义端口/站名渲染至 systemd、Caddy 平滑 `reload` 与 `tools/` 编译校验；新增 `CHANGELOG.md` 与 `APP_VERSION = "v2.0.0"`
- 生产服务器 `43.161.235.65` 在本提交时尚未升级，仍如实保持 `v1.9.1`

## 已知问题和未完成项

- 下载统计隔离测试时序敏感问题已在 `codex/antigravity-audit-v1.9.1` 分支提交 `9d982c8` 中通过有界轮询修复（正式 `v1.9.1` Tag 尚未包含）。
- 已补充 Firefox 135 与 Playwright WebKit 18.4 自动化回归验收；真实 iPhone/macOS Safari 硬件、高并发、压力、长期运行和故障注入测试尚未覆盖。
- `v1.9.1` 已发布并部署生产；iPhone Safari 分享剪贴板仍未真机验证。
- `app.py` 仍是大型单文件；目前没有足够收益支持框架迁移。
- 无 CI workflow；测试由维护者显式运行。
- 无 schema 版本表、外键约束和自动备份器。
- 未对接近 5000 项的单目录排序做性能测试；不支持复制、覆盖或文件夹合并。

## 从这里继续开发

1. 从最新 `origin/main` 新建工作分支。
2. 阅读 `AGENTS.md`、相关 ADR、兼容性和测试文档。
3. 使用独立临时数据目录启动，不复制生产数据。
4. 先添加能复现问题的回归，再修改实现。
5. 更新对应文档和本文件的测试/已知问题部分。
6. 普通提交不得创建正式 Tag 或部署生产。

`v1.9.1` 已发布并运行于生产。后续优先消除下载统计测试的时序假设；若要拆分 `app.py`，先写 ADR 并保持无构建链和旧 API 兼容。任何后续生产部署仍需重新取得明确授权。

### 正式发布：dx-wp v2.0.0 并发备份一致性加固与 GitHub 归档（2026-12-31）

- 发布分支与冻结基线：从第四轮冻结基线 `freeze/dx-wp-round4-accepted`（`711ac13`）派生 `codex/release-v2.0.0`，完成最终加固与发布准备后冻结至 `freeze/dx-wp-v2.0.0-release-ready`（`3b4bc3c94645b191a5249dceae4efd5fd496e2db`）
- 最终应用提交：
  - `a68ab27`：新增跨进程 `fcntl.flock` 写/备协同锁（`<data_dir>/.dxwp-write.lock`；应用写操作持 `LOCK_SH`，`tools/dxwp_backup.py` 仅在 SQLite Online Backup + `storage/` 暂存窗口持 `LOCK_EX`，SHA256 与归档打包在锁外完成），新增 `test_16_backup_concurrency_consistency` 覆盖场景 A–K（静态、并发上传/删除/移动/重命名/目录增删/分享切换/下载统计/排序、中断清理与磁盘不足保护），单元测试提升至 `16/16` 全绿
  - `3b4bc3c`：暴露 `APP_VERSION = "v2.0.0"` 至 `/api/status`；升级 `install.sh` 支持多服务安全共存（`R2_DRIVE_SKIP_CADDY=1`、非破坏端口检查、`systemctl reload caddy`、运维工具语法校验）；补齐 `CHANGELOG.md` 与 `ADR-0019`
- GitHub 正式发布与独立复验：
  - `main` 已 fast-forward 至 `3b4bc3c94645b191a5249dceae4efd5fd496e2db`，创建并推送 annotated tag `v2.0.0`（`ef5990f749ca0a975196b650949665a5fe8ea0e7`）与 GitHub Latest Release `dx-wp v2.0.0`（保留 `v1.9.1` 历史 Tag 不动）
  - 独立全新空白目录 `git clone https://github.com/torr9522/r2drive.git` 复验通过：全新 `.venv` 下 `py_compile`、`16/16` 单元测试与全仓 Markdown 内链检查（`0` 断链）全绿
  - 实时 `https://raw.githubusercontent.com/torr9522/r2drive/main/install.sh` SHA256 与 `3b4bc3c` 一致，dry-run 默认版本明确解析为 `v2.0.0`
  - 独立 Debian 12 测试机已切换至官方 GitHub Tag `v2.0.0`（`git describe --tags --exact-match` = `v2.0.0`），`/api/status` 返回 `{"initialized": true, "siteName": "dx-wp", "version": "v2.0.0"}`，全部 8 套 Playwright 套件（Chromium / Firefox 135 / Playwright WebKit 18.4）+ Windows 真实桌面 Google Chrome 159（含 390×844 移动触摸模拟）全绿，`tools/dxwp_audit.py` 报告 `0` 异常
- 生产交接状态（如实记录）：
  - 原生产实例（`v1.9.1`）尚未执行原地升级，等待补齐对应生产服务器 SSH 凭据与站点管理员凭据后再执行备份、副本预演升级与原地升级验收
  - 新生产实例部署遵循依赖门禁暂停，待原生产实例升级并全部验收通过后再独立安装
  - 真实物理 iPhone / Android 手机未接通，保持标注 `NOT_TESTED_NO_DEVICE`


## 正式发布基线（v2.1.0）

- 正式应用与 CLI 版本：**`v2.1.0`**（`APP_VERSION = "v2.1.0"`、`CLI_VERSION = "2.1.0"`、`docs/openapi.yaml` `version: 2.1.0`）
- 历史正式 Tag 完整保留：`v1.9.1`、`v2.0.0`（`3b4bc3c94645b191a5249dceae4efd5fd496e2db`）
- 候选冻结历史完整保留：`freeze/dx-wp-v2.0.0-before-multiuser`、`freeze/dx-wp-v2.1.0-local-accepted`（rc.1）、`freeze/dx-wp-v2.1.0-rc2-accepted`（rc.2）、`freeze/dx-wp-v2.1.0-rc3-accepted`（rc.3）、`freeze/dx-wp-v2.1.0-rc4-accepted`（rc.4）、`freeze/dx-wp-v2.1.0-release-ready`
- 数据库结构：`schema_migrations` v6（`PRAGMA user_version = 6`，支持从 `v2.0.0` Schema v4 无损幂等升级 `v4 -> v5 -> v6`）
- 服务端依赖：`requirements.txt`（`python-multipart>=0.0.20,<0.1`、`cryptography>=42.0.0,<47.0`）
- 核心新增能力：轻量双角色多用户、统一「密钥管理」弹窗与简化用户列表、AES-256-GCM 独立主密钥加密保存可查看密钥、纯密钥 `<用户名>.env` 下载、`/api/v1/` 匿名只读 Markdown/OpenAPI 文档入口、极简双模式 AI 提示词、零依赖 `dxwp` CLI `2.1.0`、单 `.part` 顺序分片断点续传、History API 状态路由与多标签页隔离、网盘/图床局部刷新、`tools/dxwp_backup.py --mode full` 单归档完整迁移备份。
- 正式发布前验收门禁：28/28 Python 单元测试、34/34 真实 Windows Google Chrome 统一密钥管理验收、4 轮独立黑盒 AI 验收、全新安装预演、`v2.0.0 -> v2.1.0` 无损升级与回滚预演、单归档完整迁移空白恢复预演全绿。

### 历史候选演进摘要（rc.1 – rc.4）

- **rc.1**（`75a0bef2` / `freeze/dx-wp-v2.1.0-local-accepted`）：`dxwp/` 模块化拆分、Schema v5 多用户、`/api/v1/*`、断点续传、CLI 初版与低资源压测。
- **rc.2**（`aa749f28` / `freeze/dx-wp-v2.1.0-rc2-accepted`）：登录密钥与分享生命周期解耦（ADR-0023）、1 GiB 公网三端传输实测、18 场景备份加固。
- **rc.3**（`c573dcfb` / `freeze/dx-wp-v2.1.0-rc3-accepted`）：Schema v6 AES-256-GCM 可查看密钥（ADR-0024）、History API 路由与多标签页隔离（ADR-0025）、局部刷新。
- **rc.4**（`4453c20b` / `freeze/dx-wp-v2.1.0-rc4-accepted`）：`/api/v1/` 匿名只读文档、纯密钥 ENV 下载与极简 AI 提示词（ADR-0026）、`--mode full` 单归档完整迁移备份（ADR-0027）。
- **release-ready**（`2b722eb0` / `freeze/dx-wp-v2.1.0-release-ready`）：统一「密钥管理」弹窗、简化用户列表与移动端卡片、34 项真实 Chrome 验收全绿。

## v2.1.0 正式发布与生产交接记录（2027-01-02）

- **GitHub 正式发布**：
  - 仓库：`https://github.com/torr9522/r2drive`
  - Annotated Tag：`v2.1.0`（Tag 对象 `129c2741c046c6f1dd7471b493706cb28a767d8d`，peeled 应用 Commit `c5b70771aa8237b1995e64dbbb011c97ec3c4f88`）
  - Latest Release：`https://github.com/torr9522/r2drive/releases/tag/v2.1.0`（`dx-wp v2.1.0`，非 Draft，非 Prerelease，附已校验 `dxwp.py` 与 `dxwp.py.sha256`）
  - 历史正式 Tag 完整保留未移动：`v1.9.1`、`v2.0.0`（`3b4bc3c94645b191a5249dceae4efd5fd496e2db`）
  - 官方 `install.sh` SHA-256：`81139090edfa0360de996140147815549e812f99788fa4902587bef987949de9`（实测默认自动选择 `v2.1.0` 并通过真实联网全新安装验证）
- **独立测试环境**：已切换至官方 GitHub `v2.1.0` Tag（`c5b70771`），`r2-drive=active`、`caddy=active`、`dxwp_audit.py` `totalIssues=0`，原有管理员、演示用户与业务文件零丢失。
- **已授权升级生产实例（Debian 12 / 1 vCPU / ~1 GB RAM，与 `x-ui` / `Xray` / `Caddy` 共存）**：
  - 已由 `v2.0.0`（`3b4bc3c9`）原地无损升级至官方 `v2.1.0` Tag（`c5b70771`），Schema `v4 -> v5 -> v6`，`dxwp_audit.py` `totalIssues=0`，`masterKey.status=ok`。
  - 升级前低资源一致性冷备与升级后 `--mode full --compression none` 单归档完整迁移备份（持锁 `6.3 ms`、权限 `0600`）均已保存在受限备份目录，原生产文件、分享 Token、统计与管理员账号 100% 保留。
  - `x-ui`、`Xray`、`Caddy` 进程 PID、启动时间、配置摘要与 HTTPS 证书指纹升级前后 100% 未变更，实现零中断共存升级。
  - 原 `v1.9.1` 旧生产实例按策略保持完全冻结，未触碰。


---

## v2.2.0 基线更新（2027-01-02）
- **应用版本**：`v2.2.0`
- **数据库 Schema**：`v7`（新增 `app_settings` 表）
- **单文件大小策略**：默认不限制（`singleFileUnlimited=true`）；管理员可在 `/settings/storage` 免重启即时调整；运维可通过 `R2_DRIVE_MAX_UPLOAD_BYTES` 设置硬上限。
- **官方 CLI**：`client/dxwp.py` `2.2.0`（默认超时 300s，精确区分单文件上限/配额/磁盘不足）
- **关键实测证据**：
  - 35 项自动化测试全部通过（含 1 GiB–10 TiB 模拟容量矩阵与 25 项并发边界测试）
  - 188 → 192 真实公网 `10 GiB + 64 MiB`（`10,804,527,104 B`）分片断点续传实测通过，512 MiB 中断续传 0 重复重传，服务端 192 峰值 RSS 仅 `46.46 MB`
  - Windows 可见 Chrome 28 项验收全通过（`pageErrors=0`，6 分辨率零溢出）
  - 6 场景零历史独立 AI 盲测（A–F）全部一次通过


### 生产双机升级交付状态（v2.2.0，2027-01-02）
- **正式 Tag**：`v2.2.0`（Commit `8f79b32f1f1091f58a3f8ac9b55a3fc17b77f100`，`install.sh` SHA-256 `966c0243210d3923d88c56aa1cc60f106efc28d954a5b34eb9de2e8b38f7e402`，`dxwp.py` SHA-256 `7a5b1aacdfe7b01e3abd37fd7fb827e7fa3a0a3750748e883ced7e5b2f6c73ae`）
- **测试环境**：已切换至官方 GitHub `v2.2.0` Tag，Schema `v7`，`totalIssues=0`，默认不限制单文件大小。
- **生产环境一（`wp.68362596.xyz`）**：已由 `v2.1.0` 无损升级至官方 `v2.2.0`，Schema `v7`，`totalIssues=0`，15 项可见 Chrome 验收全通过，升级前后均完成完整迁移备份并落盘离机副本，既有代理与反代服务零影响。
- **生产环境二（`mgwp1.68362596.xyz`）**：已由 `v2.1.0` 无损升级至官方 `v2.2.0`，Schema `v7`，`totalIssues=0`，原有 3 个生产文件（约 12.24 GiB）及普通用户密钥完整保留，16 项可见 Chrome 验收全通过，升级前后均完成低占用一致性数据库+主密钥+存储清单备份并落盘离机副本，既有代理与反代服务零影响。
