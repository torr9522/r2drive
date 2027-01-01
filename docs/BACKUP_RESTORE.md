# 手动完整备份与恢复指南

本项目遵循**按需手动备份**原则：不创建 cron 定时任务、不创建 systemd timer、不运行常驻后台备份守护进程。

## 一、创建手动完整备份

使用仓库内置的标准库工具 `tools/dxwp_backup.py`（采用跨进程 `fcntl.flock` 读写协调锁 + SQLite Online Backup API 实现点时间一致快照：应用写操作持 `LOCK_SH`，备份仅在数据库快照与存储实体暂存窗口持 `LOCK_EX`，随后立即释放锁再完成 SHA256 清单与压缩打包，无需停服或外部队列）：

```bash
/opt/r2-drive/.venv/bin/python /opt/r2-drive/tools/dxwp_backup.py backup \
  --data-dir /opt/r2-drive/data \
  --output /root/dxwp-backups/dxwp-backup-$(date +%Y%m%d-%H%M%S).tar.gz
```

备份内容与安全边界：
- **包含**：SQLite 一致性快照（用户、管理员认证、目录层级、文件与图床元数据、手动排序、分享 Token、下载统计、流量限制、Schema 版本）、全部网盘与图床实体文件以及含每个文件 SHA256 的 `manifest.json`。
- **不包含**：Caddy TLS/ACME 私钥、服务器 SSH 私钥、`.env` 凭据或其他站点/项目数据。
- **可靠性保障**：执行前预检目标磁盘剩余空间；先写入临时目录并验证快照 `PRAGMA integrity_check = ok`；先写 `.tmp` 压缩包、`fsync`、设为 `0600` 权限后原子 `os.replace` 发布，失败自动清理临时产物。

## 二、安全恢复与灾难恢复演练

恢复默认**禁止覆盖非空目标目录**，且在写入目标目录前先校验 tar 路径安全性（拒绝 `..`/符号链接穿越）、数据库 SHA256、`PRAGMA integrity_check` 以及每个实体的大小和 SHA256：

```bash
/opt/r2-drive/.venv/bin/python /opt/r2-drive/tools/dxwp_backup.py restore \
  --backup /root/dxwp-backups/dxwp-backup-YYYYMMDD-HHMMSS.tar.gz \
  --target-dir /tmp/dxwp-restored-data
```

如需覆盖已有目录（仅限确认已另存旧备份后），需显式追加 `--force`。恢复后可使用独立只读巡检工具验证零异常：

```bash
/opt/r2-drive/.venv/bin/python /opt/r2-drive/tools/dxwp_audit.py --data-dir /tmp/dxwp-restored-data
```

使用恢复目录独立启动验证：

```bash
R2_DRIVE_DATA=/tmp/dxwp-restored-data R2_DRIVE_HOST=127.0.0.1 R2_DRIVE_PORT=18095 \
  /opt/r2-drive/.venv/bin/python /opt/r2-drive/app.py
```

## 三、源码 Git Bundle 与业务备份分离

源码开发冻结使用的 Git Bundle（如 `dx-wp-round4-accepted-*.bundle`）与上述业务数据备份属于两套独立体系，均不得提交至 GitHub 仓库，且建议同时保留本机与离机副本并比对 SHA256。

## v2.1.0-rc.1 低资源硬链接流式备份

为避免在低内存（1 GiB RAM）或小磁盘 VPS 上手动备份造成 I/O 尖峰与 2× 空间放大，`tools/dxwp_backup.py` 在 v2.1 中新增以下保护：

- **同文件系统硬链接快照**：在持有 `LOCK_EX` 期间，优先对 `storage/` 与 `uploads/` 建立硬链接快照（仅元数据操作，不复制大文件实体），`sqlite3.backup()` 完成后立即释放写锁，随后在无锁状态下流式打包（`os.nice(10)` 降权）。1 GiB 不可压缩数据实测 `LOCK_EX` 持锁仅 **`9.2 ms`**，总耗时 **`5.4 s`**，临时空间放大由 `~2.25×` 降至 `~1.0–1.2×`。
- **压缩等级可控**：支持 `--compression none|fast|default`（大体积/不可压缩媒体与归档推荐使用 `--compression none` 或 `fast`）。
- **路径与并发安全**：自动拒绝把备份输出路径放在 `--data-dir` 内部（防递归打包），并通过独立 `.dxwp-backup.lock` 防止同时启动两个手动备份任务。
- **严格手动触发**：仍不启用任何 cron、systemd timer 或后台自动备份任务。

## v2.1.0-rc.2 18 场景可靠性验收与压缩模式选型

