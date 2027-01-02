# 开发历史

## 可恢复范围

Git 保存了 `v1.0.0` 至 `v1.8.3` 的完整提交和 annotated tag。当前可访问的 GitHub Release 元数据仅有 `v1.8.3`；早期 Release 页面内容无法从远程恢复，因此早期记录只引用 Tag、commit 和当时仓库文件。

## 演进主线

| 版本 | 正式 commit | 可验证变化 |
|---|---|---|
| v1.0.0 | `6a8c376b` | 初始私人网盘、认证、文件/文件夹和分享基线 |
| v1.1.0 | `ceed2266` | 下载次数和累计流量字段/显示 |
| v1.2.0 | `6183e298` | 单文件下载流量上限 |
| v1.3.0 | `10a19386` | 新 `/public/<token>`，保留带文件名旧路径 |
| v1.4.0 | `0d4d28ad` | GB 流量限制 Modal、窄桌面列表改进 |
| v1.5.0 | `7ff9311a` | 实际发送字节统计、Range 206、探测请求不虚增次数 |
| v1.6.0 | `534f9d70` | 一键安装、Caddy 和部署文档 |
| v1.7.0 | `370644dd` | 默认公开、文件夹公开、串行多文件队列 |
| v1.8.0 | `db8c997c` | 图床、分类隔离、图片格式/批量/移动、目标目录冻结 |
| v1.8.1 | `6a6b8ca1` | 移动 Drawer、工具栏和图床移动操作优化 |
| v1.8.2 | `88584f5c` | 稳定 Tag 安装和统一正式发布规则；应用业务代码未变化 |
| v1.8.3 | `a321eb47` | 全源码审计、上传解耦、安全/部署加固、自动化验收 |
| v1.9.0 | 见 `v1.9.0^{}` | 分组手动排序、通用批量移动、冲突/循环防护及增量迁移 |
| v1.9.1 | `8a9ecd19` | 空状态、移动分享入口和文件夹分享下载入口修复 |

Tag 的对象 SHA 与 peeled commit 不同是 annotated tag 的正常表现。发布和安装校验必须比较 `vX.Y.Z^{}`。

## v1.8.3 审计主线

审计从 `v1.8.2` / `88584f5c` 建立基线，重点复现上传进度触发整页 `render()` 导致的滚动和焦点问题。核心修复 commit `aed24a2a` 将上传任务进度改为局部 DOM 更新，并同时加入 `python-multipart`、WAL/busy timeout、上传失败清理、会话清理、服务用户和安装隔离。后续提交分别处理 Caddy 配置权限、浏览器验收、Range 限额、移动 Modal 焦点及测试覆盖。

完整审计、失败案例和验收证据见 [v1.8.3 历史](history/v1.8.3.md) 与 [验收历史](testing/acceptance-history.md)。

## 研究记录

2026-10-30 曾对 Uppy Dashboard 和 Cloudreve 上传架构做有边界的参考：采用“上传状态与页面视图分离、列表局部刷新、目录状态显式化”的思路，没有引入 Uppy、前端框架或复制 Cloudreve GPL 代码。当时核实到 Uppy 相关最新发布示例为 `@uppy/vue@4.0.1`（MIT），Cloudreve 为 `4.19.1`（GPLv3）；这些是当日观察值，不代表当前最新版本。

## v1.8.3 之后的文件管理候选

2026-10-30 从知识库 `main` 建立 `codex/file-management-upgrade`。新增文件夹/文件分组排序、网盘与图床通用单项/批量移动、目标目录选择器、冲突策略和循环防护。本地固定 SortableJS `1.15.7` MIT，未复制 GPL 项目代码。

测试机实测发现拖拽后立即点击下移可读到旧前端数组；`e8ada2c` 用 Promise 链串行排序保存并通过回归。完整方案、失败过程、InstallNET 来源和验收证据见 [文件管理升级记录](history/file-management-upgrade.md)。该候选于 2026-10-30 进入 `v1.9.0` 正式发布流程。

## v1.9.0 正式发布和生产升级

2026-10-30，发布准备提交 `63e0c7ebaedcab0730e1b7faf53297dbb9dfa4b7` 在 Debian 12 测试机重新执行 9/9 HTTP/SQLite、文件管理 Chromium 和原上传 Chromium 验收。随后 `main` 普通快进，创建 annotated tag `v1.9.0` 和 GitHub Latest Release；`v1.8.3` 未修改。

