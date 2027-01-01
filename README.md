# dx-wp（R2 Drive Personal Edition）

`dx-wp`（原名 R2 Drive Personal Edition，GitHub 仓库与运行层保持 `torr9522/r2drive` / `r2-drive` 兼容）是面向单一所有者的小型自托管网盘和图床。它使用原生浏览器前端、统一内联线性 SVG 设计系统、Python HTTP 服务、SQLite 元数据和本地文件系统，不依赖前端构建链或外部 CDN。

当前正式版本为 **v2.0.0**（基于 `v1.9.1` 四轮持续研发并按项目版本进位规则升级，完整兼容旧数据库与历史分享链接）。正式安装脚本默认选择远程最新的 `vX.Y.Z` annotated tag，不直接部署 `main`。

## 能力

- 网盘文件上传、串行队列、多级目录、手动排序、单项/批量移动、搜索、下载、分享和流量限制
- JPG/JPEG/PNG/WEBP/GIF 图床、预览、链接格式、目录/图片排序、批量选择、移动和删除
- 旧公开路径、HTTP HEAD/Range、下载次数与实际流量统计
- 原生桌面和移动端界面，375/390/430px 视口已做浏览器验收
- Debian 11+ 一键安装、Python 虚拟环境、专用 systemd 用户和 Caddy HTTPS

## 快速开始

开发环境需要 Python 3.9+。应用当前唯一 Python 依赖是 `python-multipart`。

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

运行 HTTP 回归：

```bash
.venv/bin/python -m unittest -v tests/test_app.py
```

## 正式安装

在域名已指向 Debian 11+ 服务器且 80/443 端口开放后，以 root 执行：

```bash
bash <(curl -fsSL https://raw.githubusercontent.com/torr9522/r2drive/main/install.sh) v2.0.0
```

不传版本时安装脚本选择远程最新正式 annotated tag。共享 Caddy 或已有站点的服务器必须先阅读[部署指南](docs/DEPLOYMENT.md)，不要盲目执行脚本。

## 文档入口

- [知识库索引](docs/README.md)
- [当前交接基线](docs/CURRENT_BASELINE.md)
- [架构](docs/ARCHITECTURE.md)、[设计系统](docs/DESIGN_SYSTEM.md)与[功能规则](docs/FEATURES.md)
- [API](docs/API_REFERENCE.md)、[数据库](docs/DATABASE.md)与[存储](docs/STORAGE.md)
- [开发](docs/DEVELOPMENT_GUIDE.md)、[测试](docs/TESTING.md)与[发布](docs/RELEASE_PROCESS.md)
- [部署](docs/DEPLOYMENT.md)、[运维](docs/OPERATIONS.md)与[备份恢复](docs/BACKUP_RESTORE.md)
- [变更日志](CHANGELOG.md)、[开发历史](docs/DEVELOPMENT_HISTORY.md)与[技术决策](docs/TECHNICAL_DECISIONS.md)

开始修改前请阅读 [AGENTS.md](AGENTS.md) 和 [CONTRIBUTING.md](CONTRIBUTING.md)。兼容路径、数据库 ID、分享 Token 和上传队列行为均属于稳定契约。

## v2.1.0-rc.1 本地候选版本增强（待发布）

> 注：当前远程仓库正式发布版本仍为 **v2.0.0**；以下能力已在本地开发分支 `codex/dx-wp-v2.1.0-multiuser-ai` 完成开发、实测与独立测试机验收，暂未推送 GitHub 或发布正式 Tag。

- **轻量双角色多用户**：仅保留 `admin` 与 `user` 两种身份，不开放公众注册；管理员可创建、编辑、禁用/启用、重置密钥、设置配额与有效期、删除普通用户，并通过显式 `X-Target-User` 跨用户视角管理任意用户的网盘与图床（不冒充会话、横幅强提示）。
- **256 位随机密钥认证与 AI 自动化**：普通用户支持「密钥登录」网页标签页与 `/api/v1/*` Bearer Token 接口（OpenAPI 3.1 规范见 [docs/openapi.yaml](docs/openapi.yaml)）；数据库仅存 SHA-256 哈希，完整密钥仅创建/重置时展示一次；提供「复制 AI 使用说明」一键模板（不含完整密钥）。
- **零依赖官方 CLI**：[client/dxwp.py](client/dxwp.py)（同时托管于 `/assets/dxwp.py`）仅使用 Python 3.9+ 标准库，支持 `whoami` / `status` / `ls` / `mkdir` / `upload` / `resume` / `download` / `verify` / `rm`、`--json` 输出与自动分片断点续传。
- **默认私密与历史兼容**：新建网盘文件与文件夹默认私密（仅显式分享后生成公开链接），图床保持默认公开；`v2.0.0` 升级前已存在的公开文件与目录保持原链接可用，同时旧公开目录内的私密文件不会泄露给匿名访客。
- **单文件断点续传与低资源保护**：遵循 `tus 1.0` 偏移量语义的 `/api/drive/uploads*` 与 `/api/v1/uploads*` 分片上传（1× 磁盘占用、流式 SHA-256、原子落盘）、用户空间配额 + 全局磁盘安全预留（`max(512 MiB, 5%)`）、有界线程 HTTP 服务（`BoundedThreadingHTTPServer`），以及同文件系统硬链接流式低内存手动备份（1 GiB 备份持锁约 `9.2 ms`，仍严格手动，不启用任何定时任务）。

