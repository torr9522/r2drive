# dx-wp v2.1.0 成熟开源方案调研与选型记录

调研日期：2027-01-01。所有参考均仅借鉴公开协议与架构思想，严格遵守开源许可证边界，不复制 GPLv3 / AGPLv3 源码。

## 1. 多用户与管理员跨用户管理

| 项目 | 官方来源 | 许可证 | 关键借鉴 | 复用与取舍结论 |
| --- | --- | --- | --- | --- |
| **SFTPGo** | `github.com/drakkan/sftpgo` | AGPLv3 | 明确的 Admin/User 分层、动态字节配额跟踪与重算、独立长期 API Key 与作用域隔离 | 仅借鉴架构（不复制 AGPLv3 源码）。dx-wp 采用更轻量的两角色模型（`admin`/`user`），管理员通过服务端校验的显式 `X-Target-User` 目标上下文访问普通用户空间，绝不生成普通用户冒充会话。 |
| **File Browser** | `github.com/filebrowser/filebrowser` | Apache-2.0 | 轻量单二进制多用户目录隔离、简洁的用户管理列表交互 | 借鉴其极简用户模型；补齐其原生缺失的字节级应用层配额与磁盘预留保护。 |
| **Cloudreve** | `github.com/cloudreve/Cloudreve` | GPLv3 | 配额、存储策略与分片上传状态机理念 | 过于重型（含用户组/多节点/计费扩展），不引入，仅参考单机场景下的上传会话状态流转。 |
| **Nextcloud** | `github.com/nextcloud/server` | AGPLv3 | 用户禁用后对外公开链接同步失效的安全原则 | 借鉴安全边界：用户禁用或过期后立即阻断网页登录、API 调用与既有公开分享访问。 |

## 2. 大文件断点续传协议

| 方案 | 官方来源 | 许可证 | 评估结果 |
| --- | --- | --- | --- |
| **tus 1.0.0 协议**（Core + Creation + Checksum + Expiration） | `tus.io` / `github.com/tus/tusd` / `github.com/tus/tus-js-client` | MIT | **核心选型依据**。采用 tus 1.0 的核心偏移量语义（`POST` 创建会话与空间预留、`HEAD`/`GET` 查服务端权威偏移、`PATCH` + `Upload-Offset` + 可选 `Upload-Checksum: sha256 <hex>` 按偏移直写、`DELETE` 取消释放），并补充显式幂等 `POST .../complete` 完成服务端全文件流式 SHA-256 核验与原子提交。 |
| **独立 `tusd` 二进制** | `github.com/tus/tusd` | MIT | 放弃原因：会引入额外常驻进程与回调鉴权复杂度，在 1GB 内存 VPS 上增加维护面与进程开销，且不如同进程直接与 SQLite 配额/锁协同简洁。 |
| **S3 Multipart（多分片合并）** | AWS S3 规范 | 协议规范 | 放弃“先落盘全部分片再合并”模式：该模式会导致约 2× 瞬时磁盘空间峰值，不适合 15GB 轻量 VPS。改用**单临时文件 `.part` 按偏移量流式写入 + 同文件系统 `os.replace` 原子提交**，实现 ~1× 磁盘占用与常量级内存。 |

## 3. 低资源 Python HTTP 服务评估

| 方案 | 架构 | 内存基线 | 选型结论 |
| --- | --- | --- | --- |
| **Uvicorn + FastAPI/Starlette** | ASGI 异步事件循环 | ~35–55 MB（含框架与 Pydantic） | 本轮不切换：需重写 2,500 行成熟同步代码并引入十余个传递依赖，而 SQLite 写入仍需线程池串行，回归风险高。 |
| **Gunicorn / Waitress** | 多进程/多线程 WSGI | 30–50+ MB/worker | 多进程会倍增内存并削弱进程内限速/信号量协调，不适合 1GB 内存轻量机。 |
| **增强型有界线程池 `BoundedThreadingHTTPServer`（Python stdlib）** | 单进程 + `ThreadPoolExecutor`（默认 16 线程上限）+ 上传写并发信号量（默认 2）+ 64 KiB 流式块读写 | **~22–28 MB**（零新增服务端依赖） | **本轮选用**。解决原生 `ThreadingHTTPServer` 无界起线程风险，同时保持零新增服务端依赖、O(1) 常量内存上传与 100% 兼容现有启动方式与回归测试。 |

## 4. 官方 CLI 与低资源运行/备份

- **CLI 客户端（`client/dxwp.py`）**：对比 `rclone`（MIT，重型通用同步工具）、`httpx`/`requests` 与 Python 3.9+ 标准库后，决定采用**纯 Python 标准库零外部依赖单文件 CLI**，确保任意 Debian/Ubuntu/Linux VPS 与 Windows 环境无需 `pip install` 即可直接执行；完整借鉴 `rclone` 的流式 SHA-256、指数退避重试、幂等键与断点续传状态持久化设计。
- **SQLite 与 Linux 低资源控制**：依据 SQLite WAL 文档与 Linux `systemd` 最佳实践，启用 `PRAGMA journal_mode=WAL; PRAGMA synchronous=NORMAL; PRAGMA cache_size=-4000; PRAGMA busy_timeout=10000;`，所有上传网络等待均在 SQLite 事务外执行；`tools/dxwp_backup.py` 升级为流式直写归档（消除 2× `storage/` 复制峰值）并支持 `--compression none|fast|default` 与低优先级调度。
