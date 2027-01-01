# AGENTS.md

本文件是 Codex 和其他自动化开发代理进入 R2 Drive 仓库后的首要工作规范。

## 当前基线

- 项目：`dx-wp`（原名 R2 Drive Personal Edition）
- GitHub：`torr9522/r2drive`
- 当前应用正式版本：`v2.0.0`（2026-12-31 发布，GitHub Latest Release：`dx-wp v2.0.0`）
- 正式 Tag：`v2.0.0`（annotated tag，`v2.0.0^{}` = `3b4bc3c94645b191a5249dceae4efd5fd496e2db`，唯一事实来源）
- 历史正式 Tag：`v1.9.1`（`8a9ecd1902677e96982c2b56a88d7e45b34d94d7`，保持冻结不变）
- `main` 允许包含正式 Tag 之后的纯文档交接提交；安装脚本默认按远程最新 `vX.Y.Z` annotated tag（当前为 `v2.0.0`）安装
- `v2.0.0` 统一展示品牌为严格小写 `dx-wp`，遵循 [docs/DESIGN_SYSTEM.md](docs/DESIGN_SYSTEM.md)，包含全站线性 SVG 设计系统、会话绑定 CSRF、登录失败限速、分层安全响应头/CSP、统一同名冲突规则、`schema_migrations` v4、13 项只读巡检 `tools/dxwp_audit.py`、带跨进程写锁保护的手动全量备份/恢复 `tools/dxwp_backup.py` 与多服务共存版 `install.sh`；运行层（`torr9522/r2drive`、`r2-drive`、`/opt/r2-drive`、`R2_DRIVE_*`、SQLite 与四类分享路径）保持 100% 兼容

## 开始工作前

按顺序完整阅读：

1. `README.md`
2. `AGENTS.md`
3. `docs/README.md`
4. `docs/CURRENT_BASELINE.md`
5. 与任务相关的架构、ADR、测试和兼容性文档

以当前源码为最终事实。用户描述、旧文档和历史提交只能解释背景，不能覆盖当前实现。修改前先通过 `rg`、Git 历史和测试理解调用链；涉及外部依赖时核对官方文档、许可证和当前维护状态。

## 不可破坏的契约

- 不得无迁移方案地删除或重建 SQLite 数据。
- 保持旧文件/文件夹 ID、`storage_path`、分享 Token、下载统计和流量限制。
- 保持 `/public/<token>`、`/public/<token>/<filename>`、`/share/<token>`、`/share/folder/<token>`。
- 网盘与图床必须继续按 `drive` / `image_host` 分类隔离。
- 手动顺序必须按用户、分类、父目录和项目类型隔离；文件夹组始终在文件组之前。
- 移动只能改变逻辑父目录、必要的冲突重命名和排序键；不得改变文件/目录 ID、`storage_path`、Token、统计或限额。
- 文件夹不得移动到自身或后代；父目录和后代同时选择时只移动祖先。
- 排序请求必须提交完整同级同组集合，并在事务内验证；搜索结果不得持久化排序。
- 上传任务必须独立于页面生命周期，目标目录在入队时冻结。
- 上传进度、Toast 或搜索输入不得触发整页 `render()`；避免恢复滚动跳动、焦点丢失和任务状态丢失。
- HTML `hidden` 是空状态、搜索过滤、Toast 和工具栏的行为契约；不得让组件 `display` 样式覆盖它。目录空状态只在加载完成且文件和子文件夹均为 0 时显示，搜索无结果使用独立提示。
- 展示品牌严格小写 `dx-wp`（支持 `R2_DRIVE_SITE_NAME` 自定义覆盖），与运行层标识严格分离；全站遵循 [docs/DESIGN_SYSTEM.md](docs/DESIGN_SYSTEM.md) 的统一线性 SVG 与色彩变量，不得退回 Emoji/Unicode 操作图标或引入外部 CDN。
- 桌面端（`>=921px`）与移动端（`<=920px`）在任何断点只能显示一个顶栏，且桌面 `<header>` 必须位于 `.mobile-header` 之前的 DOM 位置。
- 桌面操作按钮采用 4 组内联 SVG（保持 `title`、`aria-label`、32×32px 最小点击区、宽屏短标签和四类历史分享路径兼容）；移动端使用显式语义类名保留 4 按钮与完整 Action Sheet（禁止 `nth-child` 隐藏）。已公开文件/目录重复 `PATCH {isPublic:true}` 不得意外轮换有效 Token，剪贴板失败不得显示复制成功。
- 分享页使用 `box-sizing: border-box` 与 `100dvh`，一屏可容纳时不得出现多余纵向滚动条；单文件分享 CTA 保持 `>下载文件</a>` 语义，文件夹分享页每文件保留独立下载按钮。
- 流量限制弹窗采用 `B / KB / MB / GB` 自适应精确回显，不得将小额非零限额四舍五入显示为 `0`；反向代理头 `X-Forwarded-*` 仅在受信任回环代理或 `R2_DRIVE_TRUST_PROXY=1` 时生效。
- 不引入框架或大型上传组件，除非收益、迁移成本和长期维护责任已经形成新的 ADR。