- `tools/dxwp_backup.py` 已在隔离环境中通过全部 **18 项场景（A–R）**：静态备份恢复、并发上传/删除/重命名/移动/分享切换/下载统计/用户变更、在途 `.part` 排除、并发双备份互斥锁、`SIGTERM` 信号中断零残留清理、临时快照与输出目录空间不足保护、跨文件系统 `copy-stream` 回退、只读目录拦截、覆盖旧备份失败时保留原有效归档、多用户恢复与旧会话不复活、损坏/截断归档拒绝恢复且不破坏原目录。
- **256.12 MiB 混合数据集（128 MiB 随机不可压缩 + 128 MiB 可压缩日志）三模式实测**：
  - `--compression none`：归档 `256.13 MiB`，耗时 `1.54 s`，持锁 `5.5 ms`，峰值 RSS `19.23 MiB`，Swap 增量 `0 MiB`，适合纯媒体/已压缩归档。
  - `--compression fast`（默认，gzip level 1）：归档 `128.98 MiB`（省盘 50%），耗时 `5.75 s`，持锁 `17.5 ms`，峰值 RSS `19.60 MiB`，Swap 增量 `0 MiB`，推荐作为 1 vCPU / 1 GB RAM / 15 GB 磁盘 VPS 的默认手动模式。
  - `--compression default`（gzip level 6）：归档 `128.48 MiB`（仅比 `fast` 小 0.5 MiB），耗时 `6.34 s`，峰值 RSS `19.65 MiB`。
- **回滚注意**：从历史备份恢复会将密钥哈希与分享状态回退至备份时间点，同时恢复流程会强制清空 `sessions` 表（需重新登录）；若备份后曾轮换密钥或撤销分享，恢复后请按需再次轮换或确认分享状态。

## 独立加密主密钥备份与恢复（v2.1.0-rc.3）

- 普通数据归档（`tools/dxwp_backup.py backup`）刻意**排除** `<data_dir>/secrets/` 目录，避免加密主密钥与数据归档或源码 Git Bundle 混存。
- 导出主密钥恢复材料（权限自动设为 `0600`，请单独离机妥善保管）：
  ```bash
  /opt/r2-drive/.venv/bin/python /opt/r2-drive/tools/dxwp_backup.py export-master-key \
    --data-dir /opt/r2-drive/data \
    --output /root/r2-drive-backups/dxwp-master-key.key
  ```
- 带主密钥的完整恢复（自动校验所有已加密用户密钥可正常解密）：
  ```bash
  /opt/r2-drive/.venv/bin/python /opt/r2-drive/tools/dxwp_backup.py restore \
    --backup /path/to/backup.tar.gz \
    --target-dir /path/to/restored-data \
    --master-key-file /root/r2-drive-backups/dxwp-master-key.key
  ```
- 若恢复时未提供 `--master-key-file`：数据库与实体文件仍完整恢复，原有普通用户 API 摘要认证可继续工作，管理员界面将明确提示主密钥缺失、查看密钥功能暂不可用，且系统不会静默覆盖生成新主密钥。

## 单归档完整迁移备份（`--mode full`，v2.1.0-rc.4 推荐）

面向换机迁移与整站恢复，现已支持通过**单个 `0600` 敏感归档**同时保存数据库、网盘与图床实体文件及内部加密主密钥 `secrets/master.key`，迁移时无需再单独保管或手动指定 `--master-key-file`：

```bash
# 1. 创建完整迁移备份（自动包含 secrets/master.key，输出 0600 高度敏感文件）
/opt/r2-drive/.venv/bin/python /opt/r2-drive/tools/dxwp_backup.py backup \
  --data-dir /opt/r2-drive/data \
  --output /root/r2-drive-backups/dxwp-full-migration.tar.gz \
  --mode full

# 2. 在新服务器空目录仅凭该单一归档完成整站恢复（自动恢复并验证内部主密钥）
/opt/r2-drive/.venv/bin/python /opt/r2-drive/tools/dxwp_backup.py restore \
  --archive /root/r2-drive-backups/dxwp-full-migration.tar.gz \
  --target-dir /opt/r2-drive/data
```

- **普通数据备份（`--mode data`）与完整迁移备份（`--mode full`）区别**：
  - `--mode data`：不含 `secrets/master.key`，适合常规数据留档；恢复后普通 API 摘要认证仍可用，如需恢复查看密钥能力需额外提供 `--master-key-file`。
  - `--mode full`：在同一跨进程写锁内一致打包 `secrets/master.key`，单一文件即可完整恢复管理员、普通用户、可查看/可下载密钥、所有文件/图片与公开分享 Token；恢复时自动清空旧 `sessions` 并取消未完成 `upload_sessions`。
- **与 Git Bundle 的职责边界**：Git Bundle 仅用于恢复源码与开发历史（绝不含主密钥与业务数据）；完整迁移归档仅用于恢复应用数据与内部主密钥，必须离线私密保存。
