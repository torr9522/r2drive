# dx-wp v2.2.0 技术调研报告：默认无单文件上限与动态容量管理

## 1. 背景与长期目标

dx-wp v2.1.0 在 `dxwp/config.py` 中将 `MAX_UPLOAD_BYTES` 默认硬编码为 `10 * 1024**3`（10 GiB），且 `env_int(..., 1024)` 使 `0` 无法表达“不限制”。随着未来更换更大容量服务器（数百 GiB 至多 TiB），固定单文件上限会反复成为瓶颈；而简单把 10 GiB 改成 100 GiB / 1 TiB 只是推迟问题。

v2.2.0 的核心目标是建立**默认不限制单文件大小、由实时磁盘可用空间与用户剩余配额动态决策、并支持管理员按需设置全局单文件上限**的统一容量架构，同时保持轻量零重型依赖特性。

---

## 2. 成熟开源方案与行业实践参考

| 参考项目 / 协议 | 借鉴要点 | 在 dx-wp v2.2.0 中的落地 |
|---|---|---|
| **Nextcloud / ownCloud** | 大文件通过分片目录流式写入，不以固定单文件数值阻断业务，而由配额与后端存储余量动态约束 | 默认 `singleFileUnlimited=true`，`maxSingleFileBytes=null`，实际上传上限实时取 `min(磁盘可上传余量, 用户剩余配额, 可选单文件上限)` |
| **Cloudreve / File Browser** | 管理员后台提供直观存储策略页，区分应用占用与宿主磁盘整体容量；修改限制即时生效 | 新增管理员专属「存储设置」（`/settings/storage`），区分 dx-wp 网盘/图床与服务器其他占用，持久化至 SQLite `app_settings` 表（Schema v7），免重启即时生效 |
| **tus 1.0 协议 / Uppy** | 基于 `Upload-Offset` / `Upload-Length` 的幂等顺序追加写入，服务端独立落盘单一 `.part` 并原子 `os.replace`，避免合并二次写放大 | 延续并加固 `/api/v1/uploads` 与 `/api/drive/uploads`，新增 `Upload-Chunk-SHA256` 服务端校验、分片写入前动态磁盘预检与 `ENOSPC` 精确回滚（507） |
| **rclone / S3 Multipart** | 上传前查询目标容量与推荐分片参数，传输过程恒定内存缓冲（O(1) RAM），中断后仅续传未确认分片 | `GET /api/v1/storage` 输出权威容量与推荐分片配置；`client/dxwp.py` 升级至 `2.2.0`，精确区分单文件上限 / 用户配额 / 服务器磁盘不足，并将超时提升至 300s 适配超大文件整盘 SHA-256 提交 |
| **Python 流式 I/O 与 multipart 防护** | 避免 `multipart/form-data` 将数十 GiB 单次请求缓冲到 `/tmp` 引发磁盘放大或 OOM | 将“业务单文件上限”与“单次直传请求保护上限 `directUploadMaxBytes`（默认 256 MiB）”彻底解耦；在调用 `parse_form()` 前即按 `Content-Length`（含 1 MiB 表单头余量）完成预检，避免落临时文件；兼容 Debian 11 Python 3.9 `python-multipart 0.0.20` 缺少 `File.content_type` 的特性 |
| **SQLite 并发预留扣减** | 避免多用户并发上传超售磁盘或配额 | `disk_space_info()` 实时调用 `shutil.disk_usage(BASE_DIR)`（永不缓存启动快照），扣除 `max(512 MiB, 5%)` 安全预留及所有其他活跃会话尚未写入磁盘的 `MAX(0, total_size - received_bytes)`，已写入 `.part` 的字节自然体现于 OS `free`，绝不重复扣减 |
| **Caddy 反向代理长连接** | 默认流式转发，无需大文件全量缓冲，单分片 8 MiB 在 1 vCPU/1 GB RAM 上可维持低内存稳定吞吐 | 保持单分片默认 8 MiB / 最大 16 MiB，服务端 `SOCKET_TIMEOUT_SECONDS` 提升至 120s，适配 10+ GiB 文件提交期服务端流式 SHA-256 校验 |

---

## 3. 架构结论

1. **三层独立约束模型**：
   - **服务器磁盘安全余量**（始终强制，507 `INSUFFICIENT_STORAGE`）
   - **普通用户个人配额**（有配额时强制，413 `QUOTA_EXCEEDED`）
   - **全局单文件上限**（默认不限制 `null`；管理员可在后台即时开关；运维若显式配置 `R2_DRIVE_MAX_UPLOAD_BYTES > 0` 则作为硬顶且 UI 明确标识，413 `FILE_TOO_LARGE`）
2. **技术保护解耦**：单次直传接口（`POST /api/upload`、`POST /api/v1/upload`）保留 `directUploadMaxBytes`（默认 256 MiB，413 `DIRECT_UPLOAD_TOO_LARGE`），引导大文件统一走无固定上限的流式分片续传协议。
3. **未来扩容免改代码**：`shutil.disk_usage(BASE_DIR)` 每次动态读取，全链路采用 Python 原生 64 位安全整数（实测 1 GiB–10 TiB 边界模型），未来更换大盘或完整迁移恢复至大盘后自动识别新容量。
