# ADR-0018: 统一同名冲突业务规则、Schema 版本管理与独立巡检/手动备份工具

- 状态：Accepted（开发分支 `codex/dx-wp-hardening-and-acceptance`，待正式发布）
- 日期：2026-12-30

## 问题与背景

1. 原实现仅在移动操作中检测同名冲突，而创建文件夹、上传文件与重命名均允许在同目录制造重名项，体验不一致且容易混淆。
2. SQLite 缺少显式 Schema 版本记录，且缺少只读孤立文件巡检与标准化手动完整备份/恢复工具。
3. 需评估 `app.py` 是否进行大规模拆分，同时确保 Debian 一键安装脚本和零前端构建链保持简单稳定。

## 决策

1. **统一同名冲突规则（保护历史重名数据）**：
   - 新建文件夹（网盘/图床）：同用户、同分类、同父目录存在同名项时返回 `409`，前端保持弹窗打开、保留已输入名称并展示行内错误；跨父目录或跨分类仍允许同名。新建图床目录不再生成冗余未使用的 `share_token`（存为 `NULL`）。
   - 重命名（文件/文件夹）：重命名为自身原名保持幂等；与同目录其他项冲突返回 `409`，保留原 ID、分享 Token、排序及前端用户输入。
   - 文件上传（网盘/图床）：后端支持 `conflictPolicy`（`cancel` / `skip` / `rename` / `auto_rename`），绝不静默覆盖旧文件；前端首次按 `cancel` 提交，遇 `409` 弹出「同名文件冲突」弹窗，支持「自动重命名（`name (1).ext`）/ 跳过 / 取消」与「对本批次后续同名冲突使用相同选择」。
   - **历史重名兼容**：不在数据库加装破坏性 `UNIQUE` 索引，历史库中已存在的同名记录完整保留、可读可下载可管理。
2. **轻量 Schema 迁移与不强加 SQL 外键**：
   - 引入 `schema_migrations(version, name, applied_at)` 表并同步维护 `PRAGMA user_version`（当前版本 `4`），每个迁移在 `BEGIN IMMEDIATE` 事务内原子执行，支持旧库幂等升级。
   - 因 `parent_id = 'root'` / `folder_id = 'root'` 为虚拟根哨兵（非 `folders` 行），强行开启 SQLite `FOREIGN KEY` 需重建表并改动虚拟根模型，风险远大于收益；改为事务内引用校验 + 只读巡检工具保障一致性。
3. **独立运维工具放入 `tools/`，保持 `app.py` 单文件运行入口**：
   - 经评估，`app.py` 约 2390 行仍保持零构建链与 `install.sh`/systemd 零改动兼容，暂不为了行数拆分运行主程序；将可独立执行的维护工具收敛到 `tools/dxwp_audit.py`（严格 `mode=ro` 13 项只读巡检）和 `tools/dxwp_backup.py`（基于 SQLite Online Backup API + SHA256 清单 + 路径重写的安全手动全量备份/恢复，绝不安装 cron 或 systemd timer）。
