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
