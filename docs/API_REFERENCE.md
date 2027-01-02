# HTTP API 参考

## 通用约定

- JSON 请求：`Content-Type: application/json`，最大 1 MiB；请求体必须为 JSON 对象（非对象在开发分支 `c52b2d5` 起明确返回 400）。
- 上传：`multipart/form-data`，字段 `folderId`（可省略，默认 `root`）和且仅一个 `file`。
- 成功通常返回 200；错误返回 JSON `{"error":"消息"}`。
- 除状态、初始化、登录、登出和公开分享外，API 都要求 `r2_drive_session` Cookie。
- 当前没有 CSRF Token；`SameSite=Lax` 是主要跨站保护，部署必须使用 HTTPS。

## 认证和状态

| Method | Path | 请求 | 返回/规则 |
|---|---|---|---|
| GET | `/api/status` | 无 | `{initialized, siteName}` |
| POST | `/api/initialize` | `{username,password}` | 首次创建 admin 和 Session；已有用户时 409 |
| POST | `/api/login` | `{username,password}` | 用户 DTO 并设置 Cookie；失败 401 |
| POST | `/api/logout` | 无 | `{ok:true}`，删除当前 Session |
| GET | `/api/me` | Cookie | `{username,role,csrfToken}`（旧会话自动补发令牌并写入 `dx_csrf` Cookie） |
| GET | `/api/stats` | Cookie | 当前用户 `drive` 文件的 `{totalFiles,totalBytes}` |

## 网盘

| Method | Path | 请求 | 行为 |
|---|---|---|---|
| GET | `/api/drive/folders` | 无 | 返回该用户全部 `drive` 目录 |
| POST | `/api/drive/folders` | `{name,parentId}` | 创建默认公开目录 |
| PATCH | `/api/drive/folders/<id>` | `{name}` | 重命名 |
| PATCH | `/api/drive/folders/<id>/public` | `{isPublic}` | 设为公开时若无 Token 则生成新 Token（已公开保持幂等），私密时清空 |
| DELETE | `/api/drive/folders/<id>` | 无 | 仅空目录；root 为 400，非空为 409 |
| GET | `/api/drive/files?folderId=<id>` | query | 返回当前目录 `drive` 文件 |
| POST | `/api/upload` | multipart | 上传默认公开文件 |
| PATCH | `/api/drive/files/<id>` | `{name?,downloadLimitBytes?}` | 至少一个字段；限额为非负整数 byte 或 null |
| PATCH | `/api/drive/files/<id>/public` | `{isPublic}` | 更新公开状态和 Token（已公开且有 Token 时保持幂等；私密再公开生成新 Token） |
| DELETE | `/api/drive/files/<id>` | 无 | 删除磁盘实体和记录 |
| GET/HEAD | `/api/drive/files/<id>/download` | 可带 Range | 私有 attachment 下载 |

## 通用排序与移动

| Method | Path | 请求 | 行为 |
|---|---|---|---|
| POST | `/api/items/reorder` | `{category,itemType,parentId,ids}` | 对当前同级同类型完整集合排序；成功 `{ok:true,ids}` |
| POST | `/api/items/move` | `{category,items,folderId,conflictPolicy}` | 通用单项/批量移动；返回 `{moved,skipped,failed}` |

`category` 只能为 `drive` / `image_host`，`itemType` 为 `folder` / `file`。排序 `ids` 必须无重复、最多 5000 个，并与服务端事务中读取的完整兄弟集合完全相等；目录已变化返回 409。

移动 `items` 最多 1000 项，每项为 `{type,id}`。`conflictPolicy` 为 `cancel`、`rename` 或 `skip`。目标目录不存在或跨分类为 404；`cancel` 遇同名为 409 并回滚。单项结果原因包括 `not_found`、`cycle`、`covered_by_parent`、`same_folder` 和 `name_conflict`。批量可归因失败使用 200 结果数组，调用方不能把 HTTP 200 等同于全部成功。

