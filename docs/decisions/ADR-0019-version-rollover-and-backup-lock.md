# ADR-0019: 自定义版本进位规则、跨进程备份一致性锁与共存安装保护

- 状态：Accepted（随 `v2.0.0` 发布）
- 日期：2026-12-30

## 决策

1. **项目自定义版本进位规则**：
   - 格式为 `v主版本.次版本.补丁版本`（`vX.Y.Z` annotated tag）。
   - 次版本达到 `9` 后，下一次次版本功能升级直接进位主版本并将次版本归零（`v1.9.1 -> v2.0.0`）；后续补丁为 `v2.0.1`，后续功能升级为 `v2.1.0`。
   - 主版本进位不代表允许破坏向后兼容性：`v2.0.0` 完整保留对 `v1.9.1` 数据库、文件 ID、`storage_path`、分享 Token、统计/限额与四类公开路径的兼容。
2. **跨进程点时间备份一致性模型**：
   - 单纯调用 SQLite Online Backup API 仅保证数据库内部一致性，在备份拷贝 `storage/` 期间若应用删除文件仍会出现 DB 与磁盘时间点错位。
   - 采用零依赖 POSIX 建议锁 `fcntl.flock`（`<data_dir>/.dxwp-write.lock`）：应用正常写操作持有共享锁 `LOCK_SH`（正常请求间零互斥开销）；`tools/dxwp_backup.py backup` 仅在「SQLite Online Backup 快照 + `storage/` 实体暂存」窗口内持有排他锁 `LOCK_EX`，随即释放锁再完成 SHA256 计算与 `.tar.gz` 压缩。
   - 经 Scenarios A–K（静止、并发上传/删除/移动/重命名/建删目录/分享切换/下载统计/排序、异常中断与空间不足）实测，每份成功备份均可独立恢复至空白目录并通过 `tools/dxwp_audit.py` 0 异常校验。
3. **`install.sh` 共存保护**：
   - 增加 `R2_DRIVE_SKIP_CADDY=1` 选项，并在修改 Caddy 或安装前只读预检 80/443 与 `APP_PORT` 占用，严禁停止或覆盖已有 Nginx/x-ui/Xray 服务；已有 Caddy 仅执行平滑 `reload`。
