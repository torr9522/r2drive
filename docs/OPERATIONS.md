# 运行维护

## 状态和日志

```bash
systemctl status r2-drive caddy --no-pager
systemctl show r2-drive -p MainPID -p User -p Group -p ExecStart
ss -ltnp | grep -E ':(80|443|8090)\b'
journalctl -u r2-drive -n 200 --no-pager
journalctl -u caddy -n 200 --no-pager
curl -fsS http://127.0.0.1:8090/api/status
curl -fsS https://drive.example.com/api/status
```

应用覆盖 `log_message()`，不输出默认访问日志。HTTP 500 也不输出堆栈，因此诊断信息有限；不要通过记录请求 Cookie 或上传内容来补日志。

## 常见问题

- 502：检查 R2 服务、8090 listener、虚拟环境和数据权限。
- 登录 Cookie 无 Secure：检查 Caddy 是否传 `X-Forwarded-Proto: https`，以及用户确实通过 HTTPS 访问。
- database locked：检查是否有长事务/外部写进程；当前连接 timeout 和 busy timeout 均为 15 秒。
- 上传 413：检查 `R2_DRIVE_MAX_UPLOAD_BYTES` 与反向代理限制。
- 分享 404：确认 Token 当前有效、文件未设私密/删除、目录属于 `drive`。
- Caddy 校验失败：先 `caddy validate`，不要循环重启或覆盖整个配置。

## 维护窗口

一致性备份、恢复和手工数据库检查应停止 R2 服务。Caddy 和其他站点无需随应用停止。重启后检查 `PRAGMA integrity_check`、服务状态和 HTTPS。

## 当前生产交接

- 生产应用基线：`v1.9.1` / `8a9ecd1902677e96982c2b56a88d7e45b34d94d7`
- 运行平台：Debian 12，`r2-drive` 专用用户，应用监听 `127.0.0.1:8090`
- 公开入口：`https://wp.68362596.xyz/`
- v1.8.3 升级前回滚点：`/root/r2-drive-backups/pre-v1.9.0-20261030T100541Z`，root `700`，约 780 MiB
- v1.9.0 升级前回滚点：`/root/r2-drive-backups/pre-v1.9.1-20261030T121906Z`，root `700`，约 779 MiB
- 备份内含完整旧应用目录、独立 SQLite Backup API 快照、systemd 单元和 R2 Caddy 站点片段；SQLite 与实体摘要已验证
- 当前 Caddy 与 x-ui 和 R2 Drive 同机运行；升级、恢复或故障处理不得修改/重启 x-ui，也不得删除 Caddy 全局 storage
- v1.9.1 升级未改变 schema、requirements、systemd 或 Caddy 配置；原 Session ID、数据、证书、ACME 账户和 x-ui 状态保持
- v1.9.1 生产验收后为 1 个用户、2 个文件夹、7 个文件和 7 个实体（`793149269` 字节），SQLite `integrity_check=ok`；这些数量仅用于本次迁移核对，不是容量承诺

回滚点含生产数据和认证材料，只允许 root 本机访问，不得复制到仓库、测试机或普通日志。删除该备份必须由用户另行决定。

## 权限

```bash
stat -c '%a %U:%G %n' /opt/r2-drive/data
find /opt/r2-drive/data -maxdepth 2 -printf '%m %u:%g %p\n'
```

修复数据所有权时只操作确认属于 R2 Drive 的 `/opt/r2-drive/data`，不要递归修改 `/opt`、`/var/lib/caddy` 或其他站点。

## 只读数据巡检与手动备份

- 日常巡检（严格只读，零写入/删除，正常返回 0、发现异常返回 2）：
  ```bash
  /opt/r2-drive/.venv/bin/python /opt/r2-drive/tools/dxwp_audit.py --data-dir /opt/r2-drive/data
  ```
- 升级或维护前手动完整备份（不启用自动定时备份）：
  ```bash
  /opt/r2-drive/.venv/bin/python /opt/r2-drive/tools/dxwp_backup.py backup \
    --data-dir /opt/r2-drive/data \
    --output /root/dxwp-backups/manual-$(date +%Y%m%d-%H%M%S).tar.gz
  ```
- 登录失败触发临时冷却（HTTP 429）时等待 `Retry-After` 秒后自动恢复，且不同来源 IP 之间互不影响。
