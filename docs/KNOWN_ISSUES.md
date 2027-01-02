# 已知问题与剩余限制清单

`v2.0.0` 为当前远程仓库与生产环境的正式发布基线；本地冻结基线 `freeze/dx-wp-v2.1.0-local-accepted`（候选版本 `v2.1.0-rc.1`）已完成多用户、密钥认证、AI API、官方 CLI、断点续传与低资源优化，并在独立测试机通过全量回归。以下按真实状态分类记录，不隐瞒任何缺口。

## 已在开发分支修复并验证无问题（待正式合并发布）

- **会话绑定 CSRF 防护**（`1fd24a9`，已验证）
- **登录失败限速与短期冷却**（`1fd24a9`，已验证）
- **分层安全响应头与零脚本分享页 CSP**（`1fd24a9`，已验证）
- **文件夹创建、文件/目录重命名、上传同名冲突统一与历史重名兼容**（`a9a5a80`，已验证）
- **新建图床文件夹冗余 `share_token` 清理**（`a9a5a80`，已验证）
- **SQLite `schema_migrations` 版本管理与 `PRAGMA user_version`**（`8e7f54c`，已验证）
- **13 项只读孤立文件与数据完整性巡检工具 `tools/dxwp_audit.py`**（`c07e1b6`，已验证）
- **手动全量备份/恢复工具 `tools/dxwp_backup.py` 与独立空白灾备实测**（`c07e1b6`，已验证；按用户要求不启用任何自动定时备份）
- **桌面端 `.mobile-header` 双顶栏、分享页多余滚动条、小额流量限额精度、登录失败保留用户名、移动端图床按钮对齐及 `36×36px` 触控区**（`ee474a0`、`344be30`、`6ac5ef1`、`34a6c8d`，已验证）
- **下载统计测试时序敏感性**（`9d982c8`，已验证）

## 缺少物理设备的未验收项（非发布阻断项，建议真机抽验）

- **真实 iPhone Google Chrome / iPhone Safari 硬件**：当前开发与测试环境无物理 iPhone 设备，记录为 `NOT_TESTED`（Playwright WebKit 18.4 模拟测试已 PASS，不能替代真机剪贴板授权、iOS 系统下载管理器与软键盘收起行为）。
- **真实 Android Google Chrome / Android 云手机硬件**：当前环境无物理 Android 设备、ADB 或已授权云手机，记录为 `NOT_TESTED`（Windows 桌面 Google Chrome 159 移动触摸模拟 390×844 已 PASS，不能替代真机 Android 文件管理器/相册选择与后台切回中断行为）。

## 尚未验证或当前不值得实施的长期工程项（非发布阻断项）

| 项目 | 分类 | 现状与理由 |
|---|---|---|
| SPA 移除 CSP `'unsafe-inline'` | 长期优化（非阻断） | 单文件 SPA 含内联 `<script>` 与 `onclick` 属性，已禁用 `'unsafe-eval'` 并对分享页启用严格零脚本 CSP；彻底移除 `'unsafe-inline'` 需先抽离静态 JS/事件委托并单独回归。 |
| `app.py` 进一步模块化拆分 | 目前不值得实施（非阻断） | 运维工具已抽离至 `tools/`；主程序保持单文件（~2390 行）可保持零构建链与 `install.sh` 兼容，当前重构风险高于收益。 |
| SQLite `FOREIGN KEY` 强制约束 | 目前不值得实施（非阻断） | `'root'` 为虚拟根哨兵，引入外键需高风险重建表并改变根模型；当前以 `BEGIN IMMEDIATE` 事务校验 + `tools/dxwp_audit.py` 只读巡检替代。 |
| 文件上传「覆盖替换现有文件」 | 需要业务决策（非阻断） | 为避免静默丢数或破坏既有分享 Token/统计，当前仅开放「自动重命名 / 跳过 / 取消」；若未来开放安全替换需先编写 ADR 定义原子替换与统计归属规则。 |
| 历史生产「分享链接错误」原始 URL | 证据缺口（非阻断） | 尚未取得生产历史失败链接且未连接生产机；代码层已修复可复现的 Token 轮换、空白容忍与代理头校验，若未来复现需结合脱敏路径和 Caddy 日志排查。 |
| Python 3.13 / 大目录 5000 项压测 / 高并发 | 尚未验证（非阻断） | 个人单用户网盘当前在 Debian 12 + Python 3.11 实机验收；未执行高并发或超大规模压测。 |
| `browser_acceptance.mjs` / `file_management_acceptance.mjs` 自动清理 | 维护限制（非阻断） | 历史旧脚本仍不自动清理夹具，须仅对可丢弃测试环境运行（新增的 `dx_wp_design_acceptance.mjs`、`round4_hardening_acceptance.mjs`、`ui_regression_acceptance.mjs` 均自带清理）。 |

## 发布阻断项评估

- **当前发布阻断项（P0/P1）**：**0 项**。代码、安全、数据可靠性、灾备恢复、桌面 Chrome 与跨浏览器自动化回归均已就绪，具备进入审阅并推送 GitHub 发布 `v1.10.0` 候选的条件（发布前仅建议在真机手机 Chrome/Safari 做一次快速人工抽验）。

## v2.1.0-rc.1 新增已知边界与限制