## 图床

| Method | Path | 请求 | 行为 |
|---|---|---|---|
| GET | `/api/image-host/folders` | 无 | 全部图床目录和直属图片数 |
| POST | `/api/image-host/folders` | `{name,parentId}` | 创建图床目录 |
| PATCH | `/api/image-host/folders/<id>` | `{name}` | 重命名 |
| DELETE | `/api/image-host/folders/<id>` | 无 | 仅空目录 |
| GET | `/api/image-host/files?folderId=<id>` | query | 当前目录图片 |
| POST | `/api/image-host/upload` | multipart | 校验扩展名、MIME、签名并上传 |
| DELETE | `/api/image-host/files/<id>` | 无 | 删除单图 |
| POST | `/api/image-host/files/batch-delete` | `{ids:[...]}` | 返回 `{deleted,failed}`，部分失败不回滚已成功项 |
| POST | `/api/image-host/files/batch-move` | `{ids:[...],folderId}` | 返回 `{moved,skipped,failed}` |

## 公共接口

| Method | Path | 说明 |
|---|---|---|
| GET/HEAD | `/public/<token>` | 文件实体；网盘 attachment、图床 inline |
| GET/HEAD | `/public/<token>/<filename>` | 兼容旧链接；路由只以 Token 定位，文件名段不参与查找 |
| GET/HEAD | `/share/<token>` | 文件信息 HTML，下载按钮指向旧兼容公开路径 |
| GET/HEAD | `/share/folder/<token>` | 文件夹 HTML，可用 `?folderId=` 浏览分享根目录的后代 |
| GET/HEAD | `/share/folder/<token>/file/<file-id>/download` | 仅允许分享根目录后代中的 `drive` 文件 |

文件和文件夹分享 HTML 路由对其他 Method 返回 405。`/public/` 在 `v1.9.1` 中缺少显式 Method gate，开发分支 `codex/antigravity-audit-v1.9.1`（`c52b2d5`）已补齐显式 `GET/HEAD` 限制（其他方法返回 405）；同时 `PATCH /api/drive/folders/root`、`PATCH /api/drive/folders/root/public` 与 `PATCH /api/image-host/folders/root` 明确返回 400。失效或不匹配返回 404。

## DTO

文件 DTO：

```json
{
  "id": "uuid",
  "folderId": "root-or-uuid",
  "name": "file.txt",
  "size": 12,
  "contentType": "text/plain",
  "fileCategory": "drive",
  "sortOrder": 0,
  "downloadCount": 0,
  "downloadBytes": 0,
  "downloadLimitBytes": null,
  "isPublic": true,
  "publicUrl": "https://host/public/token",
  "shareUrl": "https://host/share/token",
  "downloadUrl": "/api/drive/files/uuid/download",
  "updatedAt": 0
}
```

目录 DTO 为 `{id,parentId,name,isPublic,shareUrl,sortOrder,updatedAt}`；图床目录 DTO 为 `{id,parentId,name,folderCategory,imageCount,sortOrder,updatedAt}`。

## 下载状态

- `200`：完整实体或 HEAD。
- `206`：合法单 Range，带 `Content-Range`。
- `403`：本次响应会超过流量限额。
- `416`：Range 语法不支持或超出文件。
- 所有实体响应带 `Accept-Ranges: bytes`；不支持 multipart ranges。

## CSRF、限速与同名冲突约定（第四轮）

