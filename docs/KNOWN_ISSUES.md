# 已知问题与剩余限制清单

`v1.9.1` 为当前线上正式发布基线；本地冻结基线 `freeze/dx-wp-round4-accepted` 已完成四轮二次开发并在独立 Debian 12 测试机通过全量回归。以下按真实状态分类记录，不隐瞒任何缺口。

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
