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
