# SQLite 数据库

数据库默认位于 `${R2_DRIVE_DATA:-/opt/r2-drive/data}/drive.sqlite3`。启动时 `init_db()` 按顺序执行事务化、幂等的增量迁移，并记录在 `schema_migrations(version, name, applied_at)` 表及 `PRAGMA user_version`（当前版本 `4`）中。

由于根目录使用虚拟哨兵值 `'root'`（非 `folders` 表真实行），未开启会要求表重建的 SQL `FOREIGN KEY` 约束；父子引用、分类一致性和排序完整性由服务端 `BEGIN IMMEDIATE` 事务保证，并可通过只读巡检工具 `tools/dxwp_audit.py` 随时核查。

## users

| 字段 | 类型/约束 | 含义 |
|---|---|---|
| id | TEXT PRIMARY KEY | UUID，其他表逻辑引用 |
| username | TEXT NOT NULL UNIQUE | 登录名 |
| password_hash | TEXT NOT NULL | PBKDF2-SHA256 hex |
| salt | TEXT NOT NULL | 每用户随机 hex salt |
| role | TEXT NOT NULL DEFAULT admin | 当前只使用 admin |
| disabled | INTEGER NOT NULL DEFAULT 0 | 禁用标记 |
| created_at | INTEGER NOT NULL | Unix 秒 |

## sessions

| 字段 | 类型/约束 | 含义 |
|---|---|---|
| id | TEXT PRIMARY KEY | Session 行 UUID |
| user_id | TEXT NOT NULL | 逻辑关联 users.id |
| token_hash | TEXT NOT NULL UNIQUE | Cookie Token 的 SHA-256 |
| csrf_token | TEXT | 会话绑定 CSRF 令牌（Migration v3 增量补列，旧会话首次 `/api/me` 自动补发） |
| expires_at | INTEGER NOT NULL | 过期 Unix 秒 |
| created_at | INTEGER NOT NULL | 创建 Unix 秒 |

## folders

| 字段 | 类型/约束 | 含义 |
|---|---|---|
| id | TEXT PRIMARY KEY | 持久目录 ID |
| user_id | TEXT NOT NULL | 所有者 |
| parent_id | TEXT NOT NULL DEFAULT root | 父 ID；`root` 为虚拟根 |
| name | TEXT NOT NULL | 显示名 |
| share_token | TEXT UNIQUE | 网盘目录公开 Token；null 为私密 |
| folder_category | TEXT NOT NULL DEFAULT drive | `drive` 或 `image_host` |
| sort_order | INTEGER NOT NULL DEFAULT 0 | 同用户、分类、父目录内的文件夹顺序 |
| created_at / updated_at | INTEGER NOT NULL | Unix 秒 |

索引：`idx_folders_user_parent(user_id,parent_id)`、部分唯一 `idx_folders_share(share_token IS NOT NULL)`、`idx_folders_user_category(user_id,folder_category,parent_id)`、`idx_folders_sort(user_id,folder_category,parent_id,sort_order)`。

## files

| 字段 | 类型/约束 | 含义 |
|---|---|---|
| id | TEXT PRIMARY KEY | 持久文件 ID，同时进入磁盘名 |
| user_id | TEXT NOT NULL | 所有者 |
| folder_id | TEXT NOT NULL DEFAULT root | 逻辑父目录 |
| name | TEXT NOT NULL | 原显示名 |
| storage_path | TEXT NOT NULL | 文件实体绝对路径 |
| size | INTEGER NOT NULL | byte |
| content_type | TEXT NOT NULL | 下载 Content-Type |
| download_count | INTEGER NOT NULL DEFAULT 0 | 完整 GET 次数 |
| download_bytes | INTEGER NOT NULL DEFAULT 0 | 实际写出累计 byte |
| download_limit_bytes | INTEGER DEFAULT NULL | null 为不限 |
| is_public | INTEGER NOT NULL DEFAULT 0 | 文件公开标记 |
| share_token | TEXT UNIQUE | 公开 Token |
| file_category | TEXT NOT NULL DEFAULT drive | `drive` 或 `image_host` |
| sort_order | INTEGER NOT NULL DEFAULT 0 | 同用户、分类、父目录内的文件顺序 |
| created_at / updated_at | INTEGER NOT NULL | Unix 秒 |

索引：`idx_files_user_folder(user_id,folder_id)`、`idx_files_share(share_token)`、`idx_files_user_category(user_id,file_category,updated_at)`、`idx_files_sort(user_id,file_category,folder_id,sort_order)`。

## 迁移