- **真实物理手机硬件（`NOT_TESTED_NO_DEVICE`）**：无物理 iPhone / Android 真机设备，移动端验收基于桌面 Chrome 移动触控视口（`375×812`、`390×844`、`430×932`）及 WebKit 18.4 模拟；上线前建议按需在个人手机抽验相册上传与剪贴板授权。
- **浏览器刷新后的分片续传需重新选择原文件**：受浏览器 File API 安全沙箱限制，刷新页面后前端会通过恢复横幅提示已上传进度，用户重新选择同名同大小原文件后即可从服务端精确 `offset` 继续上传（或点击放弃释放预留空间）；CLI (`dxwp resume`) 可直接无交互断点续传。
- **暂未推送远程与发布正式版本**：按本轮边界约束，`v2.1.0-rc.1` 仅保存在本地 Git、独立测试机与双端校验离机 Bundle 中；待用户最终审核后再合并 `main` 并发布 `v2.1.0`。

### v2.1.0-rc.2 状态补充

- `v2.1.0-rc.1` 中的密钥/禁用与分享耦合、CLI 无连接复用、备份恢复会话未清理及 2 份历史脚本未入库问题均已在 `v2.1.0-rc.2` 修复并验收通过。
- 剩余非阻断项：物理 iPhone / Android 真机仍为 `NOT_TESTED_NO_DEVICE`；浏览器刷新后需重新选择原文件（受浏览器 File API 安全沙箱限制）；本地冻结基线 `freeze/dx-wp-v2.1.0-rc2-accepted` 暂未推送远程。

## v2.1.0-rc.3 已修复缺陷与已知说明

- **已修复**：管理员跨用户浏览多级目录时按 F5 刷新直接退回管理员自己根目录（改为 History API URL 状态同步，见 ADR-0025）。
- **已修复**：多标签页同时管理不同用户缺少独立上下文及旧请求晚返回覆盖新页面的竞态风险（引入标签页独立 URL、标签页级 `sessionStorage` 滚动映射与 `_navSeq + AbortController`）。
- **已修复**：前端 `api()` 抛出异常未携带 `err.status` / `err.code` 导致分片上传 `409` 同名冲突检测失效。
- **已修复**：`v21_ui.js` 中 `_revealedKeys` 误放进 `logout()` 局部作用域、主密钥告警条误置于初始化表单、以及登录提交后未立即同步 `S.userId`/配额、重命名/删除后滚动跳顶、用户搜索框重绘失焦、移动端深层路径面包屑裁切等交互细节。
- **已知环境说明（非代码缺陷）**：测试机 `192` 上原有演示用户 `demo-ai` 经核查已处于 `key_version=2`（前缀 `dxwp_sk_cU-xFp`），而 Windows 本地旧文件 `dx-wp-test-user.env` 仍为 `key_version=1`（前缀 `dxwp_sk_SPoc`）。遵循“仅在摘要精确匹配时补录、严禁自动批量重置”的安全原则，本次保持 `demo-ai` 原状为历史摘要用户，未做自动重置；管理员后续可按需提供当前 `v2` 原密钥补录或在界面主动二次确认重置以开启随时查看/复制。

## v2.1.0-rc.4 已解决事项与残余边界说明

- **已解决**：原先 Windows 本机未安装 Python 导致 CLI 未在 Windows 端实测的遗留项，本轮通过隔离便携版 Python 3.11.9（测试后即清理，零系统污染）完成了 Windows 原生 CLI 全链路实测（`whoami`/`upload`/`download`/`rm` 与 SHA-256 一致）。
- **已解决**：此前需要管理员复制冗长客户端安装教程及单独保管 `master.key` 恢复文件的体验痛点，本轮已由 `/api/v1/` 文档入口、纯密钥 `.env` 下载、极简双模式 AI 提示词与 `--mode full` 单归档完整迁移备份彻底解决。
- **既有说明保持不变**：测试机 192 上历史演示用户 `demo-ai` 仍按安全原则保留为 `key_version=2` 历史摘要状态（未擅自重置）；无真机手机仍按约定标注 `NOT_TESTED_NO_DEVICE`（移动端触控已在 Chrome DevTools 375/390/430 验收通过）。

### v2.1.0 已知限制与注意事项

- **移动端物理真机未覆盖（`NOT_TESTED_NO_DEVICE`）**：已通过桌面 Chrome 移动端视口（`375×812`、`390×844`、`430×932`）完成布局与操作验收，但未在物理 iPhone / Android 真机上实测。
- **自定义安装路径与静态 systemd 模板**：`install.sh` 的 `verify_service` 默认校验 `deploy/r2-drive.service`（固定指向 `/opt/r2-drive/.venv/bin/python`），在标准 `/opt/r2-drive` 安装路径下完全正常；若自定义非默认 `R2_DRIVE_APP_DIR`，后续补丁版本可改为校验渲染后的临时单元文件。
- **完整迁移备份敏感性**：`tools/dxwp_backup.py backup --mode full` 生成的归档包含 `<data_dir>/secrets/master.key`（已强制 `0600`），仅限离线私密保管，切勿上传至公开网盘或提交 Git。


## v2.2.0 已修复的历史遗留项
- 已修复 `v2.1.0` 默认 10 GiB 硬编码单文件限制，现默认不限制单文件大小并由动态容量管理接管。
- 已修复 `install.sh` 使用自定义 `R2_DRIVE_APP_DIR` 时 `verify_service()` 误校验静态模板路径的问题。
- 已修复 Debian 11 Python 3.9 `python-multipart 0.0.20` 缺少 `File.content_type` 导致直传 500 的兼容性问题。
