/* dx-wp v2.1.0 Multi-User, Key Login, Admin Console, AI Prompt & Resumable Chunked Upload UI */
(function () {
  // Extend shared state S cleanly without breaking existing fields
  Object.assign(S, {
    userId: "",
    loginTab: "account",
    quotaBytes: null,
    usedBytes: 0,
    reservedBytes: 0,
    expiresAt: null,
    managingUser: null,
    adminUsers: [],
    adminDisk: null,
    adminSearch: "",
    userModal: null,
    keyRevealModal: null,
    userDeleteModal: null,
    resumableSaved: [],
  });

  // Add linear 24x24 SVG icons matching dx-wp DESIGN_SYSTEM.md
  Object.assign(ICONS, {
    users: '<path d="M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2"/><circle cx="9" cy="7" r="4"/><path d="M22 21v-2a4 4 0 0 0-3-3.87"/><path d="M16 3.13a4 4 0 0 1 0 7.75"/>',
    key: '<circle cx="7.5" cy="15.5" r="5.5"/><path d="m21 2-9.6 9.6"/><path d="m15.5 7.5 3 3L22 7l-3-3"/>',
    copy: '<rect width="14" height="14" x="8" y="8" rx="2" ry="2"/><path d="M4 16c-1.1 0-2-.9-2-2V4c0-1.1.9-2 2-2h10c1.1 0 2 .9 2 2"/>',
    terminal: '<polyline points="4 17 10 11 4 5"/><line x1="12" x2="20" y1="19" y2="19"/>',
    userPlus: '<path d="M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2"/><circle cx="9" cy="7" r="4"/><line x1="19" x2="19" y1="8" y2="14"/><line x1="22" x2="16" y1="11" y2="11"/>',
    shield: '<path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10"/>',
    arrowLeft: '<path d="m12 19-7-7 7-7"/><path d="M19 12H5"/>',
    pause: '<rect x="6" y="4" width="4" height="16"/><rect x="14" y="4" width="4" height="16"/>',
    play: '<polygon points="6 4 20 12 6 20 6 4"/>',
    ban: '<circle cx="12" cy="12" r="10"/><path d="m4.9 4.9 14.2 14.2"/>',
    copy: '<rect width="14" height="14" x="8" y="8" rx="2" ry="2"/><path d="M4 16c-1.1 0-2-.9-2-2V4c0-1.1.9-2 2-2h10c1.1 0 2 .9 2 2"/>',
    fileCode: '<path d="M14.5 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V7.5L14.5 2z"/><polyline points="14 2 14 8 20 8"/><path d="m10 13-2 2 2 2"/><path d="m14 17 2-2-2-2"/>',
    eyeOff: '<path d="M9.88 9.88a3 3 0 1 0 4.24 4.24"/><path d="M10.73 5.08A10.43 10.43 0 0 1 12 5c7 0 10 7 10 7a13.16 13.16 0 0 1-1.67 2.68"/><path d="M6.61 6.61A13.526 13.526 0 0 0 2 12s3 7 10 7a9.74 9.74 0 0 0 5.39-1.61"/><line x1="2" x2="22" y1="2" y2="22"/>',
  });

  const RESUME_STORAGE_KEY = "dxwp_resumable_uploads_v1";
  const DEFAULT_CHUNK_THRESHOLD = 8 * 1024 * 1024; // 8 MiB
  const DEFAULT_CHUNK_SIZE = 4 * 1024 * 1024; // 4 MiB

  function getChunkThreshold() {
    return typeof window.__DXWP_CHUNK_THRESHOLD__ === "number" ? window.__DXWP_CHUNK_THRESHOLD__ : DEFAULT_CHUNK_THRESHOLD;
  }
  function getChunkSize() {
    return typeof window.__DXWP_CHUNK_SIZE__ === "number" ? window.__DXWP_CHUNK_SIZE__ : DEFAULT_CHUNK_SIZE;
  }
  function loadSavedResumable() {
    try {
      const raw = sessionStorage.getItem(RESUME_STORAGE_KEY);
      const arr = raw ? JSON.parse(raw) : [];
      return Array.isArray(arr) ? arr : [];
    } catch {
      return [];
    }
  }
  function persistSavedResumable(arr) {
    S.resumableSaved = arr;
    try {
      sessionStorage.setItem(RESUME_STORAGE_KEY, JSON.stringify(arr));
    } catch {}
  }
  function saveResumableEntry(entry) {
    const arr = loadSavedResumable().filter((x) => x.uploadId !== entry.uploadId);
    arr.push(entry);
    persistSavedResumable(arr);
  }
  function removeResumableEntry(uploadId) {
    persistSavedResumable(loadSavedResumable().filter((x) => x.uploadId !== uploadId));
  }

  function isWorkspacePath(path) {
    return (
      path.startsWith("/api/stats") ||
      path.startsWith("/api/drive/") ||
      path.startsWith("/api/image-host/") ||
      path.startsWith("/api/upload") ||
      path.startsWith("/api/items/")
    );
  }

  // Wrap api() to transparently attach X-Target-User when admin manages another user
  const _origApi = window.api;
  window.api = async function api(path, opt = {}) {
    const headers = new Headers(opt.headers || {});
    if (S.managingUser && S.role === "admin" && isWorkspacePath(path)) {
      headers.set("X-Target-User", S.managingUser.id);
    }
    return _origApi(path, { ...opt, headers });
  };

  // Wrap sendUploadXhr to forward X-Target-User when admin uploads into managed user's space
  const _origSendUploadXhr = window.sendUploadXhr;
  window.sendUploadXhr = function sendUploadXhr(t, conflictPolicy) {
    return new Promise((resolve, reject) => {
      const form = new FormData();
      form.append("folderId", t.targetFolderId || t.folderId || "root");
      form.append("conflictPolicy", conflictPolicy || "cancel");
      form.append("file", t.file, t.name);
      const xhr = new XMLHttpRequest();
      t._xhr = xhr;
      xhr.open("POST", t.kind === "imageHost" ? "/api/image-host/upload" : "/api/upload");
      const csrf = getCsrfToken();
      if (csrf) xhr.setRequestHeader("X-CSRF-Token", csrf);
      if (t.targetUserId) xhr.setRequestHeader("X-Target-User", t.targetUserId);
      xhr.upload.onprogress = (e) => {
        if (e.lengthComputable) {
          t.progress = Math.min(99, Math.round((e.loaded / e.total) * 100));
          updateUploadDom();
        }
      };
      xhr.onload = () => {
        if (xhr.status >= 200 && xhr.status < 300) {
          try {
            resolve(JSON.parse(xhr.responseText || "{}"));
          } catch {
            resolve({});
          }
        } else {
          const err = new Error(parseErr(xhr.responseText));
          err.status = xhr.status;
          reject(err);
        }
      };
      xhr.onerror = () => reject(new Error("网络错误"));
      xhr.onabort = () => {
        const err = new Error("已取消");
        err.aborted = true;
        reject(err);
      };
      xhr.send(form);
    });
  };

  // Wrap downloadFile so admin downloads from managed user's space cleanly
  window.downloadFile = function downloadFile(id) {
    const q = S.managingUser && S.role === "admin" ? `?userId=${enc(S.managingUser.id)}` : "";
    const a = document.createElement("a");
    a.href = `/api/drive/files/${enc(id)}/download${q}`;
    a.download = "";
    document.body.appendChild(a);
    a.click();
    a.remove();
  };

  // Quota summary widget for sidebar & drawer
  function quotaWidgetHtml() {
    const used = S.managingUser ? (S.stats?.usedBytes ?? S.stats?.totalBytes ?? 0) : (S.view === "users" ? (S.usedBytes ?? 0) : (S.stats?.usedBytes ?? S.usedBytes ?? 0));
    const quota = S.managingUser ? S.stats?.quotaBytes : (S.view === "users" ? S.quotaBytes : (S.stats?.quotaBytes !== undefined ? S.stats.quotaBytes : S.quotaBytes));
    const label = S.managingUser ? `${esc(S.managingUser.username)} 空间` : "我的空间";
    if (quota == null) {
      return `<div class="quota-box"><div class="quota-head"><span>${label}</span><span>${fmtSize(used)}</span></div><small>空间配额：不限</small></div>`;
    }
    const pct = quota > 0 ? Math.min(100, Math.round((used / quota) * 100)) : 100;
    const cls = pct >= 95 ? "full" : pct >= 80 ? "warn" : "";
    return `<div class="quota-box"><div class="quota-head"><span>${label}</span><span>${pct}%</span></div><div class="quota-bar ${cls}"><i style="width:${pct}%"></i></div><small>${fmtSize(used)} / ${fmtSize(quota)}</small></div>`;
  }

  // Admin cross-user management banner
  function managingBannerHtml() {
    if (!S.managingUser || S.role !== "admin") return "";
    const u = S.managingUser;
    const viewLabel = S.view === "imageHost" ? "图床" : "网盘";
    const switchBtn =
      S.view === "imageHost"
        ? `<button type="button" class="secondary" onclick="enterManagedUser('${esc(u.id)}','drive')">切换至该用户网盘</button>`
        : `<button type="button" class="secondary" onclick="enterManagedUser('${esc(u.id)}','imageHost')">切换至该用户图床</button>`;
    return `<div class="manage-banner" id="manageUserBanner" role="region" aria-label="管理员跨用户视角"><div class="manage-banner-info">${svgIcon("shield")}<span>当前正在管理「<b>${esc(u.username)}</b>」的${viewLabel}（管理员视角）</span>${u.status && u.status !== "active" ? statusBadgeHtml(u.status) : ""}</div><div class="manage-banner-actions">${switchBtn}<button type="button" class="secondary" onclick="exitManagedUser('users')">${svgIcon("arrowLeft")}<span>返回用户管理</span></button><button type="button" class="primary" onclick="exitManagedUser('drive')">回到我的网盘</button></div></div>`;
  }

  function statusBadgeHtml(st) {
    if (st === "disabled") return '<span class="status-pill disabled">已禁用</span>';
    if (st === "expired") return '<span class="status-pill expired">已过期</span>';
    return '<span class="status-pill active">正常</span>';
  }

  // Override navHtml & drawerHtml to add admin-only "用户管理" + quota box
  window.navHtml = function navHtml(active) {
    const isAdmin = S.role === "admin";
    return `<nav class="nav-group"><button type="button" class="nav ${active === "drive" && !S.managingUser ? "active" : ""}" onclick="closeDrawer();goDrive()">${svgIcon("drive")}<span>我的网盘</span></button><button type="button" class="nav ${active === "imageHost" && !S.managingUser ? "active" : ""}" onclick="closeDrawer();goImageHost()">${svgIcon("image")}<span>我的图床</span></button>${isAdmin ? `<button type="button" class="nav ${active === "users" || S.managingUser ? "active" : ""}" onclick="closeDrawer();goUsers()">${svgIcon("users")}<span>用户管理</span></button>` : ""}</nav>`;
  };

  window.drawerHtml = function drawerHtml(active) {
    const refreshCall = active === "users" ? "refreshUsers()" : active === "imageHost" ? "refreshImageHost(true)" : "refresh()";
    return `<div class="mobile-drawer-backdrop" id="drawerBackdrop" onclick="closeDrawer()"></div><aside class="mobile-drawer" id="mobileDrawer"><div class="brand">${brandMarkHtml()}<span><b>${esc(S.siteName)}</b><small>${esc(S.username)}</small></span></div>${navHtml(active)}${quotaWidgetHtml()}<div class="drawer-divider"></div><button type="button" class="nav drawer-refresh" onclick="closeDrawer();${refreshCall}">${svgIcon("refresh")}<span>刷新</span></button><button type="button" class="secondary logout drawer-logout" onclick="logout()">${svgIcon("logOut")}<span>退出登录</span></button></aside>`;
  };

  // Override goDrive / goImageHost so admin sidebar navigation ALWAYS returns to own space
  window.goDrive = function goDrive() {
    if (S.managingUser) {
      S.managingUser = null;
      S.folder = "root";
    }
    _revealedKeys.clear();
    S.view = "drive";
    S.search = "";
    S.error = "";
    clearAllSelections();
    refresh();
  };
  window.goImageHost = function goImageHost() {
    if (S.managingUser) {
      S.managingUser = null;
      S.imageFolder = "root";
    }
    _revealedKeys.clear();
    S.view = "imageHost";
    S.search = "";
    S.error = "";
    clearAllSelections();
    refreshImageHost();
  };
  window.goUsers = async function goUsers() {
    if (S.role !== "admin") return;
    S.managingUser = null;
    S.view = "users";
    S.search = "";
    S.error = "";
    clearAllSelections();
    await refreshUsers();
  };
  window.refreshUsers = async function refreshUsers() {
    try {
      const q = S.adminSearch ? `?q=${enc(S.adminSearch)}` : "";
      const data = await api(`/api/admin/users${q}`);
      S.adminUsers = data.users || [];
      S.adminDisk = data.disk || null;
      S.adminMasterKeyStatus = data.masterKeyStatus || "ok";
      const selfRow = S.adminUsers.find((u) => (S.userId && u.id === S.userId) || u.role === "admin");
      if (selfRow) {
        S.usedBytes = selfRow.usedBytes ?? S.usedBytes;
        S.quotaBytes = selfRow.quotaBytes ?? null;
      }
      S.error = "";
    } catch (e) {
      S.error = e.message || "加载用户列表失败";
    }
    render();
  };

  window.enterManagedUser = function enterManagedUser(userId, targetView = "drive") {
    if (S.role !== "admin") return;
    const found = S.adminUsers.find((u) => u.id === userId) || S.managingUser;
    if (!found) return;
    S.managingUser = { id: found.id, username: found.username, status: found.status, quotaBytes: found.quotaBytes };
    S.folder = "root";
    S.imageFolder = "root";
    S.search = "";
    S.error = "";
    clearAllSelections();
    S.view = targetView;
    if (targetView === "imageHost") refreshImageHost();
    else refresh();
  };

  window.exitManagedUser = function exitManagedUser(dest = "users") {
    S.managingUser = null;
    S.folder = "root";
    S.imageFolder = "root";
    S.search = "";
    clearAllSelections();
    if (dest === "users" && S.role === "admin") goUsers();
    else goDrive();
  };

  // Override init() to populate richer /api/me fields & resumable session recovery
  window.init = async function init() {
    S.resumableSaved = loadSavedResumable();
    try {
      const st = await api("/api/status");
      S.siteName = st.siteName;
      document.title = S.siteName;
      if (!st.initialized) {
        S.view = "init";
        return render();
      }
      try {
        const me = await api("/api/me");
        S.userId = me.id || "";
        S.username = me.username;
        S.role = me.role;
        S.csrfToken = me.csrfToken || getCsrfToken();
        S.quotaBytes = me.quotaBytes ?? null;
        S.usedBytes = me.usedBytes ?? 0;
        S.reservedBytes = me.reservedBytes ?? 0;
        S.expiresAt = me.expiresAt ?? null;
        S.view = "drive";
        await refresh();
      } catch {
        S.view = "login";
        render();
      }
    } catch (e) {
      S.error = e.message;
      S.view = "login";
      render();
    }
  };

  // Override auth() with "账号登录 | 密钥登录" tabs
  window.switchLoginTab = function switchLoginTab(tab) {
    S.loginTab = tab === "key" ? "key" : "account";
    S.error = "";
    render();
  };

  window.submitKeyLogin = async function submitKeyLogin(e) {
    e.preventDefault();
    const btn = e.target.querySelector("button.primary");
    if (btn) {
      if (btn.disabled) return;
      btn.disabled = true;
      btn.textContent = "验证中...";
    }
    const rawKey = String(new FormData(e.target).get("apiKey") || "").trim();
    try {
      const me = await api("/api/login/key", { method: "POST", body: JSON.stringify({ apiKey: rawKey }) });
      S.error = "";
      S.userId = me.id || "";
      S.username = me.username;
      S.role = me.role;
      S.csrfToken = me.csrfToken || getCsrfToken();
      S.quotaBytes = me.quotaBytes ?? null;
      S.usedBytes = me.usedBytes ?? 0;
      S.managingUser = null;
      S.view = "drive";
      await refresh();
    } catch (err) {
      S.error = err.message || "密钥登录失败";
      render();
    }
  };

  window.auth = function auth(isInit) {
    app.className = "auth";
    if (isInit) {
      app.innerHTML = `<form class="card" id="initForm"><div class="brand">${brandMarkHtml()}<span><b>${esc(S.siteName)}</b><small>私人网盘</small></span></div><h1>创建系统管理员</h1><p>首次部署需要创建管理员账户。</p>${S.error ? `<div class="alert"><span>${esc(S.error)}</span></div>` : ""}${S.adminMasterKeyStatus === "missing" || S.adminMasterKeyStatus === "invalid" ? `<div class="mk-warn-banner" role="alert">检测到加密主密钥缺失或异常：现有普通用户 API 摘要认证仍可正常使用，但管理员查看/复制/新建/重置密钥已暂停，请先从受限备份恢复服务器主密钥。</div>` : ""}<label><span>用户名</span><input name="username" value="${esc(S.loginUser)}" autocomplete="username" minlength="3" maxlength="32" required></label><label><span>密码</span><span class="pw-wrap"><input name="password" type="password" autocomplete="new-password" minlength="10" required><button type="button" class="pw-toggle" onclick="togglePw(this)" title="显示密码" aria-label="显示密码">${svgIcon("eye")}</button></span></label><button class="primary full">完成初始化</button></form>`;
      $("initForm").onsubmit = submitInit;
      return;
    }
    const tab = S.loginTab === "key" ? "key" : "account";
    const tabsHtml = `<div class="login-tabs" role="tablist"><button type="button" role="tab" data-login-tab="account" aria-selected="${tab === "account"}" class="${tab === "account" ? "active" : ""}" onclick="switchLoginTab('account')">账号登录</button><button type="button" role="tab" data-login-tab="key" aria-selected="${tab === "key"}" class="${tab === "key" ? "active" : ""}" onclick="switchLoginTab('key')">密钥登录</button></div>`;
    if (tab === "key") {
      app.innerHTML = `<form class="card" id="keyLoginForm"><div class="brand">${brandMarkHtml()}<span><b>${esc(S.siteName)}</b><small>私人网盘</small></span></div><h1>登录网盘</h1>${tabsHtml}<p>普通用户请粘贴管理员分配的访问密钥登录个人空间。</p>${S.error ? `<div class="alert"><span>${esc(S.error)}</span></div>` : ""}<label><span>访问密钥</span><span class="pw-wrap"><input name="apiKey" type="password" placeholder="请输入访问密钥" autocomplete="off" spellcheck="false" required><button type="button" class="pw-toggle" onclick="togglePw(this)" title="显示密钥" aria-label="显示密钥">${svgIcon("eye")}</button></span></label><button class="primary full">使用密钥登录</button></form>`;
      $("keyLoginForm").onsubmit = submitKeyLogin;
      return;
    }
    app.innerHTML = `<form class="card" id="loginForm"><div class="brand">${brandMarkHtml()}<span><b>${esc(S.siteName)}</b><small>私人网盘</small></span></div><h1>登录网盘</h1>${tabsHtml}<p>使用管理员账户进入私人空间。</p>${S.error ? `<div class="alert"><span>${esc(S.error)}</span></div>` : ""}<label><span>用户名</span><input name="username" value="${esc(S.loginUser)}" autocomplete="username" minlength="3" maxlength="32" required></label><label><span>密码</span><span class="pw-wrap"><input name="password" type="password" autocomplete="current-password" minlength="1" required><button type="button" class="pw-toggle" onclick="togglePw(this)" title="显示密码" aria-label="显示密码">${svgIcon("eye")}</button></span></label><button class="primary full">确认登录</button></form>`;
    $("loginForm").onsubmit = submitLogin;
  };

  // Wrap logout to also reset managingUser & admin state
  const _origLogout = window.logout;
  window.logout = async function logout() {
    S.managingUser = null;
    S.adminUsers = [];
  S.adminMasterKeyStatus = "ok";
  S.resetKeyModal = null;
  const _revealedKeys = new Map();
    S.userModal = null;
    S.keyRevealModal = null;
    S.userDeleteModal = null;
    S.resetKeyModal = null;
    _revealedKeys.clear();
    return _origLogout();
  };

  // Wrap drive() & imageHost() to inject quota widget, admin banner, and resumable recovery banner
  const _origDrive = window.drive;
  window.drive = function drive() {
    _origDrive();
    const aside = document.querySelector(".shell > aside");
    if (aside && !aside.querySelector(".quota-box")) {
      aside.querySelector(".logout")?.insertAdjacentHTML("beforebegin", quotaWidgetHtml());
    }
    const work = document.querySelector(".work");
    if (work && S.managingUser) {
      work.insertAdjacentHTML("afterbegin", managingBannerHtml());
    }
    renderResumeBanners();
  };

  const _origImageHost = window.imageHost;
  window.imageHost = function imageHost() {
    _origImageHost();
    const aside = document.querySelector(".shell > aside");
    if (aside && !aside.querySelector(".quota-box")) {
      aside.querySelector(".logout")?.insertAdjacentHTML("beforebegin", quotaWidgetHtml());
    }
    const work = document.querySelector(".work");
    if (work && S.managingUser) {
      work.insertAdjacentHTML("afterbegin", managingBannerHtml());
    }
  };

  // Override render() to support S.view === "users"
  const _origRender = window.render;
  window.render = function render() {
    if (S.view === "users") {
      destroySortables();
      return usersView();
    }
    return _origRender();
  };

  // === ADMIN USER MANAGEMENT VIEW & MODALS ===
  function buildAiPrompt(user) {
    const origin = location.origin;
    const uname = user?.username || "<用户名>";
    return [
      `请将本项目需要归档保存的文件通过 dx-wp 官方命令行客户端上传到我的私人网盘：`,
      ``,
      `1. 网盘地址：${origin}`,
      `2. API 版本：v1（${origin}/api/v1/）`,
      `3. 目标用户：${uname}`,
      `4. 客户端获取（当前候选测试版可直接执行，正式发布后可改为对应 GitHub Release）：`,
      `   mkdir -p ~/.local/bin && curl -fsSL "${origin}/assets/dxwp.py" -o ~/.local/bin/dxwp && chmod +x ~/.local/bin/dxwp`,
      `5. 密钥配置文件位置：~/.config/dxwp/config.env（Linux 请设置 chmod 600）`,
      `6. 配置文件格式（请由管理员单独提供密钥填入，切勿输出完整密钥）：`,
      `   DXWP_URL=${origin}`,
      `   DXWP_API_KEY=<在此填入管理员单独提供的访问密钥>`,
      `7. 登录与空间校验命令：`,
      `   ~/.local/bin/dxwp whoami --json`,
      `   ~/.local/bin/dxwp status --json`,
      `8. 自动建目录并上传源码包命令（默认私密、自动分片断点续传并双向 SHA256 核验）：`,
      `   ~/.local/bin/dxwp upload ./project-backup.tar.gz --dir "/项目备份/<项目名>/$(date +%F)" --json`,
      `   （也可先运行 ~/.local/bin/dxwp mkdir "/项目备份/<项目名>/$(date +%F)"）`,
      `9. 中断后续传命令：`,
      `   ~/.local/bin/dxwp resume --json`,
      `10. 独立复核服务端实盘 SHA256 命令：`,
      `   ~/.local/bin/dxwp verify <file-id> --local ./project-backup.tar.gz --json`,
      `11. 上传完成后请按以下格式向我汇报：`,
      `   - 项目名称、网盘目标路径、文件 ID、文件名`,
      `   - 源文件大小与服务端大小`,
      `   - 本地 SHA256 与服务端 SHA256 及校验结论`,
      `   - 上传耗时、平均速度、重试次数、是否触发断点续传`,
      `12. 安全红线：`,
      `   - 绝对禁止在终端日志、代码、Git 或汇报中输出完整 DXWP_API_KEY；`,
      `   - 打包前必须排查并排除服务器密码、SSH 私钥、GitHub Token、生产数据库等敏感文件；`,
      `   - 禁止默认删除本地原始备份文件。`,
    ].join("\n");
  }

  window.copyAiPromptForUser = async function copyAiPromptForUser(userId) {
    const u = S.adminUsers.find((x) => x.id === userId) || S.keyRevealModal?.user;
    if (!u) return;
    const text = buildAiPrompt(u);
    try {
      await navigator.clipboard.writeText(text);
      toast(`已复制「${u.username}」的 AI 使用说明（不含完整密钥）`);
    } catch {
      toast("剪贴板写入失败，请手动复制", true);
    }
  };

  window.copyPlainText = async function copyPlainText(text, okMsg) {
    try {
      await navigator.clipboard.writeText(text);
      toast(okMsg);
    } catch {
      toast("剪贴板写入失败，请手动复制", true);
    }
  };

  window.downloadKeyConfig = function downloadKeyConfig() {
    const m = S.keyRevealModal;
    if (!m) return;
    const content = `# dx-wp client credentials (${m.user.username})\nDXWP_URL=${location.origin}\nDXWP_API_KEY=${m.apiKey}\n`;
    const blob = new Blob([content], { type: "text/plain;charset=utf-8" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = `dxwp-${m.user.username}.env`;
    document.body.appendChild(a);
    a.click();
    a.remove();
    URL.revokeObjectURL(url);
    toast("已下载凭据配置文件，请妥善保管");
  };

  window.openCreateUserModal = function openCreateUserModal() {
    S.userModal = { mode: "create", username: "", note: "", quotaVal: "", quotaUnit: "GB", expiresDate: "", disabled: false, error: "" };
    render();
    focusWithoutScroll("umUsername");
  };

  window.openEditUserModal = function openEditUserModal(userId) {
    const u = S.adminUsers.find((x) => x.id === userId);
    if (!u) return;
    let qVal = "", qUnit = "GB";
    if (u.quotaBytes != null) {
      if (u.quotaBytes >= 1024 ** 3 && u.quotaBytes % (1024 ** 3) === 0) {
        qVal = String(u.quotaBytes / 1024 ** 3);
        qUnit = "GB";
      } else {
        qVal = String(Number((u.quotaBytes / 1024 ** 2).toFixed(2)));
        qUnit = "MB";
      }
    }
    let expDate = "";
    if (u.expiresAt) {
      const d = new Date(u.expiresAt * 1000);
      expDate = `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
    }
    S.userModal = { mode: "edit", id: u.id, role: u.role, username: u.username, note: u.note || "", quotaVal: qVal, quotaUnit: qUnit, expiresDate: expDate, disabled: u.disabled, error: "" };
    render();
  };

  window.closeUserModal = function closeUserModal() {
    S.userModal = null;
    render();
  };

  window.closeKeyRevealModal = function closeKeyRevealModal() {
    S.keyRevealModal = null;
    render();
  };

  window.submitUserModal = async function submitUserModal(e) {
    e.preventDefault();
    const m = S.userModal;
    if (!m) return;
    const btn = e.target.querySelector("button.primary");
    if (btn) {
      if (btn.disabled) return;
      btn.disabled = true;
    }
    const username = ($("umUsername")?.value || "").trim();
    const note = ($("umNote")?.value || "").trim();
    const qRaw = ($("umQuotaVal")?.value || "").trim();
    const qUnit = $("umQuotaUnit")?.value || "GB";
    let quotaBytes = null;
    if (qRaw !== "") {
      const num = Number(qRaw);
      if (!Number.isFinite(num) || num < 0) {
        S.userModal.error = "空间限制必须是非负数字";
        render();
        return;
      }
      quotaBytes = Math.round(num * (qUnit === "GB" ? 1024 ** 3 : 1024 ** 2));
    }
    const expRaw = ($("umExpiresDate")?.value || "").trim();
    let expiresAt = null;
    if (expRaw) {
      const ms = Date.parse(`${expRaw}T23:59:59`);
      if (!Number.isFinite(ms)) {
        S.userModal.error = "有效期日期格式无效";
        render();
        return;
      }
      expiresAt = Math.floor(ms / 1000);
    }
    const disabled = !$("umEnabled")?.checked;

    try {
      if (m.mode === "create") {
        const res = await api("/api/admin/users", {
          method: "POST",
          body: JSON.stringify({ username, note, quotaBytes, expiresAt, disabled }),
        });
        S.userModal = null;
        S.keyRevealModal = { title: "用户创建成功", user: res.user, apiKey: res.apiKey };
        toast(`已创建用户「${res.user.username}」`);
        await refreshUsers();
      } else {
        await api(`/api/admin/users/${enc(m.id)}`, {
          method: "PATCH",
          body: JSON.stringify({ username, note, quotaBytes, expiresAt, disabled }),
        });
        S.userModal = null;
        toast("用户信息已更新");
        await refreshUsers();
      }
    } catch (err) {
      S.userModal.error = err.message || "保存失败";
      S.userModal.username = username;
      S.userModal.note = note;
      S.userModal.quotaVal = qRaw;
      S.userModal.quotaUnit = qUnit;
      S.userModal.expiresDate = expRaw;
      S.userModal.disabled = disabled;
      render();
    }
  };

  async function fetchUserKeyOnDemand(userId) {
    return await api(`/api/admin/users/${enc(userId)}/key`);
  }

  window.toggleRevealUserKey = async function toggleRevealUserKey(userId) {
    if (_revealedKeys.has(userId)) {
      _revealedKeys.delete(userId);
      render();
      return;
    }
    try {
      const data = await fetchUserKeyOnDemand(userId);
      _revealedKeys.set(userId, data.apiKey);
      render();
    } catch (err) {
      toast(err.message || "读取密钥失败", true);
    }
  };

  window.copyUserApiKey = async function copyUserApiKey(userId) {
    try {
      const cached = _revealedKeys.get(userId);
      const keyVal = cached || (await fetchUserKeyOnDemand(userId)).apiKey;
      await writeClipboard(keyVal);
      toast("已复制当前有效完整密钥");
    } catch (err) {
      toast(err.message || "复制密钥失败", true);
    }
  };

  window.copyUserFullConfig = async function copyUserFullConfig(userId) {
    try {
      const data = await fetchUserKeyOnDemand(userId);
      await writeClipboard(data.configText || `DXWP_URL=${location.origin}\nDXWP_API_KEY=${data.apiKey}\n`);
      toast("已复制完整配置（包含敏感密钥，请妥善保管）");
    } catch (err) {
      toast(err.message || "复制完整配置失败", true);
    }
  };

  window.copyModalFullConfig = async function copyModalFullConfig() {
    const m = S.keyRevealModal;
    if (!m || !m.apiKey) return;
    try {
      await writeClipboard(`DXWP_URL=${location.origin}\nDXWP_API_KEY=${m.apiKey}\n`);
      toast("已复制完整配置（包含敏感密钥，请妥善保管）");
    } catch (err) {
      toast(err.message || "复制完整配置失败", true);
    }
  };

  window.openResetKeyModal = function openResetKeyModal(userId) {
    const u = S.adminUsers.find((x) => x.id === userId);
    if (!u) return;
    S.resetKeyModal = { id: u.id, username: u.username, busy: false, error: "" };
    render();
  };

  window.closeResetKeyModal = function closeResetKeyModal() {
    S.resetKeyModal = null;
    render();
  };

  window.confirmResetUserKey = async function confirmResetUserKey() {
    const m = S.resetKeyModal;
    if (!m || m.busy) return;
    m.busy = true;
    m.error = "";
    render();
    try {
      const res = await api(`/api/admin/users/${enc(m.id)}/reset-key`, { method: "POST", body: "{}" });
      _revealedKeys.delete(m.id);
      S.resetKeyModal = null;
      S.keyRevealModal = { title: "密钥已重置（旧密钥与旧会话已立即失效）", user: res.user, apiKey: res.apiKey };
      toast(`已重置「${m.username}」的访问密钥`);
      await refreshUsers();
    } catch (err) {
      m.busy = false;
      m.error = err.message || "重置失败";
      render();
    }
  };

  // Backwards-compatible alias opening the secondary confirmation modal
  window.resetUserKey = function resetUserKey(userId) {
    openResetKeyModal(userId);
  };

  window.toggleUserDisabled = async function toggleUserDisabled(userId, nextDisabled) {
    try {
      await api(`/api/admin/users/${enc(userId)}`, { method: "PATCH", body: JSON.stringify({ disabled: nextDisabled }) });
      toast(nextDisabled ? "已禁用该用户（会话与公开分享已停止）" : "已重新启用该用户");
      await refreshUsers();
    } catch (err) {
      toast(err.message || "状态更新失败", true);
    }
  };

  window.openDeleteUserModal = async function openDeleteUserModal(userId) {
    try {
      const preview = await api(`/api/admin/users/${enc(userId)}/delete-preview`);
      S.userDeleteModal = { ...preview, confirmed: !preview.requiresConfirm, error: "" };
      render();
    } catch (err) {
      toast(err.message || "读取用户信息失败", true);
    }
  };

  window.closeDeleteUserModal = function closeDeleteUserModal() {
    S.userDeleteModal = null;
    render();
  };

  window.confirmDeleteUser = async function confirmDeleteUser() {
    const m = S.userDeleteModal;
    if (!m) return;
    if (m.requiresConfirm && !$("udConfirmCheck")?.checked) {
      S.userDeleteModal.error = "请先勾选确认删除该用户的全部文件与目录";
      render();
      return;
    }
    try {
      await api(`/api/admin/users/${enc(m.id)}?confirm=1`, { method: "DELETE", body: JSON.stringify({ confirmDeleteData: true }) });
      S.userDeleteModal = null;
      toast(`已删除用户「${m.username}」及其数据`);
      await refreshUsers();
    } catch (err) {
      S.userDeleteModal.error = err.message || "删除失败";
      render();
    }
  };

  function userModalHtml() {
    const m = S.userModal;
    if (!m) return "";
    const title = m.mode === "create" ? "新建普通用户" : `编辑用户：${m.username}`;
    return `<div class="modal-backdrop" onclick="if(event.target===this)closeUserModal()"><form class="modal" id="userFormModal">${modalHeader(title, "closeUserModal()")}${m.error ? `<div class="modal-err" role="alert">${esc(m.error)}</div>` : ""}<label><span>用户名称</span><input id="umUsername" value="${esc(m.username)}" minlength="2" maxlength="48" placeholder="例如 AI-188" required></label><label><span>备注（可选）</span><input id="umNote" value="${esc(m.note)}" maxlength="200" placeholder="例如 188 开发机源码归档"></label><label><span>空间限制（留空为不限）</span><span class="field-row"><input id="umQuotaVal" type="number" min="0" step="any" placeholder="不限" value="${esc(m.quotaVal)}"><select id="umQuotaUnit"><option value="GB" ${m.quotaUnit === "GB" ? "selected" : ""}>GB</option><option value="MB" ${m.quotaUnit === "MB" ? "selected" : ""}>MB</option></select></span></label><label><span>有效期截止日期（留空为永久）</span><input id="umExpiresDate" type="date" value="${esc(m.expiresDate)}"></label>${m.role !== "admin" ? `<label class="check-row"><input id="umEnabled" type="checkbox" ${!m.disabled ? "checked" : ""}><span>启用该用户（允许密钥登录与 API 上传）</span></label>` : `<input id="umEnabled" type="checkbox" checked hidden>`}<div class="modal-actions"><button type="button" class="secondary" onclick="closeUserModal()">取消</button><button type="submit" class="primary">${m.mode === "create" ? "创建并生成密钥" : "保存修改"}</button></div></form></div>`;
  }

  function keyRevealModalHtml() {
    const m = S.keyRevealModal;
    if (!m) return "";
    return `<div class="modal-backdrop" onclick="if(event.target===this)closeKeyRevealModal()"><div class="modal" id="keyRevealModal">${modalHeader(m.title, "closeKeyRevealModal()")}<p>用户：<b>${esc(m.user.username)}</b>（角色：普通用户）</p><div class="key-warn">访问密钥已使用服务器主密钥加密保存，后续可随时在「用户管理」中查看或复制。完整配置包含敏感凭据，请妥善保管；「AI 使用说明」默认不含完整密钥。</div><div class="key-box" id="revealedApiKey">${esc(m.apiKey)}</div><div class="key-btn-grid"><button type="button" class="primary" onclick="copyPlainText(S.keyRevealModal.apiKey,'已复制完整访问密钥')">${svgIcon("copy")}<span>复制密钥</span></button><button type="button" class="secondary" onclick="copyModalFullConfig()">${svgIcon("fileCode")}<span>复制完整配置（含密钥）</span></button><button type="button" class="secondary" onclick="downloadKeyConfig()">${svgIcon("download")}<span>下载凭据配置</span></button><button type="button" class="secondary" onclick="copyAiPromptForUser('${esc(m.user.id)}')">${svgIcon("terminal")}<span>复制 AI 使用说明</span></button></div><div class="modal-actions"><button type="button" class="secondary" onclick="closeKeyRevealModal()">关闭</button></div></div></div>`;
  }

  function resetKeyModalHtml() {
    const m = S.resetKeyModal;
    if (!m) return "";
    return `<div class="modal-backdrop" onclick="if(event.target===this)closeResetKeyModal()"><div class="modal" id="resetKeyModal">${modalHeader(`重置访问密钥：${m.username}`, "closeResetKeyModal()")}${m.error ? `<div class="modal-err" role="alert">${esc(m.error)}</div>` : ""}<div class="delete-summary"><div>确认重置普通用户「<b>${esc(m.username)}</b>」的访问密钥？</div><div>• 旧密钥与该用户当前登录会话将立即失效，进行中的分片上传会被取消。</div><div>• 该用户已有的文件、目录、公开分享链接与流量限额均保持不变。</div></div><div class="modal-actions"><button type="button" class="secondary" onclick="closeResetKeyModal()">取消</button><button type="button" class="primary danger-primary" ${m.busy ? "disabled" : ""} onclick="confirmResetUserKey()">${m.busy ? "重置中..." : "确认重置密钥"}</button></div></div></div>`;
  }

  function userDeleteModalHtml() {
    const m = S.userDeleteModal;
    if (!m) return "";
    return `<div class="modal-backdrop" onclick="if(event.target===this)closeDeleteUserModal()"><div class="modal" id="userDeleteModal">${modalHeader(`删除用户：${m.username}`, "closeDeleteUserModal()")}${m.error ? `<div class="modal-err" role="alert">${esc(m.error)}</div>` : ""}<div class="delete-summary"><div>目标用户：<b>${esc(m.username)}</b></div><div>文件数量：<b>${m.fileCount}</b> 个 · 文件夹数量：<b>${m.folderCount}</b> 个</div><div>已用空间：<b>${fmtSize(m.usedBytes)}</b> · 进行中上传：<b>${m.activeUploads}</b> 个</div><div>删除后将立即清空该用户的密钥、登录会话、目录、文件与磁盘实体，且不可恢复。</div></div>${m.requiresConfirm ? `<label class="check-row"><input id="udConfirmCheck" type="checkbox"><span>我已确认彻底删除该用户及其全部数据</span></label>` : ""}<div class="modal-actions"><button type="button" class="secondary" onclick="closeDeleteUserModal()">取消</button><button type="button" class="primary danger-primary" onclick="confirmDeleteUser()">确认删除</button></div></div></div>`;
  }

  function userKeyStripHtml(u, compact = false) {
    if (u.role === "admin" || !u.hasApiKey) return "";
    const id = esc(u.id);
    if (u.canViewKey) {
      const revealed = _revealedKeys.get(u.id);
      const masked = `${u.apiKeyPrefix || "dxwp_sk_"}••••••••`;
      return `<div class="user-key-strip" data-key-strip="${id}">
        <code class="user-key-code ${revealed ? "revealed" : ""}" data-key-display="${id}">${esc(revealed || masked)}</code>
        <button type="button" class="key-mini-btn" onclick="toggleRevealUserKey('${id}')" title="${revealed ? "隐藏密钥" : "查看密钥"}" aria-label="${revealed ? "隐藏密钥" : "查看密钥"}">${svgIcon(revealed ? "eyeOff" : "eye")}<span>${revealed ? "隐藏" : "查看"}</span></button>
        ${compact ? "" : `<button type="button" class="key-mini-btn blue" onclick="copyUserApiKey('${id}')" title="直接复制当前完整密钥">${svgIcon("copy")}<span>复制密钥</span></button><button type="button" class="key-mini-btn amber" onclick="copyUserFullConfig('${id}')" title="复制完整配置（含敏感密钥，可直接写入 config.env）">${svgIcon("fileCode")}<span>复制配置</span></button>`}
      </div>`;
    }
    if (u.keyDecryptState === "legacy_unencrypted") {
      return `<div class="user-key-strip"><span class="key-legacy-tag" title="该历史密钥仅存校验摘要，可继续登录和 API 使用；如需随时查看请补录原密钥或重置密钥">历史摘要密钥（暂不可查看，可补录或重置）</span></div>`;
    }
    if (u.keyDecryptState === "master_key_missing" || u.keyDecryptState === "master_key_mismatch") {
      return `<div class="user-key-strip"><span class="key-warn-tag" title="普通 API 摘要认证仍正常可用，但查看功能需先恢复正确的服务器加密主密钥">主密钥缺失/不匹配（查看不可用）</span></div>`;
    }
    return "";
  }

  function userRowHtml(u) {
    const isAdminRow = u.role === "admin";
    const id = esc(u.id);
    const quotaText = u.quotaBytes == null ? "不限" : fmtSize(u.quotaBytes);
    const expText = u.expiresAt ? fmtDate(u.expiresAt).slice(0, 10) : "永久";
    const lastText = u.lastUsedAt ? fmtDate(u.lastUsedAt) : "尚未使用";
    return `<tr data-user-id="${id}">
      <td><div class="user-cell-name"><div><b>${esc(u.username)}</b><span class="role-tag ${isAdminRow ? "" : "user"}">${isAdminRow ? "管理员" : "普通用户"}</span></div><small title="${esc(u.note)}">${esc(u.note || (isAdminRow ? "系统管理员" : "普通用户"))}</small>${userKeyStripHtml(u, false)}</div></td>
      <td>${u.fileCount}</td>
      <td><b>${fmtSize(u.usedBytes)}</b> / ${quotaText}</td>
      <td><div class="user-cell-name"><small>创建：${fmtDate(u.createdAt)}</small><small>最近：${lastText}</small></div></td>
      <td>${expText}</td>
      <td>${statusBadgeHtml(u.status)}</td>
      <td><div class="user-actions">
        ${!isAdminRow ? `<button type="button" class="act-btn blue" onclick="enterManagedUser('${id}','drive')" title="进入该用户网盘">${svgIcon("drive")}<span>网盘</span></button><button type="button" class="act-btn blue" onclick="enterManagedUser('${id}','imageHost')" title="进入该用户图床">${svgIcon("image")}<span>图床</span></button><span class="act-sep"></span><button type="button" class="act-btn blue" onclick="copyAiPromptForUser('${id}')" title="复制 AI 使用说明（不含完整密钥）">${svgIcon("terminal")}<span>AI说明</span></button><span class="act-sep"></span><button type="button" class="act-btn icon-only" onclick="openEditUserModal('${id}')" title="编辑用户" aria-label="编辑用户">${svgIcon("rename")}</button><button type="button" class="act-btn icon-only" onclick="openResetKeyModal('${id}')" title="重置密钥（需二次确认）" aria-label="重置密钥">${svgIcon("key")}</button><button type="button" class="act-btn" onclick="toggleUserDisabled('${id}',${u.disabled ? "false" : "true"})" title="${u.disabled ? "启用用户" : "禁用用户"}">${u.disabled ? "启用" : "禁用"}</button><span class="act-sep"></span><button type="button" class="act-btn icon-only danger" onclick="openDeleteUserModal('${id}')" title="删除用户" aria-label="删除用户">${svgIcon("delete")}</button>` : `<button type="button" class="act-btn" onclick="goDrive()">进入我的网盘</button>`}
      </div></td>
    </tr>`;
  }

  function fmtShortDate(v) {
    const d = new Date(v * 1000);
    const pad = (n) => String(n).padStart(2, "0");
    return `${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
  }

  function userCardHtml(u) {
    const isAdminRow = u.role === "admin";
    const id = esc(u.id);
    const quotaText = u.quotaBytes == null ? "不限" : fmtSize(u.quotaBytes);
    const expText = u.expiresAt ? fmtDate(u.expiresAt).slice(0, 10) : "永久";
    return `<article class="user-card" data-user-id="${id}">
      <div class="user-card-head">
        <div><b>${esc(u.username)}</b><span class="role-tag ${isAdminRow ? "" : "user"}">${isAdminRow ? "管理员" : "普通用户"}</span><div style="font-size:12px;color:var(--muted);margin-top:2px">${esc(u.note || (u.apiKeyPrefix ? `${u.apiKeyPrefix}...` : ""))}</div></div>
        ${statusBadgeHtml(u.status)}
      </div>
      ${userKeyStripHtml(u, true)}
      <div class="user-card-meta">
        <span>文件：${u.fileCount} 个</span>
        <span>空间：${fmtSize(u.usedBytes)} / ${quotaText}</span>
        <span>有效期：${expText}</span>
        <span>最近：${u.lastUsedAt ? fmtShortDate(u.lastUsedAt) : "未使用"}</span>
      </div>
      ${!isAdminRow ? `<div class="user-card-actions">
        <button type="button" class="blue" onclick="enterManagedUser('${id}','drive')">进入网盘</button>
        ${u.canViewKey ? `<button type="button" class="blue" onclick="copyUserApiKey('${id}')">复制密钥</button><button type="button" onclick="copyUserFullConfig('${id}')" title="包含敏感密钥">复制配置(含密钥)</button>` : ""}
        <button type="button" class="blue" onclick="copyAiPromptForUser('${id}')">复制 AI 说明</button>
        <button type="button" onclick="openEditUserModal('${id}')">编辑</button>
        <button type="button" onclick="openResetKeyModal('${id}')">重置密钥</button>
        <button type="button" onclick="toggleUserDisabled('${id}',${u.disabled ? "false" : "true"})">${u.disabled ? "启用" : "禁用"}</button>
        <button type="button" class="danger" onclick="openDeleteUserModal('${id}')">删除</button>
      </div>` : ""}
    </article>`;
  }

  function usersView() {
    app.className = "";
    const disk = S.adminDisk;
    const diskPill = disk
      ? `<span class="disk-pill">服务器可上传余量：${fmtSize(disk.diskAvailableForUploadBytes)}（已安全预留 ${fmtSize(disk.diskSafetyReserveBytes)}）</span>`
      : "";
    app.innerHTML = `<main class="shell"><aside><div class="brand">${brandMarkHtml()}<span><b>${esc(S.siteName)}</b><small>${esc(S.username)}</small></span></div>${navHtml("users")}${quotaWidgetHtml()}<button type="button" class="secondary logout" onclick="logout()">${svgIcon("logOut")}<span>退出登录</span></button></aside><section class="work"><header><div><h1>用户管理</h1><p class="muted">共 ${S.adminUsers.length} 个账户 · 仅管理员可见</p></div><div class="head-actions"><button type="button" class="icon" onclick="refreshUsers()" title="刷新" aria-label="刷新">${svgIcon("refresh")}</button><button type="button" class="primary" onclick="openCreateUserModal()">${svgIcon("userPlus")}<span>新建用户</span></button></div></header>${S.error ? `<div class="alert"><span>${esc(S.error)}</span></div>` : ""}<section class="users-toolbar"><button type="button" class="primary mobile-create-user" onclick="openCreateUserModal()">${svgIcon("userPlus")}<span>新建用户</span></button><input id="userSearchInput" class="search" placeholder="搜索用户名、备注或密钥前缀..." value="${esc(S.adminSearch)}">${diskPill}</section><div class="users-table-wrap"><table class="users-table"><thead><tr><th>用户与备注</th><th>文件数</th><th>已用 / 配额</th><th>创建与最近使用</th><th>有效期</th><th>状态</th><th>操作</th></tr></thead><tbody>${S.adminUsers.map(userRowHtml).join("")}</tbody></table></div><div class="users-cards">${S.adminUsers.map(userCardHtml).join("")}</div></section>${userModalHtml()}${keyRevealModalHtml()}${resetKeyModalHtml()}${userDeleteModalHtml()}<div class="toast" id="appToast" ${S.toast ? "" : "hidden"}>${esc(S.toast)}</div></main>`;
    app.insertAdjacentHTML("afterbegin", drawerHtml("users"));
    document.querySelector(".work>header").insertAdjacentHTML("afterend", mobileHeader("用户管理", `共 ${S.adminUsers.length} 个账户`, "refreshUsers()", "users"));

    const searchEl = $("userSearchInput");
    if (searchEl) {
      let timer = null;
      searchEl.oninput = (e) => {
        S.adminSearch = e.target.value;
        clearTimeout(timer);
        timer = setTimeout(() => refreshUsers(), 200);
      };
    }
    const form = $("userFormModal");
    if (form) form.onsubmit = submitUserModal;
  }

  // === BROWSER RESUMABLE CHUNKED UPLOAD ENGINE ===
  const _origEnqueueFiles = window.enqueueFiles;
  window.enqueueFiles = function enqueueFiles(files, kind) {
    const targetFolderId = kind === "imageHost" ? S.imageFolder : S.folder;
    const targetUserId = S.managingUser && S.role === "admin" ? S.managingUser.id : null;
    const batch = { policy: null };
    [...files].forEach((file) => {
      const t = {
        id: crypto.randomUUID(),
        name: file.name,
        size: file.size,
        folderId: targetFolderId,
        targetFolderId,
        targetUserId,
        kind: kind || "drive",
        status: "queued",
        progress: 0,
        message: "",
        file,
        batch,
        resumable: kind !== "imageHost" && file.size >= getChunkThreshold(),
        uploadId: null,
        offset: 0,
        paused: false,
        cancelled: false,
        speedBps: 0,
        etaSec: 0,
      };
      S.uploads.push(t);
      S.uploadQueue.push(t);
    });
    updateUploadDom();
    processNext();
  };

  window.pauseUploadTask = function pauseUploadTask(taskId) {
    const t = S.uploads.find((x) => x.id === taskId);
    if (!t || !t.resumable || t.status !== "uploading") return;
    t.paused = true;
    if (t._abort) t._abort.abort();
    t.status = "paused";
    t.message = "已暂停";
    updateUploadDom();
  };

  window.resumeUploadTask = function resumeUploadTask(taskId) {
    const t = S.uploads.find((x) => x.id === taskId);
    if (!t || !t.resumable || t.status !== "paused") return;
    t.paused = false;
    t.status = "queued";
    t.message = "";
    S.uploadQueue.push(t);
    updateUploadDom();
    processNext();
  };

  window.cancelUploadTask = async function cancelUploadTask(taskId) {
    const t = S.uploads.find((x) => x.id === taskId);
    if (!t) return;
    t.cancelled = true;
    t.paused = false;
    if (t._abort) t._abort.abort();
    if (t._xhr) t._xhr.abort();
    if (t.uploadId) {
      try {
        const hdrs = {};
        if (t.targetUserId) hdrs["X-Target-User"] = t.targetUserId;
        await api(`/api/drive/uploads/${enc(t.uploadId)}`, { method: "DELETE", headers: hdrs });
      } catch {}
      removeResumableEntry(t.uploadId);
    }
    t.status = "cancelled";
    t.message = "已取消";
    delete t.file;
    updateUploadDom();
  };

  async function runChunkedUpload(t) {
    const hdrs = {};
    if (t.targetUserId) hdrs["X-Target-User"] = t.targetUserId;
    const chunkSize = getChunkSize();

    // 1. Create or resume server upload session
    if (!t.uploadId) {
      const fp = `${t.name}|${t.size}|${t.file.lastModified}|${t.folderId}`;
      let policy = t.batch?.policy || "cancel";
      let res;
      try {
        res = await api("/api/drive/uploads", {
          method: "POST",
          headers: hdrs,
          body: JSON.stringify({
            name: t.name,
            folderId: t.folderId,
            totalSize: t.size,
            chunkSize,
            conflictPolicy: policy,
            contentType: t.file.type || "application/octet-stream",
            fingerprint: fp,
          }),
        });
      } catch (err) {
        if (err.status === 409) {
          const decision = await askUploadConflict(t.name, t.kind);
          if (decision.applyBatch && t.batch) t.batch.policy = decision.choice;
          if (decision.choice === "cancel") {
            t.status = "cancelled";
            t.message = "同名已取消";
            updateUploadDom();
            return;
          }
          if (decision.choice === "skip") {
            t.status = "skipped";
            t.message = "同名已跳过";
            updateUploadDom();
            return;
          }
          policy = "rename";
          res = await api("/api/drive/uploads", {
            method: "POST",
            headers: hdrs,
            body: JSON.stringify({
              name: t.name,
              folderId: t.folderId,
              totalSize: t.size,
              chunkSize,
              conflictPolicy: "rename",
              contentType: t.file.type || "application/octet-stream",
              fingerprint: fp,
            }),
          });
        } else {
          throw err;
        }
      }
      t.uploadId = res.upload.uploadId;
      t.offset = res.upload.offset || 0;
      t.chunkSize = res.upload.chunkSize || chunkSize;
      saveResumableEntry({
        uploadId: t.uploadId,
        name: t.name,
        totalSize: t.size,
        folderId: t.folderId,
        targetUserId: t.targetUserId,
        offset: t.offset,
      });
    } else {
      const cur = await api(`/api/drive/uploads/${enc(t.uploadId)}`, { headers: hdrs });
      t.offset = cur.upload.offset || 0;
      t.chunkSize = cur.upload.chunkSize || chunkSize;
    }

    const startTime = Date.now();
    let sentThisRun = 0;
    let retries = 0;

    while (t.offset < t.size) {
      if (t.cancelled) return;
      if (t.paused) {
        t.status = "paused";
        updateUploadDom();
        return;
      }
      const len = Math.min(t.chunkSize || chunkSize, t.size - t.offset);
      const slice = t.file.slice(t.offset, t.offset + len);
      const ctrl = new AbortController();
      t._abort = ctrl;
      try {
        const patchHdrs = {
          "Content-Type": "application/offset+octet-stream",
          "Upload-Offset": String(t.offset),
          "X-CSRF-Token": getCsrfToken(),
          ...hdrs,
        };
        const r = await fetch(`/api/drive/uploads/${enc(t.uploadId)}`, {
          method: "PATCH",
          headers: patchHdrs,
          body: slice,
          signal: ctrl.signal,
        });
        if (!r.ok) {
          const txt = await r.text();
          if (r.status === 409) {
            const srvOff = Number(r.headers.get("Upload-Offset"));
            if (Number.isFinite(srvOff)) {
              t.offset = srvOff;
              continue;
            }
          }
          const err = new Error(parseErr(txt));
          err.status = r.status;
          throw err;
        }
        const data = await r.json();
        t.offset = data.upload.offset;
        sentThisRun += len;
        retries = 0;
        const elapsed = Math.max(0.05, (Date.now() - startTime) / 1000);
        t.speedBps = Math.round(sentThisRun / elapsed);
        t.etaSec = t.speedBps > 0 ? Math.ceil((t.size - t.offset) / t.speedBps) : 0;
        t.progress = t.size > 0 ? Math.min(99, Math.round((t.offset / t.size) * 100)) : 99;
        saveResumableEntry({
          uploadId: t.uploadId,
          name: t.name,
          totalSize: t.size,
          folderId: t.folderId,
          targetUserId: t.targetUserId,
          offset: t.offset,
        });
        updateUploadDom();
      } catch (err) {
        if (err.name === "AbortError") {
          if (t.cancelled) return;
          if (t.paused) {
            t.status = "paused";
            updateUploadDom();
            return;
          }
        }
        if (retries < 3 && (!err.status || err.status >= 500 || err.status === 429)) {
          retries++;
          await new Promise((r) => setTimeout(r, 1000 * retries));
          continue;
        }
        throw err;
      } finally {
        t._abort = null;
      }
    }

    // Complete & commit
    const done = await api(`/api/drive/uploads/${enc(t.uploadId)}/complete`, {
      method: "POST",
      headers: hdrs,
      body: JSON.stringify({ conflictPolicy: t.batch?.policy || "rename" }),
    });
    removeResumableEntry(t.uploadId);
    if (done.name) t.name = done.name;
    t.progress = 100;
    t.status = "done";
    updateUploadDom();
    toast("大文件分片上传完成");
    await refreshUploadedTarget(t);
    delete t.file;
  }

  const _origUploadTask = window.uploadTask;
  window.uploadTask = async function uploadTask(t) {
    if (!t.resumable) return _origUploadTask(t);
    t.status = "uploading";
    updateUploadDom();
    try {
      await runChunkedUpload(t);
    } catch (e) {
      if (t.cancelled || t.paused) return;
      t.status = "failed";
      t.message = e.message || "分片上传失败";
      updateUploadDom();
      toast(`上传失败：${t.message}`, true);
    }
  };

  window.taskHtml = function taskHtml(t) {
    const status =
      t.status === "failed"
        ? esc(t.message || "上传失败")
        : t.status === "skipped"
        ? "同名已跳过"
        : t.status === "cancelled"
        ? "已取消"
        : t.status === "paused"
        ? `已暂停 ${t.progress}%`
        : t.status === "queued"
        ? "排队中"
        : t.status === "done"
        ? "上传完成"
        : `上传中 ${t.progress}%`;
    const ctrls =
      t.resumable && (t.status === "uploading" || t.status === "paused")
        ? `<span class="task-controls">${
            t.status === "uploading"
              ? `<button type="button" class="task-ctrl-btn" onclick="pauseUploadTask('${esc(t.id)}')">暂停</button>`
              : `<button type="button" class="task-ctrl-btn" onclick="resumeUploadTask('${esc(t.id)}')">继续</button>`
          }<button type="button" class="task-ctrl-btn danger" onclick="cancelUploadTask('${esc(t.id)}')">取消</button></span>`
        : "";
    const meta =
      t.resumable && (t.status === "uploading" || t.status === "paused")
        ? `<div class="task-meta"><span>${fmtSize(t.offset || 0)} / ${fmtSize(t.size || 0)}</span><span>${t.status === "uploading" && t.speedBps ? `${fmtSize(t.speedBps)}/s · 预计剩余 ${t.etaSec}s` : "已保留断点"}</span></div>`
        : "";
    return `<article class="task" data-upload-id="${esc(t.uploadId || "")}"><div class="task-head"><span class="task-name">${svgIcon(t.status === "done" ? "check" : t.status === "failed" ? "x" : "uploadCloud")}<b title="${esc(t.name)}">${esc(t.name)}</b></span><div class="task-tail"><span class="task-status ${t.status}">${status}</span>${ctrls}</div></div>${t.status === "uploading" || t.status === "paused" ? `<div class="bar"><i style="width:${t.progress}%"></i></div>${meta}` : ""}</article>`;
  };

  // Recovery banner after page refresh for unfinished resumable uploads
  function renderResumeBanners() {
    const container = $("driveUploads");
    if (!container) return;
    const activeIds = new Set(S.uploads.map((x) => x.uploadId).filter(Boolean));
    const saved = loadSavedResumable().filter((x) => !activeIds.has(x.uploadId));
    document.querySelectorAll(".resume-banner").forEach((n) => n.remove());
    if (!saved.length) return;
    saved.forEach((entry) => {
      const pct = entry.totalSize > 0 ? Math.round(((entry.offset || 0) / entry.totalSize) * 100) : 0;
      const html = `<div class="resume-banner" data-resume-id="${esc(entry.uploadId)}"><div><b>检测到未完成的分片上传：</b>${esc(entry.name)}（已上传 ${pct}%，${fmtSize(entry.offset || 0)} / ${fmtSize(entry.totalSize)}）。受浏览器安全限制，请重新选择原文件校验后继续上传。</div><div class="resume-banner-actions"><label class="secondary" style="margin:0;height:32px;padding:0 10px;display:inline-flex;align-items:center;cursor:pointer;font-size:12px">选择原文件继续<input type="file" hidden onchange="attachResumeFile('${esc(entry.uploadId)}', this.files[0])"></label><button type="button" class="secondary" style="height:32px;font-size:12px" onclick="discardSavedResume('${esc(entry.uploadId)}')">放弃并释放空间</button></div></div>`;
      container.insertAdjacentHTML("beforebegin", html);
    });
  }

  window.attachResumeFile = function attachResumeFile(uploadId, file) {
    if (!file) return;
    const saved = loadSavedResumable().find((x) => x.uploadId === uploadId);
    if (!saved) return;
    if (file.name !== saved.name || file.size !== saved.totalSize) {
      toast(`文件不匹配：请选择原文件「${saved.name}」（${fmtSize(saved.totalSize)}）`, true);
      return;
    }
    const t = {
      id: crypto.randomUUID(),
      name: file.name,
      size: file.size,
      folderId: saved.folderId,
      targetFolderId: saved.folderId,
      targetUserId: saved.targetUserId || null,
      kind: "drive",
      status: "queued",
      progress: saved.totalSize > 0 ? Math.round(((saved.offset || 0) / saved.totalSize) * 100) : 0,
      message: "",
      file,
      batch: { policy: "rename" },
      resumable: true,
      uploadId: saved.uploadId,
      offset: saved.offset || 0,
      paused: false,
      cancelled: false,
      speedBps: 0,
      etaSec: 0,
    };
    S.uploads.unshift(t);
    S.uploadQueue.push(t);
    renderResumeBanners();
    updateUploadDom();
    processNext();
  };

  window.discardSavedResume = async function discardSavedResume(uploadId) {
    try {
      await api(`/api/drive/uploads/${enc(uploadId)}`, { method: "DELETE" });
    } catch {}
    removeResumableEntry(uploadId);
    renderResumeBanners();
    toast("已取消未完成上传并释放预留空间");
  };

  // Guard refreshUploadedTarget against cross-user switches & refresh quota bar
  const _origRefreshUploadedTarget = window.refreshUploadedTarget;
  window.refreshUploadedTarget = async function refreshUploadedTarget(t) {
    const curTarget = S.managingUser && S.role === "admin" ? S.managingUser.id : null;
    if ((t.targetUserId || null) !== curTarget) return;
    await _origRefreshUploadedTarget(t);
    const aside = document.querySelector("aside");
    const oldQ = aside?.querySelector(".quota-box");
    if (oldQ) oldQ.outerHTML = quotaWidgetHtml();
  };

  // Start application after all v2.1 overrides are registered!
  window.init();
})();
