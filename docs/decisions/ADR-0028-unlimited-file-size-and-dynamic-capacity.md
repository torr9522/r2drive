# ADR-0028: 默认不限制单文件大小、动态容量管理与管理员存储设置

- **状态**：已采纳并实施（dx-wp v2.2.0）
- **日期**：2027-01-02
- **关联组件**：`dxwp/config.py`, `dxwp/db.py`, `dxwp/storage.py`, `dxwp/admin_api.py`, `dxwp/api_v1.py`, `dxwp/api_docs.py`, `app.py`, `web/v21_ui.js`, `client/dxwp.py`, `install.sh`

---

## 1. 背景与决策动因

dx-wp v2.1.0 默认内置 10 GiB 硬编码单文件上限（`MAX_UPLOAD_BYTES = 10 * 1024**3`）。对于个人长期自用网盘而言，该固定值既限制了超过 10 GiB 的单文件备份归档，又在未来服务器硬盘扩容（数百 GiB / 数 TiB）时造成不必要的代码改动。

本 ADR 确立 dx-wp v2.2.0 的长期容量架构：**默认不限制单文件大小**，由服务器实时可用存储空间与用户个人配额动态决定上传边界，并向管理员提供免重启即时生效的「存储设置」界面。

---

## 2. 核心设计决策

### 2.1 默认不限制单文件大小与动态容量计算
- 所有容量查询与校验统一收敛到 `dxwp/storage.py` 的 `compute_upload_capacity()` 与 `check_upload_capacity()`。
- 每次调用实时读取 `shutil.disk_usage(BASE_DIR)`（永不缓存启动快照），确保未来磁盘扩容或跨机迁移后自动识别新容量。
- 容量计算公式：
  - `diskSafetyReserveBytes = max(R2_DRIVE_MIN_FREE_BYTES [默认 512 MiB], floor(diskTotalBytes * R2_DRIVE_MIN_FREE_RATIO [默认 5%]))`
  - `globalPendingUploadBytes = SUM(MAX(0, total_size - received_bytes))`（统计所有活跃且未过期会话尚未落盘的剩余字节；已写入 `.part` 的字节已由操作系统从 `diskFreeBytes` 中扣减，避免双倍计算）
  - `diskAvailableForUploadBytes = max(0, diskFreeBytes - diskSafetyReserveBytes - globalPendingUploadBytes)`
  - `maxUploadableBytes = max(0, min(diskAvailableForUploadBytes, availableQuotaBytes [若非 null], maxSingleFileBytes [若非 null]))`

### 2.2 管理员设置持久化与环境变量优先级（Schema v7）
- 数据库新增幂等迁移 `_mig_7_app_settings`（`SCHEMA_VERSION = 7`），创建轻量键值表 `app_settings(key PRIMARY KEY, value, updated_at)`，存储 `max_single_file_bytes`。
- 明确优先级与防误解规则：
  1. **未设置环境变量或 `R2_DRIVE_MAX_UPLOAD_BYTES=0`（默认）**：以数据库 `app_settings` 为准（默认 `null` 即不限制；管理员设置后免重启即时生效）。
  2. **运维显式设置 `R2_DRIVE_MAX_UPLOAD_BYTES > 0`**：作为**运维级硬上限（ceiling）**；最终生效值 `effective = min(db_limit, env_limit)`（若数据库为不限，则等于 `env_limit`），且管理界面通过 `configSource` 与显式横幅提示管理员，绝不静默丢弃或产生误导。
  3. **非法环境变量值（负数、小数、非数字、超范围）**：启动解析时直接抛出 `ValueError` 快速失败，绝不静默忽略或误解为允许/禁止。

### 2.3 单次直传请求保护与分片上传解耦
- 区分“业务单文件上限（默认不限）”与“单次 multipart 直传技术保护上限 `R2_DRIVE_MAX_DIRECT_UPLOAD_BYTES`（默认 256 MiB）”。
- `POST /api/upload`、`POST /api/image-host/upload`、`POST /api/v1/upload` 在调用 `parse_form()` 之前即依据 `Content-Length`（预留 1 MiB `MULTIPART_OVERHEAD_MARGIN`，避免卡在精确字节边界时被表单头误拒）执行容量与直传上限预检；超出直传上限返回 `413 DIRECT_UPLOAD_TOO_LARGE` 并明确引导使用 `/api/v1/uploads` 或 `/api/drive/uploads` 分片断点续传。

### 2.4 分片续传加固与流式内存恒定
- 分片写入（`write_upload_chunk`）在写盘前重新核验用户状态、有效单文件上限及动态磁盘余量，并同时支持 `Upload-Checksum` 与 `Upload-Chunk-SHA256` 分片校验。
- 捕获磁盘满 `OSError(errno.ENOSPC)`，自动回滚本次未完整分片至原 `Upload-Offset` 并返回 `507 INSUFFICIENT_STORAGE`。
- 全程使用 256 KiB 流式缓冲与单一 `.part` 原地 `os.replace`，内存占用与文件总大小无关（O(1) RAM），不产生合并二次写放大。
- `SOCKET_TIMEOUT_SECONDS` 默认提升至 120s，`client/dxwp.py` 默认 `--timeout` 提升至 300s，保障 10+ GiB 文件提交期服务端整盘 SHA-256 计算不发生超时。

### 2.5 错误语义严格分层
- `413 FILE_TOO_LARGE`：超出管理员/运维单文件大小上限
- `413 DIRECT_UPLOAD_TOO_LARGE`：单次 multipart 请求超出直传保护上限（请走分片续传）
- `413 QUOTA_EXCEEDED`：超出普通用户可用空间配额
- `413 CHUNK_TOO_LARGE`：单个分片超出 `maxChunkBytes`（16 MiB）
- `507 INSUFFICIENT_STORAGE`：服务器磁盘剩余空间不足或触发安全预留保护 / `ENOSPC`

### 2.6 兼容性与附带修复
- **向后兼容**：`v2.1.0`（Schema v6）原地升级至 `v2.2.0`（Schema v7）完整保留管理员、普通用户、加密密钥与主密钥、文件、目录、分享链接、下载统计与流量限制；原未显式设置限制的实例自动升级为“默认不限制单文件大小”。
- **Debian 11 Python 3.9 兼容**：所有 multipart 上传路径统一改为 `getattr(item, "content_type", None)`，兼容 `python-multipart 0.0.20` 缺少 `File.content_type` 属性的情况，图床仍严格强制校验扩展名与文件头魔数。
- **`install.sh` 自定义目录修复**：`verify_service()` 改为渲染实际变量（含自定义 `R2_DRIVE_APP_DIR`）后的临时 unit 文件再执行 `systemd-analyze verify`，彻底消除历史遗留的静态模板硬编码 `/opt/r2-drive` 问题。

---

## 3. 后果与风险控制
- 管理员需知悉：不限制单文件大小时，系统仍由服务器磁盘安全预留（默认 `max(512 MiB, 5%)`）和用户个人配额提供硬边界保护。
- 大文件上传期间服务端与客户端均应依赖 `GET /api/v1/storage` 预先判断 `maxUploadableBytes`，避免无效带宽消耗。