生产升级不是全新安装。升级前确认生产运行 `a321eb4`，短停应用并制作包含源码、虚拟环境、SQLite、storage、systemd 和 R2 Caddy 片段的 root-only 一致性备份。先在备份数据库副本运行 `init_db()`：只增加两个 `sort_order` 列，旧字段、认证/Session、ID、路径、Token、统计和限额摘要一致，旧显示规则初始化误差和重复排序键均为 0。

正式切换复用原虚拟环境和 systemd，仅将干净 worktree detach checkout 到 `v1.9.0`；requirements 和服务文件均未变化，Caddy 未 reload/restart。生产 Chromium 验收覆盖原凭据登录、Cookie 属性、分组/多级排序、单项和混合批量移动、冲突重命名、父子归一化、循环拒绝、图床、分享、移动视口及服务重启。第一次验收因临时脚本误用图床 DTO 字段、第一次重启验证因测试期望集合计算错误而中止；两次均确认是验收脚本问题，按已保存 API ID 清理临时数据和 Session 后修正重跑，应用未回滚。

最终旧分享路径 HEAD 和 Range 206/416、实体联合摘要、SQLite 完整性、证书指纹、Caddy/x-ui 状态均通过。旧分享 1 字节 Range 验收按设计令累计流量增加 1 字节；其余业务计数、实体数量和容量回到升级前基线。生产回滚备份继续保留，未自动删除。

## v1.9.1 界面修复、发布和生产升级

2026-10-30 用户截图确认桌面分享与单文件分享页正常，但目录在有内容时仍显示空提示，移动端分享入口不易发现，文件夹分享页缺少明确下载入口。源码审计确认目录数据和原分享 API 正常；实际根因是作者 CSS 的 `display:grid` 覆盖浏览器对 `hidden` 属性的默认隐藏规则，同一问题也会让搜索过滤后的行重新显示。

候选修复恢复 `[hidden] { display:none!important }`，并让局部列表更新基于当前目录项目数和搜索匹配数分别控制“空目录”与“没有找到匹配内容”。移动端复用已有图床 Action Sheet 视觉模式，为网盘文件提供下载、直链、分享页、移动、重命名和删除，为文件夹提供分享、移动、重命名和删除；桌面行按钮、分享 URL 和接口未重写。剪贴板先等待安全上下文 API，失败后使用兼容回退，只有真实成功才显示成功 Toast。

文件夹分享页从整卡链接改为每个文件右侧独立“下载”按钮，保留文件名、大小和类型。专项 Chromium 首次发现 375px 下 `width:100%` 与 content-box 内边距叠加导致横向溢出，随后仅为文件夹分享页补充 border-box 并通过复测。单文件分享 HTML 未修改。

本地 9/9 HTTP/SQLite、原上传验收、文件管理验收和新增 `ui_regression_acceptance.mjs` 均通过；专项结果覆盖根目录、仅文件、仅文件夹、混合、真空目录、搜索无结果、桌面复制、375/390/430px 移动分享、文件夹分享一次下载和单文件分享结构，页面 JavaScript 错误为 0。iPhone Safari 无真机条件，未写成 PASS。

同日将分支 commit `8792d0577501acc81ba67c2dfc11ff77b792c012` 部署到原 Debian 12 测试机，未重装系统。测试机 9/9 HTTP/SQLite、公网 HTTPS 专项 Chromium、原上传 Chromium 和文件管理 Chromium 全部通过，`r2-drive` 与 Caddy 保持 active。临时视觉夹具按 ID 清理；生产服务器未连接。

正式发布门禁又为专项脚本增加 WebKit 运行模式，并修复了测试在较慢 WebKit 渲染下过早读取空目录状态的等待竞态。官方 Playwright WebKit 容器随后完整通过根/子目录空态、搜索无结果、桌面及移动分享、文件夹下载按钮、单文件分享页和 375/390/430px，页面错误为 0。该结果是 WebKit 自动化证据，不代表真实 iPhone Safari 真机验收。

最终发布 commit `8a9ecd1902677e96982c2b56a88d7e45b34d94d7` 在同一 Debian 12 测试机复验 9/9 HTTP/SQLite、三套 Chromium 回归和 WebKit 界面回归后进入 `main`。随后创建 annotated tag `v1.9.1` 和 GitHub Latest Release；`v1.9.0` 与更早 Tag/Release 均未移动。

生产升级前创建 `/root/r2-drive-backups/pre-v1.9.1-20261030T121906Z`，权限 `700`、约 779 MiB，包含 SQLite Backup API 快照、原始 WAL/SHM、完整 storage、源码、虚拟环境、systemd 和 Caddy 配置及摘要清单。备份 integrity check、7 个实体和 `793149269` 字节均通过，旧 `pre-v1.9.0` 备份原样保留。数据库副本迁移预演确认 v1.9.1 不改变 schema 或业务行。

