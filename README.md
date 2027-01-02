# dx-wp（R2 Drive Personal Edition）

`dx-wp`（原名 R2 Drive Personal Edition，GitHub 仓库与运行层保持 `torr9522/r2drive` / `r2-drive` 兼容）是面向个人自托管的轻量多用户私人网盘、图床与 AI 文件中转平台。它使用原生浏览器前端、统一内联线性 SVG 设计系统、Python HTTP 服务、SQLite 元数据和本地文件系统，不依赖前端构建链或外部 CDN。

当前正式版本为 **v2.2.0**（完整兼容 `v2.0.0` 及 `v1.9.1` 历史数据库、文件实体与公开分享链接）。正式安装脚本默认选择远程最新的 `vX.Y.Z` annotated tag，不直接部署 `main`。

## 核心能力（v2.2.0）

- **轻量双角色多用户与统一密钥管理**：仅保留 `admin` 与 `user` 两种身份，不开放公众注册；管理员可创建、编辑、禁用/启用、设置空间配额与有效期、删除普通用户，通过显式 `X-Target-User` 跨用户视角管理任意用户网盘与图床（不冒充会话），并通过统一的「密钥管理」弹窗按需查看/隐藏、随时复制当前有效密钥、下载纯密钥 `<用户名>.env` 文件、一键复制极简 AI 接入提示词（含 Key / ENV 文件双模式）、复制 CLI 配置与 API 地址，以及二次确认独立重置密钥。
- **AI 极简接入与公开只读 API 文档**：`GET /api/v1/` 同时作为面向 AI 与开发者的 UTF-8 Markdown 操作文档入口（`?format=json` 返回发现清单，并提供公开 `openapi.yaml`、`openapi.json`、`llms.txt`）；严格匿名只读白名单，所有私有业务接口保持独立 Bearer Token 鉴权。
- **零依赖官方 CLI 与大文件断点续传**：[client/dxwp.py](client/dxwp.py)（同时由 `/assets/dxwp.py` 提供在线下载，版本 `2.1.0`）仅依赖 Python 3.9+ 标准库，支持 `--url` + `--key-file` 纯密钥文件、HTTP/1.1 Keep-Alive 连接复用、`--rate-limit` 限速、`--skip-existing` 幂等跳过以及自动分片断点续传（`tus 1.0` 偏移量语义，单 `.part` 1× 磁盘占用、流式 SHA-256、原子落盘）。
- **默认私密与分享生命周期解耦**：新建网盘文件与目录默认私密（显式分享后生成公开链接），图床保持默认公开；`v2.0.0` 升级前已存在的公开文件与目录保持原链接兼容；重置登录密钥不影响已有文件与公开分享链接，禁用或到期动态暂停分享并在恢复后自动生效。
- **全站状态路由与低资源运行保护**：基于 History API 的无敏感信息 URL 路由支持 F5 刷新保持当前管理用户与多级目录、浏览器前进后退与多标签页独立隔离；网盘/图床工具栏提供局部刷新按钮；内置有界线程池、用户配额与全局磁盘安全预留（`max(512 MiB, 5%)`）、只读巡检 `tools/dxwp_audit.py` 及单归档完整迁移备份工具 `tools/dxwp_backup.py --mode full`（严格手动，不启用定时任务）。

## 快速开始

开发环境需要 Python 3.9+。服务端仅依赖 `requirements.txt` 中的 `python-multipart` 与 `cryptography`（AES-256-GCM 加密存储普通用户可查看密钥）。

```bash
git clone https://github.com/torr9522/r2drive.git
cd r2drive
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements.txt
export R2_DRIVE_DATA=/tmp/r2-drive-data
export R2_DRIVE_HOST=127.0.0.1
export R2_DRIVE_PORT=8090
python app.py
```

打开 `http://127.0.0.1:8090/`，首次访问时创建管理员。不要把 `/tmp/r2-drive-data` 换成仓库内的 tracked 路径。

运行完整单元测试与集成回归：

```bash
.venv/bin/python -m unittest discover -s tests -p "test_*.py" -v
```

## 正式安装

在域名已指向 Debian 11+ 服务器且 80/443 端口开放后，以 root 执行：

```bash
bash <(curl -fsSL https://raw.githubusercontent.com/torr9522/r2drive/main/install.sh)
```

不传版本时安装脚本自动选择远程最新正式 annotated tag（当前为 `v2.2.0`）；也可以显式传入 `v2.2.0`。共享 Caddy、存在 `x-ui` / `Xray` 或已有站点的服务器请先阅读[部署指南](docs/DEPLOYMENT.md)，并按需使用 `R2_DRIVE_SKIP_CADDY=1` 与 `R2_DRIVE_PORT=<空闲端口>` 安全共存。

## 文档入口

- [知识库索引](docs/README.md)
- [当前交接基线](docs/CURRENT_BASELINE.md)
- [架构](docs/ARCHITECTURE.md)、[设计系统](docs/DESIGN_SYSTEM.md)与[功能规则](docs/FEATURES.md)
- [API 文档](docs/API_REFERENCE.md)、[OpenAPI 3.1](docs/openapi.yaml)、[数据库](docs/DATABASE.md)与[存储](docs/STORAGE.md)
- [开发指南](docs/DEVELOPMENT_GUIDE.md)、[测试说明](docs/TESTING.md)与[发布流程](docs/RELEASE_PROCESS.md)
- [部署指南](docs/DEPLOYMENT.md)、[运维手册](docs/OPERATIONS.md)与[备份与单归档迁移](docs/BACKUP_RESTORE.md)
- [变更日志](CHANGELOG.md)、[开发历史](docs/DEVELOPMENT_HISTORY.md)与[技术决策](docs/TECHNICAL_DECISIONS.md)

开始修改前请阅读 [AGENTS.md](AGENTS.md) 和 [CONTRIBUTING.md](CONTRIBUTING.md)。兼容路径、数据库 ID、分享 Token、密钥存储契约与上传队列行为均属于稳定契约。


## v2.2.0 新增能力

- **默认不限制单文件大小**：取消历史 10 GiB 硬编码上限，由服务器实时可用磁盘空间（扣除安全预留与进行中上传预留）和普通用户个人配额动态决定可上传容量；更换更大容量服务器后自动生效，无需修改源码。
- **管理员「存储设置」（`/settings/storage`）**：展示服务器总磁盘/已用/剩余/安全预留/进行中上传/当前可上传空间（清晰区分 dx-wp 网盘/图床占用与服务器其他占用），支持免重启实时切换「不限制单文件大小（默认）」或「自定义单文件大小上限（MiB/GiB/TiB）」。
- **统一容量与 API/CLI 一致性**：`GET /api/v1/storage`、`/api/stats`、`/api/v1/` 公开文档、OpenAPI 3.1 与官方 CLI `dxwp.py 2.2.0` 完全同步，精确区分 `FILE_TOO_LARGE`、`DIRECT_UPLOAD_TOO_LARGE`、`QUOTA_EXCEEDED` 与 `INSUFFICIENT_STORAGE`。
- **兼容性与安装脚本加固**：修复 `install.sh` 自定义 `R2_DRIVE_APP_DIR` 的 `systemd-analyze verify` 校验；兼容 Debian 11 Python 3.9 `python-multipart 0.0.20`；支持 `Upload-Chunk-SHA256` 服务端分片校验与 `ENOSPC` 精确回滚。