## Codex 工作规范

1. 研究现有实现，不凭单一问题描述直接改代码。
2. 优先复用成熟实现，但不得复制许可证不兼容的代码。
3. 保持修改范围与需求一致，不顺手重构无关代码。
4. 数据库变更必须增量、幂等，并添加旧库迁移测试。
5. API 或分享行为变更必须先更新兼容性评估。
6. 前端修改必须检查上传、搜索、焦点、滚动、Modal、Toast 和移动视口。
7. 修改后执行与风险相称的 HTTP 和浏览器测试。
8. 同步更新相关文档、开发历史和 `docs/CURRENT_BASELINE.md`。
9. 每个 commit 保持单一目的、可回退、说明真实。
10. 不擅自部署生产环境、删除生产数据、发布 Tag 或 Release。
11. 不操作其他 GitHub 仓库、服务器或域名。
12. 不向 Git 提交密码、Token、Cookie、私钥、生产数据库、真实用户文件或生产日志。

## 新功能流程

```text
需求分析
  -> 阅读当前基线、兼容性和历史 ADR
  -> 研究成熟方案及许可证
  -> 写清方案、数据/API影响和回滚方式
  -> 实施最小修改
  -> HTTP/浏览器/迁移测试
  -> 更新文档和 CURRENT_BASELINE
  -> Git commit
  -> 交接记录
```

## 最低验证

```bash
git diff --check
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python -m py_compile app.py
.venv/bin/python -m unittest -v tests/test_app.py
```

前端、上传或移动端变更还需运行 `tests/browser_acceptance.mjs`。排序、移动、数据库或分享变更还必须运行 `tests/file_management_acceptance.mjs`；空状态、移动分享或分享页变更还需运行 `tests/ui_regression_acceptance.mjs`；品牌、断点布局、小额流量限额与多浏览器（Chromium/Firefox/WebKit）变更还需运行 `tests/dx_wp_design_acceptance.mjs`；CSRF、安全响应头与同名冲突变更还需运行 `tests/round4_hardening_acceptance.mjs`。具体环境见 `docs/TESTING.md`。下载统计测试在 `v1.9.1` 中存在时序敏感性（开发分支已改为有界轮询），不得通过删除断言掩盖，见 `docs/KNOWN_ISSUES.md`。

## 发布规则

- 正式版本只使用 `vX.Y.Z` annotated tag，采用项目自定义进位规则：次版本达到 `9` 后下一次功能升级进位主版本并归零次版本（如 `v1.9.1 -> v2.0.0`，后续补丁 `v2.0.1`、功能 `v2.1.0`）；主版本进位不得破坏历史数据、API 与分享链接兼容（见 ADR-0019）。
- 禁止移动、覆盖历史 Tag，禁止 `git push --tags`。
- 发布前确认 worktree clean、远程 `main` 未漂移、迁移和回归通过。
- 安装脚本必须明确解析到目标 Tag 的 peeled commit。
- 推送使用普通 fast-forward；禁止 force push。
- Release 仅在用户明确授权后创建，并记录实际测试和剩余风险。
- 数据库升级前备份 SQLite 与 `storage/`，部署后验证旧链接、Range、统计和服务重启。
- 回滚代码不能回滚数据库结构；先核对目标旧版本能否读取当前 schema。
- `v1.8.3` 不认识 `sort_order` 但会忽略额外列；正式升级仍须先备份数据库和 `storage/`，且不得用回滚代码删除新列。

完整流程见 `docs/RELEASE_PROCESS.md`。

## v2.1.0-rc.1 本地候选基线与新增契约

