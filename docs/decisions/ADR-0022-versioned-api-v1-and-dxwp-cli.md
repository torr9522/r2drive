# ADR-0022: 版本化 `/api/v1/` Bearer API 与零依赖官方 `dxwp` CLI

- 状态：已采纳（v2.1.0-rc.1）
- 背景：需要让 Codex、反重力等 AI 在任意 Linux/Windows 开发服务器上仅凭普通用户密钥安全、非交互地自动上传源码备份包并核验 SHA-256。

## 决策

1. **认证边界隔离**：`/api/v1/*` 严格使用 `Authorization: Bearer <dxwp_sk_...>` 无状态认证，不接受浏览器会话 Cookie，避免与网页端 CSRF 边界混淆；同时保持原有网页 `/api/*` 会话与 CSRF 契约 100% 兼容。
2. **统一错误与契约**：`/api/v1/*` 返回结构化 JSON（含机器可识别 `code` 与中文 `error`），准确区分 `400/401/403/404/409/413/429/460/507`，不暴露内部路径或异常栈，配套维护 `docs/openapi.yaml`（OpenAPI 3.1.0）。
3. **零外部依赖 CLI（`client/dxwp.py`）**：使用 Python 3.9+ 标准库实现，支持 `~/.config/dxwp/config.env`（POSIX 权限检查）、环境变量、`--json`、明确退出码、自动多级建目录、分片断点续传与本地/服务端双端独立 SHA-256 比对，且默认绝不删除本地源文件。