- **CSRF 请求头**：所有认证态状态变更请求（`POST/PUT/PATCH/DELETE`，含上传与 `/api/logout`）必须附带与当前会话匹配的 `X-CSRF-Token` 请求头，并满足同源校验；缺失或不匹配返回 `403`。
- **登录限速**：`/api/login` 连续失败超阈值返回 `429` 与 `Retry-After` 秒数头；单来源冷却不影响其他 IP 登录。
- **同名冲突**：
  - `POST /api/drive/folders`、`POST /api/image-host/folders`：同父目录同名返回 `409`。
  - `PATCH /api/drive/folders/<id>`、`PATCH /api/image-host/folders/<id>`、`PATCH /api/drive/files/<id>`：改名为同目录其他项返回 `409`；改回自身原名保持 `200` 幂等。
  - `POST /api/upload`、`POST /api/image-host/upload`：支持可选 multipart 字段 `conflictPolicy`（`cancel` 返回 `409`、`skip` 返回 `200 {skipped:true}`、`rename`/`auto_rename` 自动生成 `name (1).ext`；未传时默认 `auto_rename` 避免破坏直接 API 调用，前端 UI 首次传 `cancel` 以触发冲突选择弹窗）。

## v2.1.0-rc.1 新增接口与 `/api/v1/*`

完整的机器可读 OpenAPI 3.1 规范见 [docs/openapi.yaml](openapi.yaml)。

### 网页会话与管理扩展接口
- `POST /api/login/key`：普通用户访问密钥登录（支持速率限制、仅允许未禁用且未过期的普通用户）。
- `GET /api/me`：返回当前登录用户 `id`、`username`、`role`、`csrfToken`、`quotaBytes`、`usedBytes`、`reservedBytes`、`expiresAt`。
- `GET/POST /api/admin/users`、`PATCH/DELETE /api/admin/users/<id>`、`POST /api/admin/users/<id>/reset-key`、`GET /api/admin/users/<id>/delete-preview`、`GET /api/admin/users/<id>/ai-prompt`：仅管理员可用。
- `X-Target-User: <user_id>` 请求头（及下载接口 `?userId=<user_id>`）：仅管理员有效，用于对指定用户的 `/api/stats`、`/api/drive/*`、`/api/image-host/*`、`/api/upload`、`/api/items/*` 执行跨用户管理。
- `POST /api/drive/uploads`、`GET/HEAD/PATCH/DELETE /api/drive/uploads/<id>`、`POST /api/drive/uploads/<id>/complete`：浏览器与会话端单文件顺序偏移量断点续传。

### 版本化 AI 自动化接口（Bearer Token）
- 认证方式：`Authorization: Bearer <DXWP_API_KEY>`（无 Cookie、无 CSRF 依赖）。
- 端点：`GET /api/v1/whoami`、`GET /api/v1/status`、`GET/POST /api/v1/folders`、`POST /api/v1/folders/ensure-path`、`GET /api/v1/files`、`POST /api/v1/files/upload`、`GET/DELETE /api/v1/files/<id>`、`GET /api/v1/files/<id>/download`、`POST /api/v1/uploads`、`GET/HEAD/PATCH/DELETE /api/v1/uploads/<id>`、`POST /api/v1/uploads/<id>/complete`。
- 官方 CLI 静态分发：`GET /assets/dxwp.py`（零第三方依赖，Python 3.9+）。

### v2.1.0-rc.2 新增与补齐说明

- 新增 `POST /api/v1/folders/{folderId}/share`（文件夹公开/私密切换，与文件分享一致）。
- 官方 CLI `client/dxwp.py`（`2.1.0-rc.2`）新增持久 HTTP/1.1 Keep-Alive、`--skip-existing` 幂等跳过以及 `rename` / `mv` / `share` / `cancel` 子命令，完整覆盖文件生命周期管理。

## v2.1.0-rc.3 管理员密钥与单用户接口

