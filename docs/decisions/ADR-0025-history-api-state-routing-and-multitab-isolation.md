# ADR-0025：基于 History API 的 URL 状态同步、多标签页隔离与局部刷新机制

- 状态：已采纳（`v2.1.0-rc.3`）
- 关联决策：[ADR-0003](ADR-0003-native-frontend.md)、[ADR-0008](ADR-0008-local-dom-updates.md)、[ADR-0009](ADR-0009-stable-ids-and-tokens.md)

## 背景

在 `v2.1.0-rc.2` 之前，前端全部导航状态（`S.view`、`S.managingUser`、`S.folder`、`S.imageFolder`、`S.search`）仅保存在页面内存中，`init()` 总是硬编码进入 `S.view = "drive"` 与 `root` 目录。当管理员进入普通用户目录等待 AI 异步上传完成后按浏览器 F5 刷新，页面会直接退回管理员自己的根目录，严重影响真实使用体验。

## 决策

结合 Google Drive、Nextcloud、Cloudreve、File Browser 的成熟实践与 `dx-wp` 原生轻量 JS 架构，在不引入任何重型前端框架的前提下采用以下方案：

1. **URL 作为每个标签页的单一导航状态源（History API）**：
   - 路由格式：`/drive`、`/drive/folders/<folderId>`、`/images`、`/images/folders/<folderId>`、`/users`、`/users/<userId>/drive`、`/users/<userId>/drive/folders/<folderId>`、`/users/<userId>/images`、`/users/<userId>/images/folders/<folderId>`。
   - 查询参数仅承载非敏感视图参数：`?q=<search>`、`&view=grid|list`（图床按标签页独立）、`&sort=<sort>`。
   - 任何疑似敏感参数名（`key`、`apiKey`、`token`、`password`、`cookie`、`secret`、`auth`）在入口即通过 `replaceState` 剥离，且服务端权限校验保持唯一权威。
   - 依赖稳定目录 ID（而非易变路径名），因此目录被重命名或移动后刷新仍能准确停留在原目录并自动刷新面包屑。
2. **多标签页彻底隔离**：
   - 不使用全局共享 `localStorage` 存储当前管理目标用户或当前目录，确保 4 个及以上标签页分别浏览管理员自己、用户 A、用户 B 与用户管理时互不干扰。
   - 滚动位置保存在标签页隔离的 `sessionStorage`（按 `pathname + search` 分键），登出时统一清空，不同身份重新登录不继承上一身份的私有 URL。
3. **请求序号与取消保护（防旧响应覆盖新状态）**：
   - 引入单调递增 `_navSeq` 与 `AbortController`，切换用户或目录时立即取消已过期的导航请求，所有工作区接口显式绑定快照 `targetUserId`，杜绝旧响应晚返回覆盖新页面数据。
4. **网盘/图床工具栏局部刷新按钮（`localRefresh()`）**：
   - 局部重拉当前目录列表、统计、配额条与面包屑，不整页重建 DOM，保持滚动位置、搜索词、管理视角与进行中的上传任务；具备并发防抖锁与旋转加载反馈。
   - 不引入高频自动轮询或 WebSocket 常驻进程，保持低资源消耗。
5. **完整异常回退矩阵**：
   - 目录已删除（`404 FOLDER_NOT_FOUND`）：按缓存祖先链回退至最近存活父目录或根目录并提示。
   - 管理目标用户已删除（`404 USER_NOT_FOUND`）：返回 `/users` 并明确提示，严禁静默跳转到其他用户。
   - 管理目标用户已禁用：保留管理员只读/管理视角并在顶部横幅实时显示「已禁用」徽章。
   - 普通用户越权访问管理 URL：拦截回退至 `/drive`；会话失效或密钥重置（`401`/`403`）清理工作区状态并返回登录页。
   - 网络断开：提示失败但保留当前 URL、目录与列表，恢复后直接局部刷新即可。

## 后果

- 浏览器 F5、强制刷新、前进后退、复制站内链接新标签打开、多标签页同时管理不同用户均符合成熟文件管理器直觉。
- 管理员等待 AI 异步上传期间可随时局部刷新或 F5，未完成文件不提前暴露，完成后立即可见并可下载校验。
