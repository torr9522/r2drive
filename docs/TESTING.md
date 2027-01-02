# 测试

## HTTP/数据库回归

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python -m unittest -v tests/test_app.py
```

测试在临时目录启动端口 18090 的独立应用，生成随机密码，覆盖认证、上传、目录、Range、统计/限额、公开/私密、删除、图床、分类隔离、旧 schema 迁移、分组排序和通用移动。不要让其他进程占用 18090。

## 浏览器验收

脚本需要 Node.js、Chromium 和 `playwright-core`。仓库没有锁定 Node 依赖；为避免污染仓库，可安装到临时目录：

```bash
pw_dir=$(mktemp -d)
npm install --prefix "$pw_dir" playwright-core
R2_PLAYWRIGHT_PATH="$pw_dir/node_modules/playwright-core" \
R2_CHROMIUM=/usr/bin/chromium \
R2_TEST_URL=http://127.0.0.1:8090 \
R2_TEST_USERNAME=<temporary-admin> \
R2_TEST_PASSWORD=<temporary-password> \
node tests/browser_acceptance.mjs
```

脚本会创建多个目录和数十 MiB 测试文件，且当前不会自动清理。只能指向可丢弃的测试数据，严禁直接对生产运行。

文件管理验收使用相同环境变量：

```bash
R2_PLAYWRIGHT_PATH="$pw_dir/node_modules/playwright-core" \
R2_CHROMIUM=/usr/bin/chromium \
R2_TEST_URL=https://test.example.com \
R2_TEST_USERNAME=<temporary-admin> \
R2_TEST_PASSWORD=<temporary-password> \
node tests/file_management_acceptance.mjs
```

该脚本覆盖文件夹/文件拖排、快速连续顺序操作、单项和混合批量移动、自动重命名、图床移动、分享 URL 保留、HEAD/206/416、循环拒绝和 375/390/430px。

界面空状态和分享专项验收使用同一组环境变量：

```bash
R2_PLAYWRIGHT_PATH="$pw_dir/node_modules/playwright-core" \
R2_CHROMIUM=/usr/bin/chromium \
R2_TEST_URL=https://test.example.com \
R2_TEST_USERNAME=<temporary-admin> \
R2_TEST_PASSWORD=<temporary-password> \
node tests/ui_regression_acceptance.mjs
```

该脚本创建带前缀的临时目录和文件，并在结束时按记录的 ID 尝试清理。它检查根目录、仅文件、仅文件夹、混合和真正空目录的计算后可见性，区分搜索无结果，验证桌面分享、375/390/430px 移动 Action Sheet、文件夹分享单次下载及单文件分享页不变。仍只能对明确的测试环境运行，不能指向生产。

已安装 Playwright WebKit 时，可在相同命令前设置 `R2_BROWSER=webkit` 运行专项近似 Safari 回归；这不能替代真实 iPhone Safari 验收。

`dx-wp` 品牌、19 组响应式断点、小额流量限额精度、18 步匿名分享全链路与 Chromium/Firefox/WebKit 跨浏览器专项验收使用可复用的脱敏脚本：

```bash
R2_PLAYWRIGHT_PATH="$pw_dir/node_modules/playwright-core" \
R2_CHROMIUM=/usr/bin/chromium \
R2_TEST_URL=https://test.example.com \
R2_TEST_USERNAME=<temporary-admin> \
R2_TEST_PASSWORD=<temporary-password> \
node tests/dx_wp_design_acceptance.mjs
```

该脚本自带 `finally` 清理逻辑（仅删除自身创建的带时间戳前缀夹具）；设置 `R2_CROSS_BROWSER=0` 可跳过 Firefox/WebKit 仅执行 Chromium。

## 覆盖矩阵

- 上传期间滚动、搜索焦点和 `.shell` 节点身份。
- 拖拽、多文件串行、切目录后的目标冻结、失败后继续。
- 图床合法/非法图片、预览、复制、选择和删除。
- 375/390/430px、Drawer、Action Sheet、Modal 滚动。
- HEAD、206、416、实际流量、完整下载次数和限额。
- 旧公开路径、分享页、文件夹分享和分类越权。
- 旧 SQLite 行增量补列并保持 ID。
- 旧库 `sort_order` 初始化，多级目录分组隔离，上传/创建/删除/移动后顺序。
- 单文件、批量文件、单/批量文件夹、混合选择、冲突策略、循环和跨分类拒绝。
- 移动前后 ID、Token、`storage_path`、统计、Range 和分享路径。
- 目录空状态与搜索空状态、移动分享入口、剪贴板反馈、文件夹分享明确下载按钮和单文件分享页回归。

详细手工用例见 [testing/regression-cases.md](testing/regression-cases.md)。

## 已知时序问题与回归扩展

`test_02_drive_upload_folder_and_range_statistics` 在 `v1.9.1` 中于响应 `read()` 后立即读取统计，可能在 `send_file()` 的 `finally` 提交前抢先读取。开发分支 `codex/antigravity-audit-v1.9.1`（`9d982c8`、`2d1fc3a`）已改为有界轮询等待目标计数，并新增 `test_10_root_guards_input_validation_and_public_method_gate`（`root` 目录 `PATCH` 400 保护、非对象 JSON/非字符串名称 400 校验、`/public/` 405 门禁）、`test_11_share_token_idempotency_whitespace_and_proxy_origin`（已公开重复 PATCH 幂等、首尾空白容忍、多跳代理头规范化、浏览器 404 HTML 与私密再公开轮换验证）以及 `test_12_dx_wp_brand_favicon_share_types_and_small_limits`（`dx-wp` 默认品牌、`/favicon.svg`、分享页中文类型与零多余滚动条样式、小额字节限额保存与非可信代理头拒收）。开发分支第三轮已在隔离环境补齐 Firefox 135 与 Playwright WebKit 18.4 二进制，完成 12/12 单元测试、全部官方与专项 Playwright 回归及 18 张桌面/移动端真实截图目视核验。

## 第四轮安全、冲突、灾备与 Google Chrome 验收扩展

- **单元测试（15/15）**：`tests/test_app.py` 新增 `test_13_csrf_rate_limit_and_security_headers`（CSRF 403/200、跨源拒绝、旧会话无令牌平滑升级、分层 CSP/安全头、隔离登录限速 429 与跨 IP 不互相锁死）、`test_14_unified_name_conflicts_and_legacy_duplicates`（创建/上传/重命名冲突及历史重名兼容）与 `test_15_schema_migrations_readonly_audit_and_disaster_recovery`（`schema_migrations` v1..4、13 项只读巡检与独立源实例 -> Online Backup -> 删源 -> 空白恢复 -> 独立启服 SHA256/统计/限额/排序/Token 验收）。
- **第四轮专项浏览器脚本**：`tests/round4_hardening_acceptance.mjs` 验证浏览器端 CSRF 403 拦截、响应头、重复创建/重命名弹窗保留输入、上传冲突弹窗「跳过 / 自动重命名 / 批量同选」并自带清理。
- **Google Chrome 与跨浏览器矩阵**：已完成 Windows 桌面真实 Google Chrome 159（桌面 + 移动触摸模拟 390×844）、Playwright Chromium、Firefox 135 与 Playwright WebKit 18.4 全量回归（全部 0 页面错误）；真实 iPhone / Android 手机硬件尚未测试并明确区分标注。
- **备份并发一致性（`test_16_backup_concurrency_consistency`）**：使用 `DXWP_BACKUP_HOOK_AFTER_DB_MS` 同步窗口验证 Scenarios A–K（备份期间并发上传、删除、移动、重命名、目录增删、分享切换、下载统计、排序、模拟异常中断与空间不足），每份成功备份均完成空白独立恢复、`tools/dxwp_audit.py` 0 异常与独立启服登录校验；总计 **16/16** 单元测试。

## v2.1.0-rc.1 完整验收与低内存性能基准

### 自动化与实机回归汇总
- **Python 隔离单元/集成回归**：`python -m unittest discover -s tests -v` — **20/20 PASS**（含 `tests/test_app.py` 16 项历史基线 + `tests/test_v21_multiuser_ai.py` 4 大综合场景：多用户隔离/密钥登录/跨用户/禁用过期删除、默认私密与旧公开目录保护、分片断点续传/重启恢复/配额/CLI、全局磁盘预留与 v2.0.0→v2.1.0 非破坏升级迁移）。
- **既有 Playwright 回归套件（对独立测试机）**：**5/5 PASS**（`browser_acceptance.mjs`、`file_management_acceptance.mjs`、`ui_regression_acceptance.mjs`、`dx_wp_design_acceptance.mjs` 含 Firefox/WebKit 跨浏览器验收、`round4_hardening_acceptance.mjs`，全部 `pageErrors = 0`）。
- **可见桌面与移动触控真实 Google Chrome 验收（Chrome 159）**：**25/25 场景 PASS**，`pageErrors = 0`，覆盖桌面 `1366×768`、`1440×900`、`1920×1080` 与移动触控 `375×812`、`390×844`、`430×932`（管理员与普通用户全部无横向溢出），并完成全部 6 张关键界面截图人工视觉审查（修复跨用户横幅盾牌 SVG 尺寸、用户表格操作列 SVG 与宽度、移动端最近使用日期截断、移动端快捷新建用户按钮及侧边栏空间同步后复拍确认）。
- **真实跨服务器 AI 文件中转闭环**：开发机通过普通用户密钥下载在线 `/assets/dxwp.py` CLI，分片 HTTPS 上传真实源码与 Git Bundle 归档（`656,848 B`）至独立测试机，管理员通过 Chrome 进入该用户空间下载并解压校验，**三端 SHA-256 100% 一致**。
- **物理手机真机**：当前环境无物理 iPhone / Android 真机设备，按规范诚实标记为 `NOT_TESTED_NO_DEVICE`。

### 1 GiB 不可压缩文件低内存基准（`v2.0.0` vs `v2.1.0-rc.1`）

| 指标 | `v2.0.0` | `v2.1.0-rc.1` |
|---|---:|---:|
| 空闲常驻内存（RSS） | `28.40 MB` | `28.05 MB` |
| 1 GiB 上传 + 并发双用户上传 + 1 GiB 下载峰值 RSS | N/A（无分片续传） | `38.25 MB` |
| 传输后常驻内存 / Swap 增量 | — | `38.51 MB` / `0.0 MB` |
| 峰值线程数（上限 16） | `1`（空闲） | `5` |
| `/api/status` 空闲均值响应 | `1.61 ms` | `1.39 ms` |
| 1 GiB 并发上传期间列表浏览延迟（均值 / 峰值） | — | `4.11 ms` / `40.1 ms` |
| 1 GiB 上传（含 30% & 70% 两次中断续传 + SHA-256） | — | `11.23 s`（`91.21 MB/s`） |
| 并发 1 GiB 下载吞吐 | — | `642.7 MB/s` |
| 磁盘占用放大倍数 / 残留 `.part` 文件 | — | `1.001×` / `0` |
| 1 GiB 手动硬链接备份（`--compression none`）持锁 / 总耗时 | — | `9.2 ms` / `5.4 s` |

## v2.1.0-rc.2 真实公网 1 GiB 传输、cgroup 压测与全量回归矩阵

### 1. 真实公网传输 vs 本地回环明确区分（单位统一 `MiB/s` 与 `Mbps`）

| 传输路径与场景 | 数据量 | 耗时 | 平均速度 (`MiB/s`) | 平均带宽 (`Mbps`) | 说明 |
|---|---:|---:|---:|---:|---|
| 开发机 -> 独立测试机（真实公网 HTTPS，CLI 8 MiB × 128） | `1,073,741,824 B` (1 GiB) | `106.14 s` | `9.65 MiB/s` | `80.93 Mbps` | `131` 请求仅 `1` 条 Keep-Alive TLS 连接，`0` 重试，三端 SHA-256 一致 |
| 独立测试机 -> Windows 真实 Chrome 下载（真实公网 HTTPS） | `1,073,741,824 B` (1 GiB) | `639.32 s` | `1.60 MiB/s` | `13.44 Mbps` | 无 `.crdownload` 残留，无 60s 空闲超时中断，独立 `Get-FileHash` 一致 |
| Windows 真实 Chrome -> 独立测试机（真实公网 HTTPS，4 × 4 MiB） | `16,777,216 B` (16 MiB) | `28.08 s` | `0.57 MiB/s` | `4.78 Mbps` | SHA-256 一致，切目录不漂移目标目录 |
| 本机回环隔离环境（`systemd-run` 1 vCPU / `MemoryHigh=384M` / `MemoryMax=512M`） | `1,073,741,824 B` (1 GiB) | 上传 `5.83 s` / 下载 `4.17 s` | 上传 `175.55` / 下载 `245.76 MiB/s` | — | 仅反映程序处理能力，不代表公网带宽；Python RSS 峰值 `38.14 MiB`，cgroup 含页缓存峰值 `384.22 MiB`，`Swap=0`，`OOM=0`，1 GiB 备份持锁 `7.1 ms` |

### 2. 真实公网 1 GiB 断点续传实测
- **30% 客户端进程终止 + `dxwp resume`**：中断于 `335,544,320 B`（`192` `.part` 实盘精确相等），新进程续传补发 `738,197,504 B`，重复传输 `0 B`，最终实盘 SHA-256 一致。
- **70% 受控断网自动重试**：在约 `754,974,720 B` 断连，`retries=1`，`HEAD` 同步后仅重发在途单分片 `8,126,464 B`（节省已确认 `712 MiB`），最终实盘 SHA-256 一致。
- **测试机 `r2-drive` 重启恢复**：在 `167,772,160 B` 重启服务（Caddy PID 不变），新进程续传补发 `905,969,664 B`，重复传输 `0 B`，最终实盘 SHA-256 一致。
- **Windows Chrome 1 GiB 浏览器断点恢复**：JS 堆内存仅 `5.62 MiB`，暂停于 `4 MiB` -> 继续至 `8 MiB` -> 刷新页面出现恢复横幅 -> 重选原 1 GiB 文件续传至 `12 MiB` -> 取消后服务端 `.part` 与预留配额均归零。

### 3. 全量回归矩阵
- **Python 单元与集成回归**：**23/23 PASS**（`test_app.py` 16 + `test_v21_multiuser_ai.py` 4 + `test_v21_rc2_hardening.py` 3）。
- **已入库 Playwright 回归（独立测试机实测）**：**7/7 PASS**（`browser_acceptance.mjs`、`file_management_acceptance.mjs`、`ui_regression_acceptance.mjs`、`dx_wp_design_acceptance.mjs` 含 Firefox/WebKit、`round4_hardening_acceptance.mjs`、`round2_acceptance.mjs`、`human_click_audit.mjs` S1–S10，全部 `pageErrors=0`）。注：`round3_dxwp_acceptance.mjs` 已完全合并入 `dx_wp_design_acceptance.mjs`。
- **物理手机真机**：`NOT_TESTED_NO_DEVICE`。

## v2.1.0-rc.3 验收矩阵

1. **Python 单元与集成测试（25/25 全部通过）**：
   - 覆盖原 23 项历史测试 + 新增 `tests/test_v21_rc3_viewable_keys.py`（AES-256-GCM 加密落库、`0600`/`0700` 主密钥权限、普通用户 403、列表无明文、`no-store` 响应头、服务重启持久化、上传不中断、历史摘要用户 409 与精确补录、主密钥缺失 503 防覆盖且 API 认证不中断、`export-master-key` + `restore --master-key-file`、单用户接口与 SPA 深链接 HTML 返回、`FOLDER_NOT_FOUND`/`USER_NOT_FOUND` 错误码）。
2. **真实 Windows Google Chrome 22 项密钥验收（`pageErrors=0`，6 分辨率 0 溢出）**：
   - 新建用户 → 连续 5 次复制（含关闭弹窗、切换视图、F5 刷新、退出重登、192 重启 `r2-drive` 服务后）完全一致，且 `localStorage` 无明文密钥残留。
   - 在线查看/隐藏、复制完整配置与复制 AI 使用说明分离、188 CLI 直接使用复制配置完成 10 MiB 分片上传/下载与双向 SHA-256 一致、复制操作不中断进行中分片上传。
   - 二次确认重置密钥（旧密钥 401、新密钥可重复复制、历史公开分享链接仍 200）、禁用/启用联动、普通用户越权 403。
   - 192 实机导出独立主密钥（`/root/r2-drive-backups/dxwp-master-key-192.key`）并完成备份 + 隔离恢复校验（`verifiedEncryptedKeys=1`，只读审计 `totalIssues=0`）。
   - `demo-ai` 历史用户核验：192 数据库中 `demo-ai` 已处于 `key_version=2`（前缀 `dxwp_sk_cU-xFp`），与本地旧 `dx-wp-test-user.env`（`key_version=1`，前缀 `dxwp_sk_SPoc`）不一致；服务端准确拒绝不匹配补录（`400 KEY_HASH_MISMATCH`），按规则保留原 `demo-ai` 未做自动重置，界面清晰展示「历史摘要密钥（暂不可查看，可补录或重置）」。
3. **真实 Windows Google Chrome 刷新状态保持、前进后退、4 标签页隔离与 AI 异步上传验收（`pageErrors=0`，6 分辨率 0 溢出）**：
   - 覆盖管理员网盘（根/一级/二级+搜索）、管理员图床（根列表模式/子目录图片模式）、用户管理（含搜索）、管理员跨用户 A（三级目录/图床子目录）、跨用户 B、普通用户密钥登录多级目录等 15 类真实 F5 刷新场景，全部精准保持 URL、目标用户、目录 ID 与面包屑。
   - 原生浏览器后退/前进完整走通 `用户管理 → 用户A网盘 → 源码备份 → dx-wp → 2027-01-01` 双向链路，复制站内 URL 在新标签打开直达原位。
   - 4 个并发独立标签页同时重载零污染；覆盖目录改名局部刷新更新面包屑、目录删除回退上级、用户禁用横幅徽章、用户删除回退 `/users`、普通用户访问 `/users` 拦截、密钥重置踢出会话、登出清空 URL 与标签存储。
   - 真实跨服务器异步上传联调：188 CLI 使用 `AI-Refresh` 复制配置以 `--rate-limit 500K` 分片上传至 192 `/项目备份/dx-wp/刷新测试/`；上传期间管理员多次局部刷新与 F5 均停留在原用户原目录且未提前暴露未完成文件；上传完成后局部刷新立即出现；第二文件上传后 F5 两文件俱在；Windows Chrome 真实点击下载并校验本地 SHA-256 逐字节一致；删除后刷新文件清零且空间统计归零。

## v2.1.0-rc.4 验收矩阵（含 4 轮独立黑盒 AI 实测）

1. **Python 单元与集成测试（28/28 全部通过）**：新增 `tests/test_v21_rc4_ai_integration.py`，覆盖 `/api/v1/` Markdown/JSON/OpenAPI/`llms.txt` 匿名只读、9 类角色权限矩阵（匿名/无 Key/无效 Key/已重置旧 Key/已禁用/已到期/用户 A/用户 B/管理员）、纯密钥 ENV 下载与安全文件名（`a.env`、`中文测试.env`、`user-CON.env`）、CLI `--url --key-file` 正常与异常格式拒绝、单归档 `--mode full` 完整迁移备份与空白目录零额外主密钥启动恢复及篡改拒绝对照。
2. **真实 Windows Google Chrome 30 项验收（`tests/browser/rc4_chrome_30point_acceptance.mjs`，`pageErrors=0`，6 分辨率 0 溢出）**：
   - 验证新建 1 字符用户 `a` 与中文用户 `中文测试`、查看/隐藏/复制密钥、连续 4 次下载 `a.env`（含 F5、退出重登与 192 服务重启后）均为 UTF-8 无 BOM 纯原始 Key 且逐字节一致、两种极简 AI 提示词文案精准无误（ENV 模式不含明文 Key、末行均为 `下面是我的要求：`）、普通用户访问 `/key.env` 返回 403、重置密钥后旧 ENV 失效且公开分享保持 200、移动端卡片布局与下载正常。
3. **原生纯 `curl` REST API 与双端 CLI 实测**：
   - 188 无 CLI 环境纯 `curl` 走通文档读取、Bearer 认证、查空间、建中文多级目录、上传真实文档压缩包（103,133 B）、`?verify=1` 实盘校验、下载 SHA-256 核对、重命名、移动、删除。
   - Linux CLI（6 MiB 分片上传 + 中文文件名 + `--key-file` 与旧版 `--config` 兼容）与 Windows 便携 Python 3.11.9 CLI（`whoami`、`upload`、`download`、`rm` 256 KiB 双向 SHA-256 一致，零系统环境污染）均实测通过。
4. **4 轮完全无历史上下文的独立黑盒 AI 实测（`blackbox-user-ai` 隔离子代理，全部首次直接成功、0 人工提示、未安装 CLI）**：
   - R1（直接 Key 上传）：自主 `curl` 读取 `/api/v1/` 文档、新建 `/dxwp`、上传 `project-src-pack.tar.gz`（184,320 B，私密），服务端与下载回读 SHA-256 均一致。
   - R2（纯 Key `a.env` 上传）：自主读取 Chrome 真实下载的 `a.env`、新建 `/dxwp/源码备份`、上传 `release-src-pack.tar.gz`（225,280 B，私密，未上传密钥文件），SHA-256 一致。
   - R3（无 ID 查询并下载最新压缩包）：自主读取 `ai-bb-r3.env`、列举 `/dxwp` 3 个文件并按 `updatedAt` 选中 `archive-2027-01-01-latest.tar.gz`（131,072 B）下载且校验 SHA-256 一致、原文件完好保留。
   - R4（无密钥公开分享链接下载）：直接下载 `public-shared-pack.tar.gz`（153,600 B）并核验 SHA-256 一致。

### v2.1.0 正式发布验收记录

- **Python 单元测试与集成回归**：`28/28` 通过（涵盖旧版迁移、并发备份一致性、多用户隔离、密钥与分享生命周期解耦、18 场景备份恢复、AES-256-GCM 可查看密钥、匿名 API 文档 9 角色权限矩阵、纯密钥 ENV 与单归档完整迁移）。
- **真实 Windows Google Chrome 验收（`headless=false`）**：
  - 测试站：`tests/browser/v210_key_manager_34point_acceptance.mjs` `34/34` 通过（`pageErrors=0`，含服务重启后原密钥不变、重置保分享、快速切用户不串键、剪贴板失败报错、并发上传不受影响及 375/390/430 移动端触摸验收）。
  - 生产站：管理员登录、统一密钥管理弹窗、普通用户全流程、跨用户多级目录 F5 与局部刷新、跨服务器小文件上传与 Windows Chrome 下载三端 SHA-256 一致、分享生命周期解耦及 375/390/430 移动端全绿（`pageErrors=0`）。
- **公网全新安装与升级预演**：全新公网 Clone 28/28 通过；未修改 `install.sh` 真实联网一键安装自动解析 `v2.1.0` 并启动运行；`v2.0.0 -> v2.1.0` 升级、回滚与单归档空白恢复全部通过。
- **物理真机覆盖**：无可用物理 iPhone / Android 设备，如实标注 `NOT_TESTED_NO_DEVICE`。


## v2.2.0 测试矩阵补充（2027-01-02）
- 自动化测试：`tests/test_v22_large_file_and_capacity.py`（含 1 GiB–10 TiB **模拟容量边界矩阵**、25 项并发与边界场景、Schema v6→v7 无损升级、Python 3.9 multipart 兼容、API/CLI 一致性），全套 35 项测试全部通过。
- 真实公网大文件传输（188 → 192）：`1 KiB`、`1 MiB`、`100 MiB`、`1 GiB`（含停服重启续传）以及 **`10 GiB + 64 MiB`**（512 MiB 中断续传、零字节重复重传、Range 206 头/中/尾抽检、峰值 RSS 46.46 MB）。
- 6 场景零历史独立 AI 盲测（A 常规上传、B 12 GiB 分片预检/会话创建与释放、C 25 GiB 磁盘缺口计算、D 下载核验、E 纯密钥 ENV 模式、F 100 KiB 管理员上限识别）：6/6 一次通过。
- Windows 可见 Google Chrome 28 项验收：28/28 通过，`pageErrors=0`，6 组桌面/移动端分辨率零溢出。
- 实体手机测试：`NOT_TESTED_NO_DEVICE`（按授权跳过）。
