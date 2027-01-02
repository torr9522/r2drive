# 发布流程

## 版本模型

只发布 `vMAJOR.MINOR.PATCH` 正式 annotated tag。没有 RC/Beta/Alpha 通道。历史 Tag 不移动、不覆盖；禁止批量 `git push --tags`。

## 发布前

1. 从最新 `origin/main` 建分支，完成代码、迁移、测试和文档。
2. 更新 `CHANGELOG.md` 和 `docs/CURRENT_BASELINE.md`。
3. 执行 `git diff --check`、Python 编译、HTTP 回归、必要浏览器验收和敏感扫描。
4. 用旧数据库 fixture 验证迁移，制作真实部署备份/回滚方案。
5. 合并后确认远程 main 仍是预期祖先，worktree clean。

## Tag 和 Release

```bash
git fetch origin main --tags
git tag -a vX.Y.Z <verified-commit> -m 'R2 Drive vX.Y.Z'
git push origin refs/heads/main
git push origin refs/tags/vX.Y.Z
git rev-parse 'vX.Y.Z^{}'
```

只在明确授权后创建 GitHub Release，并确认非 draft、非 prerelease、Latest 指向目标。若版本名已存在且目标不同，停止并选择下一个版本，绝不移动旧 Tag。

## 安装选择规则

`install.sh` 无参数时通过远程 Tag 名排序选择最新 `vX.Y.Z`，验证 tag 对象类型为 `tag`，再取 peeled commit 并 detach checkout。文档提交在 Tag 后进入 main 不会被默认安装。

## 部署门禁

- 备份数据库和 storage。
- 固定传入目标版本，不依赖当时最新值。
- 验证服务 commit 等于 `tag^{}`。
- 检查数据库、旧分享、Range、Cookie、上传和服务重启。
- 共享 Caddy 检查其他站点前后状态。

## 生产原地升级

1. 只读确认服务器身份、当前 commit/Tag、数据路径、Caddy 证书指纹和其他服务。
2. 停止 `r2-drive`，保持 Caddy 和其他服务运行；备份源码、SQLite、storage、systemd 和 R2 站点片段。
3. 对备份数据库副本用新代码执行迁移预演，比较 ID、Token、路径、统计、限额和 integrity check。
4. 从独立准备目录校验 `tag^{}`，停服务后原子切换代码；不运行全新安装或重建 Caddy。
5. 启动后检查登录、数据总量、旧分享、Range、新功能、服务重启和其他服务。
6. 验收后保留受限的升级前备份，不自动删除生产回滚点。

## 回滚

保留部署前应用数据备份和旧站点/服务片段。应用失败可恢复旧 Tag，但若新版本已经写入旧程序不理解的数据语义，应恢复成套数据库和 storage 备份。不得只回滚源码后继续写生产数据。

## v1.9.0 发布记录

- 发布时间：2026-10-30
- 应用 commit / `v1.9.0^{}`：`63e0c7ebaedcab0730e1b7faf53297dbb9dfa4b7`
- Release：`https://github.com/torr9522/r2drive/releases/tag/v1.9.0`
- 最终候选在 Debian 12 测试机完成 HTTP/SQLite 和两套 Chromium 验收后才创建 Tag
- 生产先制作一致性回滚备份并对副本预演迁移，再复用现有虚拟环境原地切换；未运行 `install.sh`
- 正式迁移、原凭据登录、原分享、证书指纹、数据/实体摘要、功能和服务重启均通过
- Tag 后的生产交接文档提交只进入 `main`，不得移动 `v1.9.0`

## v1.9.1 发布记录