- `GET /api/admin/users/<id>`（仅管理员）：返回单个用户元数据（不含明文 `apiKey`）与 `masterKeyStatus`；用户不存在返回 `404`（`code: "USER_NOT_FOUND"`）。
- `GET /api/admin/users/<id>/key`（仅管理员，`Cache-Control: no-store`）：按需解密并返回 `{userId, username, apiKey, keyVersion, siteUrl, configText}`；历史仅存摘要用户返回 `409 LEGACY_KEY_NOT_VIEWABLE`；主密钥缺失返回 `503 MASTER_KEY_MISSING`。
- `POST /api/admin/users/<id>/backfill-key`（仅管理员）：提交 `{"apiKey": "<原完整密钥>"}`，仅当其 SHA-256 与数据库现有 `api_key_hash` 完全一致时补录密文；不匹配返回 `400 KEY_HASH_MISMATCH` 且不改动原记录。
- 统一错误码扩展：所有 `/api/*` 错误响应均携带 `code` 字段（如 `FOLDER_NOT_FOUND`、`USER_NOT_FOUND`、`USER_DISABLED`、`USER_EXPIRED`），便于前端精确执行异常回退。
- 官方 CLI `client/dxwp.py`（`2.1.0-rc.3`）：`upload` 与 `resume` 新增 `--rate-limit <速率>`（例如 `500K`、`2M`，默认 `0` 不限速）用于弱网/平滑带宽场景。

## v2.1.0-rc.4 API 根文档入口、纯密钥 ENV 下载与 CLI `--key-file`

- **公开只读文档白名单（无需登录，`GET/HEAD`）**：
  - `GET /api/v1` / `GET /api/v1/`：默认返回 UTF-8 Markdown 操作文档（随应用版本 `v2.1.0-rc.4` 自动同步）；带 `?format=json` 或显式 `Accept: application/json` 返回机器可读发现清单（含可选 CLI SHA-256）。
  - `GET /api/v1/openapi.yaml` / `GET /api/v1/openapi.json`：公开用户级 OpenAPI 3.1 规范（不含任何管理员接口）。
  - `GET /api/v1/llms.txt`：简洁 `llms.txt` 索引。
- **单次上传表单增强**：`POST /api/v1/upload` 同时支持通过 URL 查询参数（`?path=/dxwp&sha256=...`）或 `multipart/form-data` 字段（`-F "path=/dxwp" -F "sha256=..." -F "conflictPolicy=rename|skip|fail|cancel"`）指定目标逻辑路径与摘要校验。
- **管理员纯密钥 ENV 下载**：`GET /api/admin/users/<id>/key.env`（仅管理员，`Cache-Control: no-store`、`X-Robots-Tag: noindex`），下载以安全化用户名命名的 `<username>.env`（UTF-8 无 BOM，仅含一行原始 Key，无变量名、无换行）。
- **CLI 纯密钥文件模式（`client/dxwp.py` 2.1.0-rc.4）**：
  ```bash
  python3 dxwp.py --url https://example.com/api/v1/ --key-file ./a.env whoami --json
  python3 dxwp.py --url https://example.com --key-file ./a.env upload ./archive.tar.gz --dir /dxwp --json
  ```
  严格拒绝空文件、多行或 `DXWP_API_KEY=` 变量格式，旧版 `--config` / `--profile` 保持 100% 兼容。


## v2.2.0 容量与存储设置接口补充
- `GET /api/v1/storage`：新增权威容量字段 `singleFileUnlimited`、`maxSingleFileBytes`、`dbMaxSingleFileBytes`、`envMaxSingleFileBytes`、`configSource`、`limitingFactor`、`diskTotalBytes`、`diskUsedBytes`、`diskFreeBytes`、`diskSafetyReserveBytes`、`globalPendingUploadBytes`、`recommendedChunkBytes`、`maxChunkBytes`、`directUploadMaxBytes`、`resumableSupported`。
- `GET / PUT / PATCH /api/admin/settings/storage`（仅管理员 Cookie + CSRF 会话）：读取与免重启更新全局单文件上限；普通用户访问返回 `403`。
- 新增/细化错误码：`413 FILE_TOO_LARGE`、`413 DIRECT_UPLOAD_TOO_LARGE`、`413 QUOTA_EXCEEDED`、`413 CHUNK_TOO_LARGE`、`507 INSUFFICIENT_STORAGE`。