生产沿用原虚拟环境、数据库、storage、systemd 和 Caddy，短停 `r2-drive` 后原地切换至正式 Tag。验收确认原管理员密码、所有原 Session ID、文件/文件夹 ID、`storage_path`、分享 Token、统计和限额保持；临时数据清理后仍为 1 个用户、2 个文件夹、7 个文件和 7 个实体，共 `793149269` 字节，SQLite `integrity_check=ok`。证书指纹、ACME/Caddy 摘要、Caddy/x-ui PID 和 x-ui 监听端口均未改变。生产 Chromium 验收覆盖本次界面修复及排序、移动、上传、图床、HEAD/Range 和服务重启，页面错误为 0。

## v1.9.1 独立二次开发基线建立、全源码审计与真人操作测试（开发分支）

2026-12-30 从 `origin/main`（`4c26727`）在独立开发机建立了 `codex/antigravity-audit-v1.9.1` 开发分支，并在全新 Debian 12 独立测试机按正式安装脚本安装验收 `v1.9.1`（`8a9ecd19`）与 HTTPS；未连接或修改生产服务器。

全源码审计叠加桌面端（1366×768、1440×900、1920×1080）与移动端（375×812、390×844、430×932）10 场景模拟真人浏览器操作，在 `v1.9.1` 上稳定复现并确认了以下低风险缺陷，并分 3 个单一目的提交完成修复：

- `c52b2d5`（后端加固）：补齐 `rename_folder`、`set_folder_public`、`rename_image_host_folder` 对 `root` 目录的 400 校验（原返回 500）；`delete_folder`/`delete_image_host_folder` 改用 `BEGIN IMMEDIATE` 保证空目录校验与删除原子性；`read_json()` 拒绝非 JSON 对象、`clean_name()` 拒绝非字符串避免 500；`/public/` 补齐显式 `GET/HEAD` 门禁（非允许方法返回 405）；登录密码比对改为 `hmac.compare_digest`。
- `252948c`（前端体验与状态修复）：登录/初始化/常规操作成功时清理残留 `S.error`，上传失败不再静默污染 `S.error`；`reloadDriveItems()`/`reloadImageItems()` 局部更新桌面与移动端顶栏统计计数；`#fileInput` 与 `#imageFileInput` 选完文件后重置 `.value` 允许重复选同一文件；移动弹窗 `<select id="conflictPolicy">` 切目录后保持当前选中策略；移除重复 `document.onkeydown` 并支持 `Escape` 关闭流量限制弹窗；`copyImageFormat()` 统一复用 `writeClipboard()` 回退；移动端抽屉退出登录调用 `closeDrawer()` 并清理客户端状态；网盘/图床操作弹窗提交按钮增加防重复提交保护。
- `9d982c8`（测试加固）：消除 `tests/test_app.py` 中 `test_02` 下载统计读写的时序竞态（改用有界轮询），并新增 `test_10_root_guards_input_validation_and_public_method_gate`。

将精确开发提交 `9d982c8` 部署到独立测试机（保留 `v1.9.1` Tag 便于对照和回滚）后完成全量回归：10/10 HTTP/SQLite 回归、10 场景模拟真人点击测试（0 缺陷、0 页面错误）以及官方全部三套 Playwright Chromium 验收脚本（`ui_regression_acceptance.mjs`、`file_management_acceptance.mjs`、`browser_acceptance.mjs`，页面错误均为 0）全部通过。测试临时文件、图片和目录已清理，SQLite `integrity_check=ok`。未修改 `main`、未移动 `v1.9.1` Tag，也未创建新正式 Release。

## 文件操作图标体验重构与分享页失效专项调查（开发分支第二轮）

2026-12-30 继续在 `codex/antigravity-audit-v1.9.1` 分支完成两项专项改进（全程先在开发机本地开发与测试，验证通过后再通过 SSH/git bundle 部署到独立测试机 `192.255.175.132` 验收）：

