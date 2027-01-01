# ADR-0024：普通用户访问密钥 AES-256-GCM 加密保存与独立主密钥隔离

- 状态：已采纳（`v2.1.0-rc.3`）
- 关联决策：[ADR-0020](ADR-0020-multiuser-key-auth-and-privacy.md)、[ADR-0023](ADR-0023-key-share-lifecycle-and-public-transfer-hardening.md)

## 背景

`dx-wp` 定位为个人私有网盘。在多服务器 AI 自动归档场景下，管理员需要随时在「用户管理」中重新查看、一键复制普通用户当前有效密钥或复制 `DXWP_URL + DXWP_API_KEY` 完整配置，而不再受限于“创建后仅显示一次”。同时必须满足以下安全与性能约束：

1. 普通 API Bearer 认证仍保持零解密开销（继续使用 `api_key_hash` SHA-256 校验）。
2. 不在 `/api/admin/users` 列表中批量返回明文密钥，不在日志、URL 或 `localStorage` 中持久化明文密钥。
3. 历史仅存摘要的用户（`legacy_unencrypted`）保持原认证能力不变，禁止自动批量重置。
4. 独立服务器加密主密钥缺失时禁止静默生成新密钥覆盖旧数据。

## 决策

1. **Schema v6 扩展**：`users` 表新增 `api_key_encrypted TEXT` 与 `api_key_key_id TEXT`，完整保留 `api_key_hash` 与 `api_key_prefix`。
2. **认证加密方案**：采用 PyCA `cryptography` 的 `AESGCM`（256-bit 密钥 + 96-bit 随机 Nonce），AAD 严格绑定 `dxwp:user-api-key:v1:{user_id}:{api_key_hash}`，防止跨用户密文替换。
3. **独立主密钥隔离与防覆盖保护**：
   - 默认路径 `<data_dir>/secrets/master.key`（目录 `0700`、文件 `0600`），亦支持 `R2_DRIVE_MASTER_KEY_FILE` / `R2_DRIVE_MASTER_KEY`。
   - 若数据库中已存在加密密钥行但主密钥文件缺失或损坏，服务拒绝静默重新生成，返回 `503 MASTER_KEY_MISSING`，同时不影响普通 API 摘要认证。
4. **受保护按需读取与补录接口**：
   - `GET /api/admin/users/<id>/key`：仅管理员可访问，响应强制 `Cache-Control: no-store, no-cache, must-revalidate`、`Pragma: no-cache`、`X-Robots-Tag: noindex`，返回 `apiKey`、`siteUrl`、`configText`。
   - `POST /api/admin/users/<id>/backfill-key`：仅当管理员提供的明文密钥 SHA-256 与数据库现有 `api_key_hash` 精确一致时才补录密文，不改动现有摘要、会话与分享链接；不匹配直接返回 `400 KEY_HASH_MISMATCH`。
5. **备份恢复隔离**：
   - 普通 `dxwp_backup.py backup` 排除 `secrets/`，不将主密钥混入普通数据归档或源码 Git Bundle。
   - 新增 `dxwp_backup.py export-master-key`（`0600`）与 `dxwp_backup.py restore --master-key-file <path>`，恢复后自动逐条验证全部加密密钥可正常解密。

## 后果

- 管理员可在网页刷新、退出重登、服务重启及灾备恢复后随时查看和复制普通用户有效密钥。
- 若仅恢复数据归档但未提供主密钥，普通用户 API 摘要认证仍可正常使用，界面清晰提示查看不可用并引导恢复主密钥。