`ensure_column()` 通过 `PRAGMA table_info` 检查并 `ALTER TABLE ADD COLUMN`。当前能为旧目录补 `share_token`、`folder_category`、`sort_order`，为旧文件补下载统计、限额、`file_category`、`sort_order`。分类默认 `drive`，因此 v1.7 旧数据不会进入图床。

首次补 `sort_order` 时，目录按 v1.8.3 的名称顺序初始化，文件按 `updated_at DESC, id` 初始化。每个用户、分类和父目录独立编号。`initialize_sort_orders()` 只在列刚添加时执行，不会在每次启动覆盖用户顺序。

迁移不会重写 ID、Token、路径或统计，也不搬动文件。新增 NOT NULL 字段必须有兼容默认值并增加旧库测试。不要通过删除数据库“升级”。

## 生命周期

- 初始化只允许第一名 admin。
- Session 在登录/初始化创建，登出或过期清理删除。
- 上传成功后创建 files 行；失败时不留行并清理实体。
- 新目录和文件取本组下一个顺序；事务排序写回 0..n-1。
- 移动事务只改父目录、必要的新显示名、目标顺序和更新时间；源组随后压紧。
- 删除文件清实体和行；缺失实体不阻止清记录。
- 删除目录要求没有子目录和同分类文件。
- 公开切换会生成或清除 Token；再次公开是新 Token。

数据库和 `storage/` 必须作为一个一致性单元备份。详见 [BACKUP_RESTORE.md](BACKUP_RESTORE.md)。

## schema_migrations

| 字段 | 类型/约束 | 含义 |
|---|---|---|
| version | INTEGER PRIMARY KEY | 单调递增迁移版本号（当前 `1..4`） |
| name | TEXT NOT NULL | 迁移名称 |
| applied_at | INTEGER NOT NULL | 应用时间戳（Unix 秒） |

当前迁移序列：`1: initial_core_tables`、`2: add_category_stats_and_sort_order_columns`、`3: add_session_csrf_token_column`、`4: ensure_lookup_and_sort_indexes`。不对同名项施加数据库级 `UNIQUE` 索引，以确保历史重名数据在升级后完整保留。

## Schema v5（v2.1.0-rc.1 多用户与断点续传）

从 `v2.0.0`（Schema v4）升级到 `v2.1.0-rc.1`（Schema v5）采用幂等、非破坏式自动迁移：

1. **`users` 表新增列**：`api_key_hash`、`api_key_prefix`、`note`、`quota_bytes`（`NULL` 表示不限）、`expires_at`（`NULL` 表示永久）、`disabled`（默认 `0`）、`last_used_at`、`api_key_rotated_at`，并建立 `idx_users_api_key_hash` 唯一索引。
2. **`folders` 表新增列**：`is_public INTEGER NOT NULL DEFAULT 0`。迁移时将所有已存在的历史 `drive` 文件夹自动回填 `is_public = 1` 以保持 `v2.0.0` 分享链接 100% 兼容，新建网盘文件夹默认 `is_public = 0`。
3. **新增 `upload_sessions` 表**：记录分片上传会话 `id`、`user_id`、`folder_id`、`name`、`content_type`、`total_size`、`chunk_size`、`offset`、`storage_part_path`、`conflict_policy`、`fingerprint`、`expected_sha256`、`status`、`created_at`、`updated_at`、`expires_at`，用于重启恢复、配额预留与过期垃圾清理。
4. 迁移完成后写入 `schema_migrations (version=5)` 并设置 `PRAGMA user_version = 5`。所有历史文件 ID、`storage_path`、分享 Token、下载统计、限额与排序键原样保留。

### Schema v6（v2.1.0-rc.3）

- 迁移记录：`schema_migrations` 新增 `version = 6`（`_mig_6_encrypted_viewable_keys`），`PRAGMA user_version = 6`。
- `users` 表新增列：
  - `api_key_encrypted TEXT`：以服务器独立 256-bit 主密钥通过 AES-256-GCM 加密后的普通用户访问密钥载荷（Base64/版本前缀，AAD 绑定 `user_id` 与 `api_key_hash`）；管理员账号及历史仅存摘要的普通用户为 `NULL`。
  - `api_key_key_id TEXT`：用于加密该行密文的主密钥标识（主密钥 SHA-256 前 12 位），用于在主密钥缺失或被错误替换时精确定位 `master_key_missing` / `master_key_mismatch`。
- 兼容原则：保留 `api_key_hash` 与 `api_key_prefix` 不变；升级过程不重置历史用户密钥，普通 API 认证继续只查 `api_key_hash`。