- `7abe24e` & `51b8eda`（任务 A — 文件/文件夹操作图标体验重构）：将桌面端密集、轮廓接近的 Unicode/Emoji 按钮替换为统一 24×24 描边内联 SVG（零外链 CDN），按「组织（移动/上移/下移）| 分享与下载（下载/直链/分享页或文件夹分享）| 编辑（重命名）| 危险（删除）」4 个视觉分组配轻量竖线分隔；按钮最小点击区 32×32px，提供中文 `title`/`aria-label`/悬停 tooltip、语义配色（分享蓝、删除红）和键盘焦点环；超宽屏（`>=1680px`）自动展示短中文标签；移动端（`<=920px`）使用显式语义类名稳定保留 `[移动/上移/下移/更多]` 4 按钮与完整 Action Sheet。
- `9818ea5`（任务 B — 分享页失效专项调查与加固）：完整追踪 `/public/<token>` 与 `/share/<token>` 前后端链路后，在实时环境复现了 `PATCH /api/drive/files/<id>/public {isPublic:true}` 对已公开文件无条件轮换 `share_token` 的缺陷（多标签页、双击或剪贴板失败后 UI 未刷新时再次触发会导致先前发出的 `/share/<token1>` 立刻 404，而后续复制的 `/public/<token2>` 正常）。修复方案：`set_public()`/`set_folder_public()` 在 `BEGIN IMMEDIATE` 中保持已公开有效 Token 幂等（私密再公开仍必然生成新 Token，不复活旧链接）；前端 `shareFile()`/`shareFilePage()`/`shareFolder()` 增加并发防重入锁、URL 前缀校验与 `finally` 必然同步 UI 状态；`/share/`、`/public/`、`/share/folder/` 容忍复制带入的首尾空白；`origin()`/`cookie_header()` 规范化多跳 `X-Forwarded-Proto`/`X-Forwarded-Host`；浏览器访问失效分享页返回友好 404 HTML。
- `2d1fc3a`（测试补齐）：新增 `test_11_share_token_idempotency_whitespace_and_proxy_origin`，并将 `tests/browser_acceptance.mjs` 中对目录重命名按钮的定位从位置下标改为语义选择器 `button[title="重命名"]`。

说明：用户反馈的「分享链接错误」原文并非 R2 Drive 源码内置报错文案（源码为「分享链接不存在或已失效」），且未获取生产原始失败链接、亦未连接生产机；因此本轮除修复已复现的代码根因外，仍如实标注该局限。测试机 `51b8eda` 通过 11/11 HTTP/SQLite 回归、Round-2 图标与无痕分享页/SHA256 专项验收、官方三套 Playwright 验收与 10 场景真人点击回归（页面错误 0），测试数据已清空，SQLite `integrity_check=ok`。

## dx-wp 品牌升级、全站视觉统一、分享页重构与多浏览器验收（开发分支第三轮）

2026-12-30 在完整冻结前两轮 9 个本地开发提交（冻结分支 `freeze/pre-dx-wp-ui` @ `3e2163e` 及离线验证 Git Bundle）后，创建新本地分支 `codex/dx-wp-design-system`，以第二轮用户认可的分组线性 SVG 操作栏为全站唯一视觉标准完成系统性升级（全程本地开发与独立测试机验证，未推送远程、未发布新 Tag、未修改生产服务器）：

- `27d61a3`（品牌与可信代理）：全站展示品牌统一为严格小写 `dx-wp`，新增本地 `/favicon.svg` 与统一 SVG 品牌徽标，默认 `SITE_NAME` 及 `deploy/r2-drive.service` 同步更新（仍支持自定义 `R2_DRIVE_SITE_NAME`）；运行层（`torr9522/r2drive`、`r2-drive`、`/opt/r2-drive`、`R2_DRIVE_*`、SQLite 与四类分享路径）保持 100% 兼容。同时收敛 `origin()`/`cookie_header()` 仅在受信任回环代理（`127.0.0.1`/`::1`）或显式 `R2_DRIVE_TRUST_PROXY=1` 时信任 `X-Forwarded-*`。
- `ee474a0`（全站设计系统与网盘重构）：定义统一 CSS 变量与 24×24 内联 SVG 图标集；修复桌面端（`>=921px`）`.mobile-header` 未隐藏导致的双顶栏重复问题；新增按类型区分的线性 SVG 文件图标；登录/初始化页新增密码显隐切换；统一全站弹窗结构；升级流量限制弹窗支持 `B / KB / MB / GB` 自动单位回显与精确字节保存，解决小额非零限额回显归零问题。
- `cbce684`（图床与移动 Action Sheet 统一）：将图床工具栏、上传区、图片/列表视图、预览弹窗及移动端操作表全面统一到 `dx-wp` 线性 SVG 与色彩体系。
- `344be30`（分享页与异常页重构）：重构单文件分享页（`/share/<token>`）、文件夹分享页（`/share/folder/<token>`）与友好 404/403 错误页，统一 `dx-wp` 品牌头、中文可读文件类型 + 原始 MIME 提示、面包屑与独立「下载」按钮，并通过 `box-sizing: border-box` 与 `100dvh` 彻底消除单屏内容的多余纵向滚动条。
- `d309d8b`（单元测试扩展）：新增 `test_12_dx_wp_brand_favicon_share_types_and_small_limits`，HTTP/SQLite 单元测试扩展至 12/12 全绿。
- `6ac5ef1`（真实截图目视复查与二次打磨）：首轮部署独立测试机并抓取全部 18 张桌面/移动端真实页面截图目视核验后，发现并修复 4 项细节——长 MIME（如 `Android.apk`）单行省略防止溢出覆盖下载次数列、图床图片模式改为 `auto-fill` `220–260px` 避免少量卡片横向拉伸（移动端缩略图限高 `220px`）、图床列表模式将复选框与拖拽手柄纳入独立网格轨道彻底消除按钮重叠、以及将 `.mobile-header` 插入桌面 `<header>` 之后修复桌面刷新按钮 DOM 顺序。

