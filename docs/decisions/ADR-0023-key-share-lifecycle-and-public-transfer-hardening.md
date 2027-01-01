# ADR-0023：登录密钥与分享生命周期解耦、公网大文件传输优化及备份加固

- **状态**：Accepted（本地已验收候选 `v2.1.0-rc.2`）
- **日期**：2027-01-01
- **关联文档**：[ADR-0020](ADR-0020-multiuser-key-auth-and-privacy.md)、[ADR-0021](ADR-0021-resumable-chunked-upload-and-low-resource.md)、[ADR-0022](ADR-0022-versioned-api-v1-and-dxwp-cli.md)

## 背景

在 `v2.1.0-rc.1` 复核中发现四类需要在正式发布前收口的可靠性与体验问题：
1. 禁用普通用户时直接清空了 `files.is_public` / `share_token` 与 `folders.is_public` / `share_token`，导致重新启用用户后历史分享无法恢复；同时文档对「重置密钥是否影响分享」的表述不够清晰。
2. `client/dxwp.py` 在每个分片均重建一次 `HTTPSConnection`，在跨境高延迟公网上上传 1 GiB 会产生上百次冗余 TCP/TLS 握手。
3. `tools/dxwp_backup.py` 在恢复时未清理旧 `sessions` 表（存在复活已吊销会话风险），且缺少 `SIGTERM` 临时目录清理、root 首建 `.dxwp-write.lock` 属主镜像及只读目录权限位校验。
4. 静态扩展资源 `/assets/v21_ui.*` 与 `/assets/dxwp.py` 误用了 `immutable` 强缓存，且两份历史回归脚本（`round2_acceptance.mjs`、`human_click_audit.mjs`）尚未纳入 Git。

## 决策

1. **登录凭据与分享生命周期解耦**：
   - **重置密钥**：仅轮换 `api_key_hash` / `key_version`、清空 `sessions` 与在途 `upload_sessions`，**绝不修改**文件、目录、`share_token`、`is_public`、统计、流量限额及图床地址。
   - **禁用 / 到期**：清空 `sessions` 与在途上传，通过公开路由实时校验 `u.disabled = 0 AND (u.expires_at IS NULL OR u.expires_at > now())` **暂停**对外分享访问，保留原 Token；重新启用或延长有效期后原有有效分享自动恢复（禁用期间由管理员显式取消的分享保持永久撤销，已删除会话绝不复活）。
   - **主动取消分享**：清空 `is_public = 0, share_token = NULL`，旧 Token 永久失效，再次分享生成新 Token。
   - **删除用户**：级联清理会话、上传会话、文件、目录、磁盘实体与用户记录，所有链接永久 `404`。
2. **公网传输与低资源兼顾**：
   - `client/dxwp.py` 升级为持久 HTTP/1.1 Keep-Alive 连接复用（外网经 Caddy HTTPS 复用于单条 TLS 会话），默认分片 `8 MiB`、流式缓冲 `256 KiB`；服务端 `app.py` 保持 `HTTP/1.0` 短连接避免 16 个工作线程被空闲长连接占满，兼顾高公网吞吐与 1 vCPU / 1 GB RAM 稳定性。
   - `/assets/v21_ui.*` 与 `/assets/dxwp.py` 改为 `Cache-Control: no-cache`；网盘公开文件响应 `Cache-Control: no-store` 确保撤销/禁用即时生效。
3. **备份恢复加固**：
   - `restore_backup()` 强制执行 `DELETE FROM sessions`，杜绝旧会话复活；注册 `SIGTERM` 清理钩子与 root 创建写锁属主镜像；默认采用 `--compression fast`（混合数据省半盘、RSS `<20 MiB`），纯媒体/归档大文件推荐 `--compression none`（持锁 `<10 ms`）。
