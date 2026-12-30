# 文件存储

默认结构：

```text
/opt/r2-drive/data/
├── drive.sqlite3
├── drive.sqlite3-wal   # 运行时可能存在
├── drive.sqlite3-shm   # 运行时可能存在
└── storage/
    └── <user-id>/
        └── <file-id>-<sanitized-name>
```

显示名保存在数据库。磁盘名使用 UUID 和 `safe_name()`：只保留 ASCII 字母数字、点、下划线、括号和连字符，其余替换为下划线并截断到 120 字符。业务重命名和网盘/图床跨目录移动只更新 SQLite 显示名、逻辑父目录及顺序，不改 `storage_path`。

由于物理路径不反映逻辑目录层级，移动文件夹时也不需要递归搬运实体。这是保留 ID、Token、统计并避免数据库/磁盘不一致的关键约束。

## 一致性

正常上传顺序是写唯一新文件、校验、插入数据库；异常删除新文件。删除顺序是删除实体（缺失可容忍）后删行。系统没有后台孤儿扫描、回收站、内容去重或校验和。

不要手工重命名存储实体或单独复制数据库。恢复必须保持数据库中每个 `storage_path` 与实际部署路径一致；从不同安装目录恢复时需有明确路径迁移工具，目前仓库未提供。

## 权限

生产模板使用 `r2-drive:r2-drive`、数据目录 0750、systemd `UMask=0077`。源码可读，只有数据目录允许服务写入。备份应为 root 可读且不放在 Web 根目录。

## 一致性巡检与路径迁移

- 可随时运行只读巡检工具 `.venv/bin/python tools/dxwp_audit.py --data-dir /opt/r2-drive/data` 核对数据库记录数、磁盘实体数、缺失/孤立文件、大小不一致、重复 `storage_path` 与残留临时文件；该工具严格只读，绝不自动删除或修改任何文件。
- 使用 `tools/dxwp_backup.py restore` 恢复到新的数据目录时，会自动校验全部文件 SHA256 并在事务内将 `files.storage_path` 前缀重写至目标 `storage/` 绝对路径，支持跨目录独立恢复。