### v2.1.0-rc.2 专项加固说明

- 在 `v2.1.0-rc.1` 基础上，完成登录密钥与公开分享生命周期解耦（见 [ADR-0023](docs/decisions/ADR-0023-key-share-lifecycle-and-public-transfer-hardening.md)）、`client/dxwp.py` HTTP/1.1 Keep-Alive 与 `--skip-existing`/`rename`/`mv`/`share`/`cancel` 补齐、备份恢复会话清理与 `SIGTERM` 防泄漏加固、真实公网 1 GiB 三端传输与断点续传验收，以及 23/23 单元回归 + 7/7 Playwright 回归全部入库通过。

### v2.1.0-rc.3 可查看密钥与全站状态路由增强

- 在 `v2.1.0-rc.2` 基础上，完成两项面向私人网盘真实使用场景的核心增强：
  1. **普通用户密钥随时查看与复制**（Schema v6 + AES-256-GCM 独立 `0600` 主密钥加密 + `复制密钥` / `复制完整配置（含密钥）` / `复制 AI 使用说明` 分离 + 二次确认重置 + `dxwp_backup.py export-master-key` / `restore --master-key-file` 灾备隔离，见 [ADR-0024](docs/decisions/ADR-0024-encrypted-viewable-user-api-keys.md)）。
  2. **全站 History API 路由状态保持、多标签页隔离与局部刷新**（F5/前进后退保持当前用户、目录、搜索与视图模式；4 标签页同时管理不同用户互不污染；网盘/图床工具栏新增 SVG 局部刷新按钮；`_navSeq + AbortController` 防旧响应覆盖；完善目录/用户删除及会话失效回退；CLI 新增 `--rate-limit` 限速选项，见 [ADR-0025](docs/decisions/ADR-0025-history-api-state-routing-and-multitab-isolation.md)）。
- 当前状态：已在本地开发分支 `codex/dx-wp-v2.1.0-rc3-viewable-keys`（冻结分支 `freeze/dx-wp-v2.1.0-rc3-accepted`）完成 25/25 单元与集成测试及真实 Windows Google Chrome 全量验收，暂未推送 GitHub 或发布正式 Tag。

### v2.1.0-rc.4 AI 极简接入、纯密钥 ENV 与单归档完整迁移备份

- 在 `v2.1.0-rc.3` 基础上，完成面向独立 AI 零门槛接入与换机无痛迁移的最终候选收口（暂未推送 GitHub 或发布正式 Tag）：
  1. **API 根地址兼作公开操作文档**（`GET /api/v1/` 默认返回 UTF-8 Markdown 文档、`?format=json` 返回发现清单，同步提供用户级 `openapi.yaml` / `openapi.json` / `llms.txt`；严格匿名只读白名单，所有私有接口保持独立 Bearer 鉴权，见 [ADR-0026](docs/decisions/ADR-0026-api-root-docs-pure-key-env-and-ai-onboarding.md)）。
  2. **按用户名下载纯密钥 ENV 与极简双模式 AI 提示词**（`GET /api/admin/users/<id>/key.env` 返回 UTF-8 无 BOM 纯原始 Key，支持 `a.env` 与中文用户名；用户管理 `[AI接入]` 下拉菜单一键复制「ENV 文件模式」或「直接 Key 模式」极简提示词，末行固定 `下面是我的要求：`）。
  3. **原生 REST API 优先 + CLI 跨平台纯密钥兼容**（`POST /api/v1/upload` 同时支持 `-F path=` 与 `?path=`；`client/dxwp.py` 2.1.0-rc.4 新增 `--url` + `--key-file`，已在 Linux 与 Windows 便携 Python 下完成端到端实测）。
  4. **单归档完整迁移备份**（`tools/dxwp_backup.py backup --mode full` 自动在一致快照内包含 `secrets/master.key`，换机仅凭单个 `0600` 归档执行 `restore --archive ...` 即可自动恢复全部数据与可查看密钥能力，见 [ADR-0027](docs/decisions/ADR-0027-single-archive-full-migration-backup.md)）。
- 验收状态：28/28 Python 测试通过、30 项真实 Chrome 验收通过、4 轮无历史上下文独立黑盒 AI 子代理全部首次成功，本地冻结于 `freeze/dx-wp-v2.1.0-rc4-accepted`。