最终在独立测试机部署 `6ac5ef1` 并完成全矩阵回归：12/12 单元测试、`round3_dxwp_acceptance.mjs`（19 组响应式视口、Chromium + Firefox 135 + Playwright WebKit 18.4、小额限额精度、18 步匿名分享/SHA256 全链路、18 张真实截图复核）、官方 `ui_regression_acceptance.mjs`（Chromium + Playwright WebKit）、`file_management_acceptance.mjs`、`browser_acceptance.mjs`、`round2_acceptance.mjs` 与 10 场景 `human_click_audit.mjs` 全部 PASS，页面 JavaScript 错误为 0；清理测试夹具后 SQLite `integrity_check=ok` 且磁盘文件数与数据库完全一致。真实 iPhone Safari 硬件仍标注为未验收。

## 安全加固、同名冲突统一、灾备工具与 Chrome 验收（开发分支第四轮）

2026-12-30 在核验前两轮冻结基线（`freeze/pre-dx-wp-ui`、`freeze/dx-wp-ui-accepted`）与两端 SHA256 一致的离机 Git Bundle 后，创建 `codex/dx-wp-hardening-and-acceptance` 分支（完整继承 17 个本地提交）推进第四轮工程加固：

- `1fd24a9`（安全加固）：实现会话绑定 CSRF 校验（`sessions.csrf_token` + `X-CSRF-Token` + `Origin`/`Referer`/`Sec-Fetch-Site` 同源校验 + 旧会话无感升级）、线程安全内存有界登录失败限速（HTTP 429 + `Retry-After`，按 `(IP, user)` 与单 IP 分桶避免全站锁死）与分层安全响应头/CSP（分享页严格零脚本 CSP + `no-referrer`）。
- `a9a5a80`（同名冲突与体验统一）：统一网盘/图床文件夹创建 409、文件与文件夹重命名 409（自命名幂等，弹窗保留输入与行内错误）以及上传冲突处理（`cancel`/`skip`/`rename` + 前端「同名文件冲突」弹窗与批次同选，绝不静默覆盖且完整兼容历史重名数据）；清理新建图床文件夹冗余 `share_token`；移动端操作热区提升至 `36×36px`。
- `8e7f54c` & `c07e1b6`（数据库迁移与运维工具）：新增 `schema_migrations` 表与 `PRAGMA user_version = 4`；新增严格只读 13 项数据巡检 CLI `tools/dxwp_audit.py` 与严格手动的全量备份/恢复 CLI `tools/dxwp_backup.py`（SQLite Online Backup API + SHA256 清单 + 路径重写 + 默认拒覆非空目录），并完成完整隔离灾备实测。
- `142612a`、`b0bc49e`、`34a6c8d`（测试与真机 Chrome 体验打磨）：为既有 Playwright 套件补齐 CSRF 转发、新增 `tests/round4_hardening_acceptance.mjs`，并通过真实 Windows 桌面 Google Chrome 159（桌面 + 移动触摸模拟）实测捕获并修复两项细节（登录失败保留已输入用户名、修复移动端图床卡片按钮 `inline-flex` 居中对齐）。

最终 15/15 单元测试、全部 8 套 Playwright 跨浏览器套件（Chromium / Firefox 135 / Playwright WebKit 18.4）与 Windows 桌面真实 Google Chrome 159 均 0 页面错误通过；独立测试机巡检 0 异常。本地冻结至 `freeze/dx-wp-round4-accepted` 并生成双端校验离机 Git Bundle；未推送 GitHub、未触碰生产服务器。

## dx-wp v2.0.0 并发备份一致性加固与正式发布（2026-12-31）

在第四轮冻结基线 `freeze/dx-wp-round4-accepted`（`711ac13`）基础上，完成发布前最后两项工程收尾并正式发布 `dx-wp v2.0.0`：