- 当前远程正式基线保持 `v2.0.0`（`v2.0.0^{}` = `3b4bc3c94645b191a5249dceae4efd5fd496e2db`）不变。
- 本地已验收候选分支为 `codex/dx-wp-v2.1.0-multiuser-ai`（冻结分支 `freeze/dx-wp-v2.1.0-local-accepted`，未推送、未打 `v2.1.0` 正式 Tag），数据库结构升级至 `schema_migrations` v5。
- 模块化目录：`dxwp/`（`config.py`、`db.py`、`errors.py`、`security.py`、`server.py`、`utils.py`、`auth.py`、`storage.py`、`admin_api.py`、`api_v1.py`）、`web/`（`v21_ui.css`、`v21_ui.js`）、`client/dxwp.py`、`docs/openapi.yaml`；`app.py` 保持兼容启动入口，服务器仍仅依赖 `python-multipart`。

### v2.1 新增不可破坏的契约

- 仅允许 `admin` 与 `user` 两种角色；严禁开放匿名自助注册。
- API 密钥使用 `dxwp_sk_` + 256 位随机熵，数据库仅保存 SHA-256 哈希与前缀；任何日志、API 列表与「AI 使用说明」模板均不得回显完整密钥。
- 管理员跨用户操作必须显式通过 `X-Target-User` 请求头（或下载路由 `userId` 参数），严禁切换或覆盖管理员自身 Cookie 会话。
- 新建网盘文件与目录必须默认 `is_public=0`；图床保持 `is_public=1`；历史公开目录仅向匿名访客展示活跃归属者且 `is_public=1` 的子项。
- 登录密钥与公开分享生命周期解耦（ADR-0023）：重置密钥仅吊销旧密钥与旧会话，保持原有公开分享链接、Token 与统计不变；禁用/到期暂停公开分享访问且不破坏 Token，重新启用或延期后可恢复（显式取消的分享永不复活，旧会话永不复活）；删除用户彻底吊销并清理全部数据。
- 分片上传仅允许单 `.part` 顺序偏移量写入（1× 磁盘占用），受用户配额和全局磁盘安全预留双重约束。
- 备份工具 `tools/dxwp_backup.py` 保持严格手动触发，禁止安装 cron 或 systemd timer。

### v2.1.0-rc.3 新增硬性契约

- 本地最新冻结候选分支为 `freeze/dx-wp-v2.1.0-rc3-accepted`（研发分支 `codex/dx-wp-v2.1.0-rc3-viewable-keys`，数据库升级至 `schema_migrations` v6，暂未推送 GitHub 或发布 `v2.1.0` 正式 Tag）。
- `users` 表新增 `api_key_encrypted` / `api_key_key_id`，使用独立主密钥文件（`<data_dir>/secrets/master.key`，权限 `0600`）以 AES-256-GCM 加密；严禁将主密钥写入源码、Git 或普通数据归档包，严禁在主密钥缺失时静默生成新主密钥覆盖旧数据。
- 普通 API 认证继续走 `api_key_hash` 摘要校验，`/api/admin/users` 列表接口严禁返回明文密钥；仅管理员可通过 `GET /api/admin/users/<id>/key`（`Cache-Control: no-store`）按需读取。
- 导航状态单一真相源为标签页独立 URL（History API），严禁将 `managingUser` 或当前目录写入全局共享 `localStorage`，严禁在 URL 中携带任何密钥/密码/Token。

### v2.1.0-rc.4 新增硬性契约

- 本地最新冻结候选分支为 `freeze/dx-wp-v2.1.0-rc4-accepted`（研发分支 `codex/dx-wp-v2.1.0-rc4-ai-integration`，应用与 CLI 版本 `v2.1.0-rc.4`，Schema v6，暂未推送 GitHub 或发布 `v2.1.0` 正式 Tag）。
- `/api/v1`、`/api/v1/`、`/api/v1/openapi.yaml`、`/api/v1/openapi.json`、`/api/v1/llms.txt` 为严格的 `GET/HEAD` 匿名只读文档白名单，严禁包含管理员接口、真实用户名、密钥或内部路径，且绝不放松其他 `/api/v1/*` 私有接口的 Bearer 鉴权。
- `GET /api/admin/users/<id>/key.env` 仅管理员可访问（`no-store`、`noindex`），输出严格为 UTF-8 无 BOM 的单行原始 Key（无变量名、无换行、无空格）。
- `tools/dxwp_backup.py backup --mode full` 生成包含 `secrets/master.key` 的单一 `0600` 高敏感迁移归档，严禁提交 Git 或公开暴露；源码恢复使用 Git Bundle，业务与主密钥恢复使用 `--mode full` 完整迁移归档。