- 发布时间：2026-10-30
- 应用 commit / `v1.9.1^{}`：`8a9ecd1902677e96982c2b56a88d7e45b34d94d7`
- Release：`https://github.com/torr9522/r2drive/releases/tag/v1.9.1`
- 只包含目录/搜索空状态、移动分享入口、剪贴板反馈、文件夹分享下载按钮及验收脚本修复；无数据库、依赖、systemd 或 Caddy 变化
- 最终 commit 在 Debian 12 测试机通过 9/9 HTTP/SQLite、专项界面、原上传和文件管理 Chromium，以及 Playwright WebKit 验收
- 生产从 `v1.9.0` 原地切换；新建 `pre-v1.9.1-20261030T121906Z` 完整备份，并保留 `pre-v1.9.0-20261030T100541Z`
- 原凭据、Session ID、数据/实体、分享、统计/限额、证书、ACME、Caddy 和 x-ui 验收通过
- 未做真实 iPhone Safari、Firefox、高并发或长期运行测试；Release 和已知问题均保留该限制
- Tag 后的生产交接文档只进入 `main`，不得移动 `v1.9.1`

## 升级与维护工具检查补充（v2.0.0 起）

- 生产升级前优先使用 `tools/dxwp_backup.py backup` 创建带 SHA256 清单的 SQLite Online Backup 一致性快照，并在升级后运行 `tools/dxwp_audit.py` 确认 `schema_migrations` 到达最新版本且异常数为 `0`。
- 禁止为升级或测试自动开启 cron / systemd timer 定时备份。

## 版本号进位规则（ADR-0019）

- 版本格式：`v主版本.次版本.补丁版本`（如 `v1.8.3 -> v1.9.0 -> v1.9.1 -> v2.0.0 -> v2.0.1 / v2.1.0`）。
- 当次版本达到 `9` 后，下一次功能升级直接进位主版本并将次版本归零（不发布 `v1.10.0`）。
- 仅发布正式 annotated tag，不发布 beta/alpha/rc 预发布标签。
- 主版本进位不改变向后兼容红线：必须继续兼容旧库增量迁移、原文件 ID、`storage_path`、分享 Token、统计/限额与四类历史公开路径。

## v2.0.0 发布记录

- 发布时间：2026-12-31
- 展示品牌：`dx-wp`（运行层 `torr9522/r2drive` / `r2-drive` / `/opt/r2-drive` / 四类分享路径保持 100% 兼容）
- Annotated Tag 对象：`ef5990f749ca0a975196b650949665a5fe8ea0e7`
- 应用 commit / `v2.0.0^{}`：`3b4bc3c94645b191a5249dceae4efd5fd496e2db`
- Release：`https://github.com/torr9522/r2drive/releases/tag/v2.0.0`（标题 `dx-wp v2.0.0`，Latest）
- 历史 Tag `v1.9.1`（`8a9ecd1902677e96982c2b56a88d7e45b34d94d7`）保持冻结未动
- 包含四轮连续研发成果：全源码审计与边界修复、文件/文件夹操作线性 SVG 重构、分享 Token 幂等修复、全站 `dx-wp` 设计系统统一、会话绑定 CSRF + 登录限速 + 分层安全头/CSP、统一同名冲突规则、`schema_migrations` v4、`tools/dxwp_audit.py`、跨进程锁一致的手动备份/恢复 `tools/dxwp_backup.py` 与多服务共存版 `install.sh`
- 验证状态：独立公网克隆 16/16 单元测试与 0 断链通过、`install.sh` 默认解析 `v2.0.0` 通过、独立 Debian 12 测试机切换至 `v2.0.0` Tag 且全部 8 套 Playwright（Chromium / Firefox 135 / Playwright WebKit 18.4）与 Windows 真实桌面 Google Chrome 159（含 390×844 触摸模拟）0 错误通过、只读巡检 0 异常；真实物理手机浏览器标注 `NOT_TESTED_NO_DEVICE`
- 生产升级状态：原生产实例升级等待补齐专属生产 SSH 与管理员凭据；新生产实例部署待原生产升级验收通过后推进
- Tag 后的发布交接文档提交仅进入 `main`，未移动 `v2.0.0` Tag



## v2.2.0 发布记录（2027-01-02）
- 遵循用户自定义进位规则：`v2.1.0 -> v2.2.0`（功能升级）。
- 发布前完整冻结 `freeze/dx-wp-v2.2.0-accepted`，推送分支后 fast-forward `main` 并创建 Annotated Tag `v2.2.0` 与 GitHub Release `dx-wp v2.2.0`（附 `dxwp.py` 及 `dxwp.py.sha256`）。