- `a68ab27`（跨进程并发备份一致性保护）：在 `app.py` 全部写操作及 `record_download()` 引入共享文件锁（`LOCK_SH`），在 `tools/dxwp_backup.py` 的 SQLite Online Backup + `storage/` 暂存窗口引入独占文件锁（`LOCK_EX`），避免并发写入导致数据库与磁盘文件时间点漂移；新增 `test_16_backup_concurrency_consistency` 覆盖场景 A–K（含异常中断清理与空间不足保护），`tests/test_app.py` 达 16/16 全绿。
- `3b4bc3c`（v2.0.0 发布元数据、多服务共存安装脚本与版本规范）：在 `/api/status` 暴露 `version: "v2.0.0"`，升级 `install.sh` 以安全共存于已有面板/代理主机（支持 `R2_DRIVE_SKIP_CADDY=1` 与平滑 reload），新增 `CHANGELOG.md` 与 `ADR-0019` 固化次版本满 `9` 进位主版本的项目规范。
- 正式归档与发布验证：将四轮共 27 个提交 fast-forward 合并至 GitHub `main`，创建并推送 annotated tag `v2.0.0`（`ef5990f749ca0a975196b650949665a5fe8ea0e7` -> `3b4bc3c94645b191a5249dceae4efd5fd496e2db`）及 GitHub Latest Release `dx-wp v2.0.0`。随后通过独立空白目录公网克隆复验 16/16 单元测试与 0 断链、验证 `raw.githubusercontent.com/.../install.sh` 默认解析 `v2.0.0`，并将独立 Debian 12 测试机切换至官方 `v2.0.0` Tag 且只读巡检 0 异常。原生产服务器升级与新生产部署因缺少原生产专属 SSH/管理员凭据而按安全边界暂缓，待补齐授权凭据后继续。


## 第五轮：v2.1.0-rc.1 多用户、密钥认证、AI 文件中转与低资源加固（2027-01-01）

- **改造前冻结**：建立 `freeze/dx-wp-v2.0.0-before-multiuser` 与双端 SHA-256 校验离机 Git Bundle，并对独立测试机完成升级前冷/低资源备份。
- **成熟方案调研**：实际调研 File Browser、Cloudreve、SFTPGo、Nextcloud、tus 1.0、`tusd`、`tus-js-client`、rclone、Python 有界 HTTP 服务及 Linux 硬链接流式备份方案，沉淀 [docs/RESEARCH_V2_1.md](RESEARCH_V2_1.md) 与 `ADR-0020`、`ADR-0021`、`ADR-0022`。
- **核心研发**：
  1. 拆分 `dxwp/` 核心包与 `BoundedThreadingHTTPServer`，保持 `app.py` 兼容入口与零新增服务端依赖。
  2. 完成 Schema v5 非破坏升级、双角色多用户、256 位随机密钥哈希认证、跨用户 `X-Target-User` 管理与新建网盘默认私密规则。
  3. 实现单文件顺序偏移量断点续传、用户配额 + 全局磁盘安全预留、`/api/v1/*` + OpenAPI 3.1 与零依赖官方 CLI `client/dxwp.py`（托管于 `/assets/dxwp.py`）。
  4. 新增 `web/v21_ui.css` 与 `web/v21_ui.js` 全套前端交互，并升级 `tools/dxwp_backup.py`（同文件系统硬链接流式快照）、`tools/dxwp_audit.py`、`deploy/r2-drive.service` 与 `install.sh`。
- **实测与缺陷闭环**：
  - 完成 1 GiB 不可压缩文件低内存压测（峰值 RSS `38.25 MB`、Swap `0 MB`、磁盘放大 `1.001×`、1 GiB 备份持锁 `9.2 ms`）。
  - 通过可见 Windows Google Chrome 实机操作与人工截图复审，自主发现并修复了 6 处真实界面/交互缺陷（浏览器上传队列调用名、跨用户横幅盾牌 SVG 尺寸、用户管理表格图标与列宽、移动端日期截断与快捷新建按钮、侧边栏空间同步、网盘/图床切换保留当前目录与任务条嵌套 `<span>`）。
  - 完成真实跨服务器 AI 源码包中转（三端 SHA-256 一致 + Windows 解压验证）、20/20 单元回归、5/5 既有 Playwright 回归（含 Firefox/WebKit）与测试机只读巡检 `0` 异常。

## 第六轮：v2.1.0-rc.2 专项加固、真实公网 1 GiB 传输与全量历史回归归档（2027-01-01）

