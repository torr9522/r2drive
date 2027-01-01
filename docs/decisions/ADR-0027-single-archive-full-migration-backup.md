# ADR-0027：单归档完整迁移备份自动包含内部加密主密钥

- 状态：已采纳（`v2.1.0-rc.4`）
- 关联决策：[ADR-0018](ADR-0018-unified-naming-conflicts-and-manual-backup-tools.md)、[ADR-0019](ADR-0019-version-rollover-and-backup-lock.md)、[ADR-0024](ADR-0024-encrypted-viewable-user-api-keys.md)

## 背景

在 `v2.1.0-rc.3` 中，内部加密主密钥 `secrets/master.key` 需要单独通过 `export-master-key` 导出并在恢复时额外提供 `--master-key-file`。对个人用户换机迁移而言，单独长期保管另一份主密钥文件容易遗失且操作繁琐。

## 决策

在 `tools/dxwp_backup.py` 中明确区分两种手动备份模式（继续严禁自动定时任务）：

1. **普通数据备份（`--mode data`，保持历史兼容默认）**：仅包含 SQLite 快照与 `storage/` 实体，不含 `secrets/master.key`；恢复时普通 API 摘要认证仍可用，如需查看密钥可配合 `--master-key-file`。
2. **完整迁移备份（`--mode full`，推荐换机/整站灾备）**：
   - 在同一个跨进程写锁（`exclusive_snapshot_lock`）窗口内原子读取 SQLite 快照、`storage/` 硬链接与 `secrets/master.key`，校验库内全部已加密用户密钥均可由该主密钥解密后，打包为单一 `0600` 权限归档，并在 `manifest.json` 中标记 `formatVersion=3`、`backupMode="full"`、`sensitive=true` 及主密钥 SHA-256 与 `keyId`。
   - 严禁包含未完成临时上传、旧登录会话（恢复时显式清空 `sessions` 并取消残留 `upload_sessions`）、SSH 凭据、x-ui 数据或 GitHub 凭据。
   - 恢复命令 `dxwp_backup.py restore --archive <归档> --target-dir <空目录>` 无需提供 `--master-key-file`：在隔离暂存区完成空间预检、数据库/文件/主密钥 SHA-256 核验及全量密文试解密后，才原子写入目标目录并恢复 `secrets/master.key`（`0700`/`0600` 及匹配属主）。任何校验失败均拒绝写入，保护原目标目录且绝不静默生成新主密钥。

## 安全边界与风险提示

- 完整迁移备份同时包含业务数据与内部加密主密钥，属于高度敏感文件：Linux 默认 `0600`，严禁提交 Git、上传公共仓库或放置于公开静态目录，应与源码 Git Bundle 严格区分保存。
- 恢复到历史时间点快照时，被恢复的用户密钥也将回退到该备份时刻的有效状态（备份之后才重置的密钥会被还原为旧快照状态），运维应在回滚后按需核查或重置敏感凭据。
