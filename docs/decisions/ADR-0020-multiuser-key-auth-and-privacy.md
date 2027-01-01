# ADR-0020: 两角色多用户、高熵密钥认证、跨用户管理与默认私密规则

- 状态：已采纳（v2.1.0-rc.1）
- 背景：管理员需要在多台开发服务器上授权 AI 自动上传项目源码备份并由管理员统一下载，同时绝不向 AI 暴露管理员密码，且保持私人网盘极简体验（无商业化、无公开注册、无复杂 RBAC）。

## 决策

1. **严格两角色**：仅保留 `admin` 与 `user`，复用 `users.role` / `users.disabled`，新增 `note`、`quota_bytes`、`expires_at`、`api_key_hash`、`api_key_prefix`、`key_version`、`last_used_at`。创建普通用户时显式写入 `role='user'`，避免沿用旧表默认 `admin`。
2. **高熵密钥**：格式 `dxwp_sk_<43位base64url>`（`secrets.token_urlsafe(32)`，256 位熵）。数据库仅存 `api_key_hash`（SHA-256）与 14 字符非敏感前缀，明文仅在创建与重置时一次性返回。
3. **即时失效机制**：`sessions.key_version` 绑定 `users.key_version`。重置密钥、禁用或过期用户时立即校验失败并清理关联会话；禁用/过期期间该用户的公开分享链接同步停止访问（返回 404），防止已停用账户数据外泄。
4. **管理员跨用户管理**：管理员始终维持自身管理员会话与 CSRF，通过显式 `X-Target-User` 请求头（服务端严格校验 `auth_user.role == 'admin'`）操作目标用户空间，绝不冒充或签发普通用户会话。
5. **默认私密与历史兼容**：新上传网盘文件与新建网盘目录默认 `is_public = 0`、`share_token = NULL`。迁移 v5 为所有历史含有效 `share_token` 的 `drive` 目录回填 `is_public = 1`，保证历史分享 100% 兼容；同时公开目录浏览与下载严格过滤 `is_public = 1`，避免新上传的私密源码备份因位于旧公开目录而被意外暴露。