- **基线保护**：完整保留 `freeze/dx-wp-v2.0.0-before-multiuser` 与 `freeze/dx-wp-v2.1.0-local-accepted`（`75a0bef2`），新建研发分支 `codex/dx-wp-v2.1.0-rc2-hardening`。
- **四大专项闭环**：
  1. **密钥与分享生命周期解耦（`793ef6a`）**：修复禁用清空 Token 问题，完成重置密钥/禁用/启用/到期/延期/取消分享/重新分享/删除用户 8 态全矩阵在真实 Chrome + 无痕上下文验收；优化 `/assets/*` 与公开下载缓存头。
  2. **API/CLI 完备化与公网 Keep-Alive 优化（`d1208a1`）**：`client/dxwp.py` 升级为持久 HTTP/1.1 Keep-Alive（1 GiB 128 分片仅 1 条 TLS 连接），补齐 `--skip-existing`、`rename`/`mv`/`share`/`cancel` 与 `/api/v1/folders/{id}/share`。
  3. **备份可靠性加固与 18 场景验收（`67d0f62`、`41e4e47`）**：恢复清空 `sessions`、增加 `SIGTERM` 清理、root 锁属主镜像与只读目录拦截；通过 A–R 全部 18 场景与 3 种压缩模式资源对比。
  4. **历史回归全部入库与实机验收（`ee9e753`）**：归档现代化改造后的 `tests/round2_acceptance.mjs` 与 `tests/human_click_audit.mjs`，跑通 23/23 Python 回归、7/7 Playwright 回归（含 Firefox/WebKit）、真实公网 1 GiB 三端传输（三端 SHA-256 一致）、真实公网 30%/70%/服务重启/Chrome 断点续传，以及 `systemd-run` 1 vCPU / `MemoryHigh=384M` / `MemoryMax=512M` cgroup/PSI 复核。

## 第六阶段：v2.1.0-rc.3 可查看密钥与全站状态路由体验重构（2027-01-01，本地候选冻结）

- 基于冻结分支 `freeze/dx-wp-v2.1.0-rc2-accepted`（`aa749f28022b8d94440836fded667f8a5b74308e`）拉出研发分支 `codex/dx-wp-v2.1.0-rc3-viewable-keys`，未触碰 GitHub 与任何生产服务器。
- 完成两项核心能力升级并同步全站合理性审计修复：
  1. **普通用户密钥随时查看与复制**：Schema v6 + `dxwp/keystore.py` AES-256-GCM 独立 `0600` 主密钥加密 + 按需受保护 `/key` 与 `/backfill-key` 接口 + 桌面/移动端掩码密钥条、查看/隐藏、一键复制密钥、复制完整配置（含密钥）与 AI 使用说明分离、重置二次确认弹窗 + `dxwp_backup.py export-master-key` / `restore --master-key-file` 灾备隔离。
  2. **全站刷新状态保持与多标签页隔离**：基于 History API 建立无敏感信息 URL 路由，全面修复管理员跨用户 F5 跳回自己网盘的缺陷；新增网盘/图床工具栏 SVG 局部刷新按钮、`_navSeq + AbortController` 防旧响应覆盖、4 标签页并发隔离、全场景异常回退（删除目录/重命名/禁用用户/删除用户/越权/会话失效/断网）与 CLI `--rate-limit` 限速选项。
- 验收结论：25/25 Python 单元与集成测试通过；Windows 真实可见 Chrome 完成 22 项密钥验收 + 15 类刷新/前进后退/4 标签页/异常回退/188 CLI 异步上传刷新下载 SHA-256 全链路验收（0 页面错误，桌面 1366/1440/1920 与移动 375/390/430 全部 0 溢出，5 张脱敏截图人工视觉复核通过）；`192` 测试机只读巡检 `totalIssues=0`，完整保留原有 `r2testadmin`、`demo-ai` 与全部已有文件。

## 第七阶段：v2.1.0-rc.4 AI 极简接入、纯密钥 ENV 与单归档完整迁移备份（2027-01-01，本地候选冻结）

- 基于 `freeze/dx-wp-v2.1.0-rc3-accepted`（`c573dcfbebae73208ff810388f5efae59f9b8431`）建立研发分支 `codex/dx-wp-v2.1.0-rc4-ai-integration`，完成正式发布前的最后一项核心体验与灾备收口：
  1. 新增 `dxwp/api_docs.py` 与用户级 `docs/openapi.yaml`，让 `/api/v1/` 同时作为匿名只读 Markdown/JSON 操作文档入口并严格隔离业务权限。
  2. 新增 `GET /api/admin/users/<id>/key.env` 纯密钥文件下载（UTF-8 无 BOM 原始 Key，支持 `a.env` 与中文用户名）及用户管理 `[AI接入]` 下拉菜单双模式极简提示词。
  3. 增强 `POST /api/v1/upload` 表单 `path` 支持与 `client/dxwp.py` `--url --key-file` 纯密钥模式（Linux + Windows 便携 Python 双端实测通过）。
  4. 新增 `tools/dxwp_backup.py backup --mode full` 与 `restore --archive` 自动恢复内部 `master.key`，实现单一 `0600` 归档无痛换机迁移。
