# ADR-0021: 单文件偏移量断点续传、空间预留与低资源并发控制

- 状态：已采纳（v2.1.0-rc.1）
- 背景：目标运行环境可能低至 `1 vCPU / 1 GB RAM / 15 GB 可用磁盘` 且与 `x-ui`/Xray 共存，必须支持 1 GB 级大文件稳定断点续传而不触发内存飙升、Swap 抖动或磁盘双倍膨胀。

## 决策

1. **有界 HTTP 服务与并发保护**：以 `BoundedThreadingHTTPServer`（`ThreadPoolExecutor`，默认 16 线程 + 60s 套接字超时）替代无界 `ThreadingHTTPServer`，并以 `R2_DRIVE_MAX_CONCURRENT_UPLOADS`（默认 2）信号量限制并发上传写盘。
2. **单临时文件偏移量续传（tus 1.0 语义）**：
   - 会话元数据落库 `upload_sessions`，数据流按 `64 KiB` 缓冲区顺序写入同文件系统 `<data_dir>/uploads/<id>.part`，避免多分片合并带来的 2× 磁盘放大。
   - 支持 `Upload-Offset` 严格校验、`Upload-Checksum: sha256 <hex>` 分片校验与幂等 `complete`（服务端流式计算全文件 SHA-256 + `os.replace` 原子提交）。
3. **配额与全局磁盘安全余量原子预留**：创建上传会话时在短事务内同时校验用户配额（已提交文件 + 活跃任务预留）与全局磁盘余量（`max(512 MiB, 5% 总容量)`，可配置），防止多任务并发写满根分区。
4. **低资源备份**：`tools/dxwp_backup.py` 取消二次复制 `storage/`，改用锁内快速 SQLite Online Backup + 列表冻结 + 流式直写归档，并提供 `--compression none|fast|default` 与低优先级调度选项，继续严格禁止自动定时备份。
