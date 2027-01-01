# ADR-0026：API 根地址只读文档入口、纯密钥 ENV 文件与极简 AI 接入体系

- 状态：已采纳（`v2.1.0-rc.4`）
- 关联决策：[ADR-0022](ADR-0022-versioned-api-v1-and-dxwp-cli.md)、[ADR-0024](ADR-0024-encrypted-viewable-user-api-keys.md)

## 背景与外部方案研究

在个人私人网盘场景下，用户希望任何未接触过 `dx-wp` 的 AI 仅凭网盘 API 地址、普通用户 Key（或纯密钥 `.env` 文件）和一句自然语言要求，即可自主完成上传、下载、目录管理与 SHA-256 校验，而不需要用户粘贴冗长的 CLI 安装教程。

联网研究参考了 `llmstxt.org`（`llms.txt` v2.1 Markdown 规范）、OpenAPI 3.1 根发现端点实践、SFTPGo（User/Admin API 严格分离与源码内嵌 OpenAPI）、Cloudreve（统一版本前缀与结构化错误码）及标准 REST/`curl` 实践。我们明确**放弃**为单机轻量网盘引入独立 MCP Server、Swagger UI 大型前端资源包或常驻 AI 代理进程，避免增加内存/维护负担。

## 决策

1. **API 根地址兼作操作文档入口（`dxwp/api_docs.py`）**：
   - `GET/HEAD /api/v1` 与 `/api/v1/` 默认返回 UTF-8 Markdown（`text/markdown; charset=utf-8`）操作文档；传入 `?format=json` 或显式 `Accept: application/json` 返回机器可读发现清单（含端点表、限制与可选 CLI 的 SHA-256）。
   - 同步提供公开用户级 `GET /api/v1/openapi.yaml`、`GET /api/v1/openapi.json` 及 `GET /api/v1/llms.txt`，严格排除所有管理员接口、真实用户名、密钥与内部路径。
   - 文档链接优先取 `R2_DRIVE_PUBLIC_URL` 或经过可信代理与 Host 正则校验的 `handler.origin()`，绝不拼接访客输入。
2. **严格匿名白名单与业务权限隔离**：
   - 仅 `GET/HEAD` 访问白名单路径（`/api/v1`、`/api/v1/`、`/api/v1/openapi.yaml`、`/api/v1/openapi.json`、`/api/v1/llms.txt`）允许匿名只读；对任何其他 `/api/v1/*` 路径或非 GET/HEAD 请求，一律先执行 Bearer 密钥认证与账号状态/归属校验。
3. **原生 REST API 优先、CLI 保留为可选增强**：
   - `POST /api/v1/upload` 增强为同时接受查询参数 `?path=` 与 `multipart/form-data` 表单字段 `-F path=...` / `-F sha256=...` / `-F conflictPolicy=fail|cancel|skip|rename`。
   - `client/dxwp.py`（`2.1.0-rc.4`）保留全部断点续传与旧版 `--config` 兼容，新增 `--url` + `--key-file` 支持直接读取无变量纯密钥 `.env`（拒绝空文件、多行或 `KEY=value` 混用，严禁 `source`）。
4. **管理员按用户名下载纯密钥 ENV 与极简双模式 AI 提示词**：
   - 新增管理员受保护接口 `GET /api/admin/users/<id>/key.env`（`no-store`、`noindex`、安全单段文件名与 Windows 保留名防护、RFC 5987 Unicode 文件名），内容严格为 UTF-8 无 BOM 原始 Key，不含变量名、换行、空格或注释。
   - 同步支持 1 字符用户名（如 `a` → `a.env`）与中文用户名（如 `中文测试` → `中文测试.env`）。
   - 用户管理界面通过紧凑 `[AI接入]` 下拉菜单提供「直接 Key 模式（敏感）」与「ENV 文件模式（不含明文 Key）」两套极简提示词，末行固定为 `下面是我的要求：` 并保留旧版 CLI 完整配置复制与 API 地址复制。

## 后果

- 4 轮完全无历史上下文的独立黑盒 AI 子代理（直接 Key 上传、纯 Key `a.env` 上传、无 ID 下载最新压缩包、无密钥公开分享下载）在未安装 CLI 情况下全部**首次即成功**且 SHA-256 逐字节一致。
- 新增静态内存/CPU 开销极小，仍完全适合 1 vCPU / 1 GB RAM 轻量 VPS。