- 验收闭环：28/28 Python 单元与集成测试通过；Windows 真实 Chrome 30 项验收通过（0 错误、6 分辨率 0 溢出）；4 轮完全无历史上下文的独立黑盒 AI 子代理全部首次直接成功；参数化验收脚本入库 `tests/browser/`；测试机 192 清理临时数据后 `dxwp_audit.py` `totalIssues=0`；本地冻结为 `freeze/dx-wp-v2.1.0-rc4-accepted`。

## 2027-01-02 — v2.1.0 统一密钥管理弹窗、正式发布与生产无损升级

1. **统一「密钥管理」弹窗与用户管理列表重构（`788968e` / `2b722eb`）**：
   - 解决 `rc.4` 中密钥查看、复制、ENV 下载、AI 接入与重置入口分散的问题：简化桌面端用户列表为 `[网盘] [图床] [密钥管理] | [编辑] [禁用/启用] [删除]`，移动端卡片收纳为 `[网盘] [图床] [密钥管理] [更多]`。
   - 复用同一套「密钥管理」弹窗组件承接新建用户、列表查看与重置成功三种状态，默认掩码、按需单用户读取、关闭即时清理明文引用，底部经分隔线独立保护「重置密钥」二次确认流程。
   - 通过 `tests/browser/v210_key_manager_34point_acceptance.mjs` 全部 34 项真实 Windows Google Chrome（`headless=false`）交互验收（`pageErrors=0`，桌面 1366/1440/1920 与移动 375/390/430 全零溢出），建立 `freeze/dx-wp-v2.1.0-release-ready`。
2. **正式版本收口与三项发布前预演（`c5b7077`）**：
   - 统一版本号至 `v2.1.0` / CLI `2.1.0` / OpenAPI `2.1.0`，对齐 `deploy/r2-drive.service` 资源护栏与 `install.sh` 重启逻辑。
   - 完成三项可丢弃环境实测：全新安装预演、`v2.0.0 -> v2.1.0` 原地升级（Schema `v4 -> v5 -> v6`）与回滚预演、仅凭单个 `--mode full` 归档在无外部 `master.key` 下的空白迁移恢复预演（0 旧会话复活、可查看密钥与历史分享全恢复）。
3. **GitHub 正式发布与公网复验**：
   - 完成 35 个新增提交全历史敏感信息扫描（`0` 泄露），显式推送全部开发与冻结分支、fast-forward 合并 `main`，创建 `v2.1.0` Annotated Tag 与 Latest Release `dx-wp v2.1.0`（附 `dxwp.py` 及 SHA-256）。
   - 完成全新公网 Clone 独立虚拟环境 28/28 测试、未修改 `install.sh` 真实联网一键全新安装验收与测试站切换至官方 `v2.1.0` Tag。
4. **生产实例无损原地升级与 `x-ui`/`Xray` 共存验收**：
   - 仅短暂停服网盘完成低资源一致性冷备，无损原地升级 `v2.0.0 -> v2.1.0`；通过可见 Chrome 全功能验收、跨服务器三端 SHA-256 传输验证与低资源 `--mode full` 完整迁移备份（持锁 `6.3 ms`）；精准清理全部临时验收数据后确认 `x-ui` / `Xray` / `Caddy` 进程与证书 100% 未变更。


## v2.2.0（2027-01-02）— 默认无单文件上限、动态容量管理与管理员存储设置
- 取消 10 GiB 硬编码默认单文件上限，实现基于实时 `shutil.disk_usage`、安全预留、并发预留扣减、用户配额与管理员自定义上限（Schema v7 `app_settings`）的统一权威容量引擎。
- 新增管理员专属「存储设置」（`/settings/storage`）桌面与移动端响应式页面。
- 修复 `install.sh` 自定义 `R2_DRIVE_APP_DIR` 的 `verify_service()` 校验与 Debian 11 Python 3.9 `python-multipart 0.0.20` 兼容性。
- 在 188 → 192 公网环境完成 `10 GiB + 64 MiB` 真实断点续传（峰值 RSS 46.46 MB）及 6 场景零历史独立 AI 盲测、28 项可见 Chrome 验收。
