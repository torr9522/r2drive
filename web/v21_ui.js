/* dx-wp v2.1.0 Multi-User, Unified Key Manager, History API Router, Multi-Tab Isolation, Local Refresh & Resumable Uploads */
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
    adminMasterKeyStatus: "ok",
    adminSearch: "",
    storageSettings: null,
    storageForm: null,
    userModal: null,
    keyManagerModal: null,
    userDeleteModal: null,
    resumableSaved: [],
    sortParam: "",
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
    fileCode: '<path d="M14.5 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V7.5L14.5 2z"/><polyline points="14 2 14 8 20 8"/><path d="m10 13-2 2 2 2"/><path d="m14 17 2-2-2-2"/>',
    eyeOff: '<path d="M9.88 9.88a3 3 0 1 0 4.24 4.24"/><path d="M10.73 5.08A10.43 10.43 0 0 1 12 5c7 0 10 7 10 7a13.16 13.16 0 0 1-1.67 2.68"/><path d="M6.61 6.61A13.526 13.526 0 0 0 2 12s3 7 10 7a9.74 9.74 0 0 0 5.39-1.61"/><line x1="2" x2="22" y1="2" y2="22"/>',
    moreHorizontal: '<circle cx="12" cy="12" r="1.5"/><circle cx="19" cy="12" r="1.5"/><circle cx="5" cy="12" r="1.5"/>',
    hardDrive: '<line x1="22" x2="2" y1="12" y2="12"/><path d="M5.45 5.11 2 12v6a2 2 0 0 0 2 2h16a2 2 0 0 0 2-2v-6l-3.45-6.89A2 2 0 0 0 16.76 4H7.24a2 2 0 0 0-1.79 1.11z"/><line x1="6" x2="6.01" y1="16" y2="16"/><line x1="10" x2="10.01" y1="16" y2="16"/>',
  });

  // Key Manager request sequence & abort guard (prevents cross-user key bleed on rapid switching)
  let _kmSeq = 0;
  let _kmController = null;
  function clearKeyManagerState() {
    _kmSeq++;
    if (_kmController) {
      try {
        _kmController.abort();
      } catch {}
      _kmController = null;
    }
    if (S.keyManagerModal) {
      S.keyManagerModal.apiKey = "";
      S.keyManagerModal = null;
    }
  }

  // Per-tab navigation coordination, stale-response cancellation & refresh guards
  let _navSeq = 0;
  let _navController = null;
  let _refreshBusy = false;
  let _lastOwnDriveFolder = "root";
  let _lastOwnImageFolder = "root";
  let _searchUrlTimer = null;
  let _scrollSaveTimer = null;
  let _imageViewPinnedInTab = false;

  const RESUME_STORAGE_KEY = "dxwp_resumable_uploads_v1";
  const SCROLL_KEY_PREFIX = "dxwp_scroll_v1:";
  const LAST_UID_KEY = "dxwp_last_uid_v1";
  const FORBIDDEN_QUERY_PARAMS = new Set(["key", "apikey", "api_key", "token", "password", "pass", "cookie", "secret", "auth", "authorization"]);
  const DEFAULT_CHUNK_THRESHOLD = 8 * 1024 * 1024; // 8 MiB
  const DEFAULT_CHUNK_SIZE = 4 * 1024 * 1024; // 4 MiB

  function getChunkThreshold() {
    return typeof window.__DXWP_CHUNK_THRESHOLD__ === "number" ? window.__DXWP_CHUNK_THRESHOLD__ : DEFAULT_CHUNK_THRESHOLD;
  }
  function getChunkSize() {
    return typeof window.__DXWP_CHUNK_SIZE__ === "number" ? window.__DXWP_CHUNK_SIZE__ : DEFAULT_CHUNK_SIZE;
  }
  function currentTargetUserId() {
    return S.managingUser && S.role === "admin" ? S.managingUser.id : null;
  }

  // === PER-TAB SCROLL PERSISTENCE (sessionStorage is strictly tab-isolated!) ===
  function currentRouteKey() {
    return SCROLL_KEY_PREFIX + location.pathname + location.search;
  }
  function saveCurrentTabScroll() {
    if (S.view !== "drive" && S.view !== "imageHost" && S.view !== "users" && S.view !== "storageSettings") return;
    try {
      const top = Math.max(0, Math.round(imageScrollTop() || 0));
      sessionStorage.setItem(currentRouteKey(), String(top));
    } catch {}
  }
  function readSavedTabScroll() {
    try {
      const raw = sessionStorage.getItem(currentRouteKey());
      const n = raw != null ? Number(raw) : 0;
      return Number.isFinite(n) && n > 0 ? n : 0;
    } catch {
      return 0;
    }
  }
  function clearTabSessionState() {
    try {
      sessionStorage.removeItem(LAST_UID_KEY);
      sessionStorage.removeItem(RESUME_STORAGE_KEY);
      const rm = [];
      for (let i = 0; i < sessionStorage.length; i++) {
        const k = sessionStorage.key(i);
        if (k && k.startsWith(SCROLL_KEY_PREFIX)) rm.push(k);
      }
      rm.forEach((k) => sessionStorage.removeItem(k));
    } catch {}
  }
  window.addEventListener("beforeunload", saveCurrentTabScroll);
  window.addEventListener(
    "scroll",
    () => {
      clearTimeout(_scrollSaveTimer);
      _scrollSaveTimer = setTimeout(saveCurrentTabScroll, 150);
    },
    true
  );

  // === RESUMABLE UPLOAD SESSION STORAGE (TAB-SCOPED) ===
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

  // === URL ROUTER (HISTORY API, ZERO SECRETS, TAB-INDEPENDENT) ===
  function safeDecode(seg) {
    try {
      return decodeURIComponent(seg);
    } catch {
      return seg;
    }
  }
  function parseLocation(loc = location) {
    const rawParams = new URLSearchParams(loc.search || "");
    let hadForbidden = false;
    const cleanParams = new URLSearchParams();
    for (const [k, v] of rawParams.entries()) {
      if (FORBIDDEN_QUERY_PARAMS.has(k.toLowerCase())) {
        hadForbidden = true;
        continue;
      }
      cleanParams.set(k, v);
    }
    const q = (cleanParams.get("q") || "").slice(0, 200);
    const viewParam = cleanParams.get("view");
    const sortParam = (cleanParams.get("sort") || "").slice(0, 40);
    const p = (loc.pathname || "/").replace(/\/+$/, "") || "/";

    let parsed = { view: "drive", targetUserId: null, folderId: "root", isDefaultRoot: p === "/", q, viewMode: null, sortParam, hadForbidden };
    let m;
    if (p === "/settings/storage") {
      parsed = { ...parsed, view: "storageSettings", targetUserId: null, folderId: "root", isDefaultRoot: false };
    } else if (p === "/users") {
      parsed = { ...parsed, view: "users", targetUserId: null, folderId: "root", isDefaultRoot: false };
    } else if ((m = p.match(/^\/users\/([^/]+)\/drive\/folders\/([^/]+)$/))) {
      parsed = { ...parsed, view: "drive", targetUserId: safeDecode(m[1]), folderId: safeDecode(m[2]) || "root", isDefaultRoot: false };
    } else if ((m = p.match(/^\/users\/([^/]+)\/drive$/))) {
      parsed = { ...parsed, view: "drive", targetUserId: safeDecode(m[1]), folderId: "root", isDefaultRoot: false };
    } else if ((m = p.match(/^\/users\/([^/]+)\/images\/folders\/([^/]+)$/))) {
      parsed = { ...parsed, view: "imageHost", targetUserId: safeDecode(m[1]), folderId: safeDecode(m[2]) || "root", isDefaultRoot: false };
    } else if ((m = p.match(/^\/users\/([^/]+)\/images$/))) {
      parsed = { ...parsed, view: "imageHost", targetUserId: safeDecode(m[1]), folderId: "root", isDefaultRoot: false };
    } else if ((m = p.match(/^\/users\/([^/]+)$/))) {
      parsed = { ...parsed, view: "drive", targetUserId: safeDecode(m[1]), folderId: "root", isDefaultRoot: false };
    } else if ((m = p.match(/^\/drive\/folders\/([^/]+)$/))) {
      parsed = { ...parsed, view: "drive", targetUserId: null, folderId: safeDecode(m[1]) || "root", isDefaultRoot: false };
    } else if (p === "/drive") {
      parsed = { ...parsed, view: "drive", targetUserId: null, folderId: "root", isDefaultRoot: false };
    } else if ((m = p.match(/^\/images\/folders\/([^/]+)$/))) {
      parsed = { ...parsed, view: "imageHost", targetUserId: null, folderId: safeDecode(m[1]) || "root", isDefaultRoot: false };
    } else if (p === "/images") {
      parsed = { ...parsed, view: "imageHost", targetUserId: null, folderId: "root", isDefaultRoot: false };
    }
    if (viewParam === "list" || viewParam === "grid") {
      parsed.viewMode = viewParam;
    }
    return parsed;
  }

  function buildCurrentUrl() {
    let basePath = "/drive";
    const tid = currentTargetUserId();
    if (S.view === "storageSettings") {
      return "/settings/storage";
    } else if (S.view === "users") {
      basePath = "/users";
    } else if (S.view === "imageHost") {
      const f = S.imageFolder && S.imageFolder !== "root" ? `/folders/${enc(S.imageFolder)}` : "";
      basePath = tid ? `/users/${enc(tid)}/images${f}` : `/images${f}`;
    } else {
      const f = S.folder && S.folder !== "root" ? `/folders/${enc(S.folder)}` : "";
      basePath = tid ? `/users/${enc(tid)}/drive${f}` : `/drive${f}`;
    }
    const params = new URLSearchParams();
    const qVal = S.view === "users" ? S.adminSearch : S.search;
    if (qVal && qVal.trim()) params.set("q", qVal);
    if (S.view === "imageHost" && (_imageViewPinnedInTab || S.imageViewMode === "list")) {
      params.set("view", S.imageViewMode === "list" ? "list" : "grid");
    }
    if (S.sortParam) params.set("sort", S.sortParam);
    const qs = params.toString();
    return qs ? `${basePath}?${qs}` : basePath;
  }

  function syncUrl(mode = "push") {
    if (S.view === "login" || S.view === "init" || S.view === "loading") return;
    const nextUrl = buildCurrentUrl();
    const curUrl = location.pathname + location.search;
    if (nextUrl === curUrl) return;
    if (mode === "push") {
      saveCurrentTabScroll();
      history.pushState({ dxwp: true }, "", nextUrl);
    } else {
      history.replaceState({ dxwp: true }, "", nextUrl);
    }
  }

  function updatePageTitle() {
    const base = S.siteName || "dx-wp";
    if (S.view === "storageSettings") {
      document.title = `存储设置 - ${base}`;
    } else if (S.view === "users") {
      document.title = `用户管理 - ${base}`;
    } else if (S.managingUser && S.role === "admin") {
      const kind = S.view === "imageHost" ? "图床" : "网盘";
      document.title = `${S.managingUser.username} 的${kind} - ${base}`;
    } else if (S.view === "imageHost") {
      document.title = `我的图床 - ${base}`;
    } else {
      document.title = base;
    }
  }

  // === REQUEST SEQUENCE & STALE-RESPONSE PROTECTION ===
  function beginNavRequest() {
    if (_navController) {
      try {
        _navController.abort();
      } catch {}
    }
    _navController = new AbortController();
    const seq = ++_navSeq;
    return { seq, signal: _navController.signal };
  }
  function isAbortError(err) {
    return Boolean(err && (err.name === "AbortError" || err.aborted));
  }
  function isNetworkError(err) {
    return Boolean(err && !err.status && (err.name === "TypeError" || /Failed to fetch|NetworkError|Load failed/i.test(String(err.message || ""))));
  }

  function setRefreshButtonsBusy(busy) {
    _refreshBusy = Boolean(busy);
    document.querySelectorAll('[data-refresh-btn="1"]').forEach((btn) => {
      btn.disabled = _refreshBusy;
      btn.classList.toggle("is-refreshing", _refreshBusy);
      btn.setAttribute("aria-busy", _refreshBusy ? "true" : "false");
    });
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

  // Wrap api() to transparently attach X-Target-User (respecting explicit override!)
  const _origApi = window.api;
  window.api = async function api(path, opt = {}) {
    const headers = new Headers(opt.headers || {});
    if (Object.prototype.hasOwnProperty.call(opt, "targetUserId")) {
      if (opt.targetUserId) headers.set("X-Target-User", opt.targetUserId);
      else headers.delete("X-Target-User");
    } else if (!headers.has("X-Target-User") && S.managingUser && S.role === "admin" && isWorkspacePath(path)) {
      headers.set("X-Target-User", S.managingUser.id);
    }
    const cleanOpt = { ...opt, headers };
    delete cleanOpt.targetUserId;
    return _origApi(path, cleanOpt);
  };

  // Wrap sendUploadXhr to forward X-Target-User from captured task targetUserId (NEVER current view!)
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

  function statusBadgeHtml(st) {
    if (st === "disabled") return '<span class="status-pill disabled">已禁用</span>';
    if (st === "expired") return '<span class="status-pill expired">已过期</span>';
    return '<span class="status-pill active">正常</span>';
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

  function refreshQuotaWidgetDom() {
    const html = quotaWidgetHtml();
    document.querySelectorAll(".quota-box").forEach((el) => {
      el.outerHTML = html;
    });
  }

  function refreshManageBannerDom() {
    const existing = $("manageUserBanner");
    if (S.managingUser && S.role === "admin") {
      if (existing) existing.outerHTML = managingBannerHtml();
    } else if (existing) {
      existing.remove();
    }
  }

  // === CENTRALIZED ANOMALY HANDLER ===
  function dropToLoginState(message) {
    clearKeyManagerState();
    S.csrfToken = "";
    S.view = "login";
    S.managingUser = null;
    S.files = [];
    S.folders = [];
    S.imageFiles = [];
    S.imageFolders = [];
    S.adminUsers = [];
    S.error = message || "登录状态已失效，请重新登录";
    clearAllSelections();
    render();
    updatePageTitle();
  }

  function findSurvivingParentFolder(missingId, prevFolders, freshFolders) {
    const freshIds = new Set((freshFolders || []).map((x) => x.id));
    if (missingId && freshIds.has(missingId)) return missingId;
    const prevMap = new Map((prevFolders || []).map((x) => [x.id, x]));
    let cur = prevMap.get(missingId)?.parentId || "root";
    const visited = new Set([missingId]);
    while (cur && cur !== "root" && !visited.has(cur)) {
      if (freshIds.has(cur)) return cur;
      visited.add(cur);
      cur = prevMap.get(cur)?.parentId || "root";
    }
    return "root";
  }

  async function handleWorkspaceError(err, kind, prevFolders, { fromLocalRefresh = false } = {}) {
    if (isAbortError(err)) return true;
    if (err.status === 401) {
      dropToLoginState(err.message || "登录状态已失效，请重新登录");
      return true;
    }
    if (err.status === 403) {
      if (err.code === "USER_DISABLED" || err.code === "USER_EXPIRED") {
        dropToLoginState(err.message || "账号状态异常，请重新登录");
        return true;
      }
      if (S.role !== "admin") {
        S.managingUser = null;
        S.folder = "root";
        S.imageFolder = "root";
        S.view = "drive";
        syncUrl("replace");
        toast(err.message || "无权访问该空间，已返回我的网盘", true);
        await window.refresh(false, { urlMode: "replace" });
        return true;
      }
    }
    if (err.status === 404 && err.code === "USER_NOT_FOUND") {
      S.managingUser = null;
      S.folder = "root";
      S.imageFolder = "root";
      S.search = "";
      clearAllSelections();
      if (S.role === "admin") {
        S.view = "users";
        syncUrl("replace");
        toast("当前管理的用户不存在或已被删除，已返回用户管理", true);
        await window.refreshUsers({ urlMode: "replace" });
      } else {
        S.view = "drive";
        syncUrl("replace");
        await window.refresh(false, { urlMode: "replace" });
      }
      return true;
    }
    if (err.status === 404 && (err.code === "FOLDER_NOT_FOUND" || /文件夹不存在/.test(String(err.message || "")))) {
      const targetId = currentTargetUserId();
      try {
        const freshFolders = await api(kind === "imageHost" ? "/api/image-host/folders" : "/api/drive/folders", { targetUserId: targetId });
        const missingId = kind === "imageHost" ? S.imageFolder : S.folder;
        const fallback = findSurvivingParentFolder(missingId, prevFolders, freshFolders);
        if (kind === "imageHost") {
          S.imageFolders = freshFolders;
          S.imageFolder = fallback;
          if (!targetId) _lastOwnImageFolder = fallback;
        } else {
          S.folders = freshFolders;
          S.folder = fallback;
          if (!targetId) _lastOwnDriveFolder = fallback;
        }
        clearAllSelections();
        syncUrl("replace");
        toast(fallback === "root" ? "当前目录已被删除，已返回根目录" : "当前目录已被删除，已返回上级目录", true);
        if (kind === "imageHost") await window.refreshImageHost(false, { urlMode: "replace" });
        else await window.refresh(false, { urlMode: "replace" });
        return true;
      } catch (inner) {
        if (inner.status === 404 && inner.code === "USER_NOT_FOUND") {
          return handleWorkspaceError(inner, kind, prevFolders, { fromLocalRefresh });
        }
      }
    }
    if (isNetworkError(err)) {
      toast("网络连接失败，请检查网络后重试（已保持当前位置）", true);
      return true;
    }
    if (fromLocalRefresh) {
      toast(err.message || "刷新失败，请稍后重试", true);
      return true;
    }
    S.error = err.message || "加载失败";
    render();
    return true;
  }

  // === CORE VIEW LOADERS (STALE-SAFE + URL-SYNCED + SCROLL-AWARE) ===
  window.refresh = async function refresh(preserveScroll = false, opts = {}) {
    const scroll = preserveScroll ? imageScrollTop() : (opts.restoreScrollTop || 0);
    const prevFolders = S.folders;
    const snapTarget = currentTargetUserId();
    const snapFolder = S.folder || "root";
    const { seq, signal } = beginNavRequest();
    if (opts.urlMode !== "none") syncUrl(opts.urlMode || "replace");
    try {
      const reqs = [
        api("/api/drive/folders", { signal, targetUserId: snapTarget }),
        api(`/api/drive/files?folderId=${enc(snapFolder)}`, { signal, targetUserId: snapTarget }),
        api("/api/stats", { signal, targetUserId: snapTarget }),
      ];
      if (snapTarget && S.role === "admin") {
        reqs.push(api(`/api/admin/users/${enc(snapTarget)}`, { signal }).catch((e) => ({ __userErr: e })));
      }
      const res = await Promise.all(reqs);
      if (seq !== _navSeq) return;
      const [folders, files, stats, userWrap] = res;
      if (userWrap && userWrap.__userErr && userWrap.__userErr.status === 404) {
        return handleWorkspaceError(userWrap.__userErr, "drive", prevFolders);
      }
      if (userWrap && userWrap.user) {
        S.managingUser = {
          id: userWrap.user.id,
          username: userWrap.user.username,
          status: userWrap.user.status,
          quotaBytes: userWrap.user.quotaBytes,
        };
      }
      S.folders = folders;
      S.files = files;
      S.stats = stats;
      if (!snapTarget) _lastOwnDriveFolder = snapFolder;
      S.error = "";
      render();
      updatePageTitle();
      if (preserveScroll || opts.restoreScrollTop) {
        restoreImageScroll(scroll);
        requestAnimationFrame(() => restoreImageScroll(scroll));
      }
    } catch (err) {
      if (seq !== _navSeq) return;
      await handleWorkspaceError(err, "drive", prevFolders);
    }
  };

  window.refreshImageHost = async function refreshImageHost(preserveScroll = false, opts = {}) {
    const scroll = preserveScroll ? imageScrollTop() : (opts.restoreScrollTop || 0);
    const prevFolders = S.imageFolders;
    const snapTarget = currentTargetUserId();
    const snapFolder = S.imageFolder || "root";
    const { seq, signal } = beginNavRequest();
    if (opts.urlMode !== "none") syncUrl(opts.urlMode || "replace");
    try {
      const reqs = [
        api("/api/image-host/folders", { signal, targetUserId: snapTarget }),
        api(`/api/image-host/files?folderId=${enc(snapFolder)}`, { signal, targetUserId: snapTarget }),
        api("/api/stats", { signal, targetUserId: snapTarget }),
      ];
      if (snapTarget && S.role === "admin") {
        reqs.push(api(`/api/admin/users/${enc(snapTarget)}`, { signal }).catch((e) => ({ __userErr: e })));
      }
      const res = await Promise.all(reqs);
      if (seq !== _navSeq) return;
      const [folders, files, stats, userWrap] = res;
      if (userWrap && userWrap.__userErr && userWrap.__userErr.status === 404) {
        return handleWorkspaceError(userWrap.__userErr, "imageHost", prevFolders);
      }
      if (userWrap && userWrap.user) {
        S.managingUser = {
          id: userWrap.user.id,
          username: userWrap.user.username,
          status: userWrap.user.status,
          quotaBytes: userWrap.user.quotaBytes,
        };
      }
      S.imageFolders = folders;
      S.imageFiles = files;
      S.stats = stats;
      if (!snapTarget) _lastOwnImageFolder = snapFolder;
      S.selectedImageIds = new Set([...S.selectedImageIds].filter((id) => files.some((f) => f.id === id)));
      S.selectedImageFolderIds = new Set([...S.selectedImageFolderIds].filter((id) => folders.some((f) => f.id === id && f.parentId === snapFolder)));
      S.error = "";
      render();
      updatePageTitle();
      if (preserveScroll || opts.restoreScrollTop) {
        restoreImageScroll(scroll);
        requestAnimationFrame(() => restoreImageScroll(scroll));
      }
    } catch (err) {
      if (seq !== _navSeq) return;
      await handleWorkspaceError(err, "imageHost", prevFolders);
    }
  };

  // Patch reloadDriveItems & reloadImageItems to be target-user-safe, update breadcrumbs & quota, and preserve scroll!
  window.reloadDriveItems = async function reloadDriveItems(opts = {}) {
    const snapTarget = currentTargetUserId();
    const snapFolder = S.folder || "root";
    const prevFolders = S.folders;
    const reqs = [
      api("/api/drive/folders", { signal: opts.signal, targetUserId: snapTarget }),
      api(`/api/drive/files?folderId=${enc(snapFolder)}`, { signal: opts.signal, targetUserId: snapTarget }),
      api("/api/stats", { signal: opts.signal, targetUserId: snapTarget }),
    ];
    if (snapTarget && S.role === "admin" && opts.checkUser) {
      reqs.push(api(`/api/admin/users/${enc(snapTarget)}`, { signal: opts.signal }).catch((e) => ({ __userErr: e })));
    }
    const [folders, files, stats, userWrap] = await Promise.all(reqs);
    if (S.view !== "drive" || currentTargetUserId() !== snapTarget || S.folder !== snapFolder) return false;
    if (userWrap && userWrap.__userErr && userWrap.__userErr.status === 404) {
      await handleWorkspaceError(userWrap.__userErr, "drive", prevFolders, { fromLocalRefresh: true });
      return false;
    }
    if (userWrap && userWrap.user) {
      S.managingUser = {
        id: userWrap.user.id,
        username: userWrap.user.username,
        status: userWrap.user.status,
        quotaBytes: userWrap.user.quotaBytes,
      };
      refreshManageBannerDom();
    }
    S.folders = folders;
    S.files = files;
    S.stats = stats;
    S.driveSelected = new Set(
      [...S.driveSelected].filter((key) => {
        const [type, ...parts] = key.split(":");
        const id = parts.join(":");
        return type === "folder" ? folders.some((f) => f.id === id && f.parentId === snapFolder) : files.some((f) => f.id === id);
      })
    );
    const crumbsEl = document.querySelector(".drive-toolbar .crumbs");
    if (crumbsEl) crumbsEl.innerHTML = crumbs();
    const folderGroup = document.querySelector(".drive-folder-group");
    const fileGroup = document.querySelector(".drive-file-group");
    const empty = document.querySelector(".drive-empty");
    if (folderGroup) folderGroup.innerHTML = folders.filter((x) => x.parentId === snapFolder).map(folderRow).join("");
    if (fileGroup) fileGroup.innerHTML = files.map(fileRow).join("");
    if (empty) empty.hidden = folders.some((x) => x.parentId === snapFolder) || files.length > 0;
    const driveSummary = `共 ${S.stats.totalFiles} 个文件 · ${fmtSize(S.stats.totalBytes)}`;
    const hMuted = document.querySelector(".work>header:not(.mobile-header) p.muted");
    const mSub = document.querySelector(".mobile-header .mobile-title small");
    if (hMuted) hMuted.textContent = driveSummary;
    if (mSub) mSub.textContent = driveSummary;
    refreshQuotaWidgetDom();
    filterVisibleItems();
    updateManagementBar("drive");
    initSortables("drive");
    return true;
  };

  window.reloadImageItems = async function reloadImageItems(opts = {}) {
    const snapTarget = currentTargetUserId();
    const snapFolder = S.imageFolder || "root";
    const prevFolders = S.imageFolders;
    const reqs = [
      api("/api/image-host/folders", { signal: opts.signal, targetUserId: snapTarget }),
      api(`/api/image-host/files?folderId=${enc(snapFolder)}`, { signal: opts.signal, targetUserId: snapTarget }),
      api("/api/stats", { signal: opts.signal, targetUserId: snapTarget }),
    ];
    if (snapTarget && S.role === "admin" && opts.checkUser) {
      reqs.push(api(`/api/admin/users/${enc(snapTarget)}`, { signal: opts.signal }).catch((e) => ({ __userErr: e })));
    }
    const [folders, files, stats, userWrap] = await Promise.all(reqs);
    if (S.view !== "imageHost" || currentTargetUserId() !== snapTarget || S.imageFolder !== snapFolder) return false;
    if (userWrap && userWrap.__userErr && userWrap.__userErr.status === 404) {
      await handleWorkspaceError(userWrap.__userErr, "imageHost", prevFolders, { fromLocalRefresh: true });
      return false;
    }
    if (userWrap && userWrap.user) {
      S.managingUser = {
        id: userWrap.user.id,
        username: userWrap.user.username,
        status: userWrap.user.status,
        quotaBytes: userWrap.user.quotaBytes,
      };
      refreshManageBannerDom();
    }
    S.imageFolders = folders;
    S.imageFiles = files;
    S.stats = stats;
    S.selectedImageIds = new Set([...S.selectedImageIds].filter((id) => files.some((f) => f.id === id)));
    S.selectedImageFolderIds = new Set([...S.selectedImageFolderIds].filter((id) => folders.some((f) => f.id === id && f.parentId === snapFolder)));
    const crumbsEl = document.querySelector(".image-toolbar .crumbs");
    if (crumbsEl) crumbsEl.innerHTML = imageCrumbs();
    const folderGroup = document.querySelector(".image-folder-group");
    const fileGroup = document.querySelector(".image-file-group");
    const empty = document.querySelector(".image-empty");
    const renderer = S.imageViewMode === "list" ? imageListRow : imageCard;
    const currentFolders = folders.filter((x) => x.parentId === snapFolder);
    if (folderGroup) folderGroup.innerHTML = currentFolders.map(imageFolderCard).join("");
    if (fileGroup) fileGroup.innerHTML = files.map(renderer).join("");
    if (empty) empty.hidden = currentFolders.length > 0 || files.length > 0;
    const imgSummary = `${files.length} 张图片`;
    const hMuted = document.querySelector(".work>header:not(.mobile-header) p.muted");
    const mSub = document.querySelector(".mobile-header .mobile-title small");
    if (hMuted) hMuted.textContent = imgSummary;
    if (mSub) mSub.textContent = imgSummary;
    refreshQuotaWidgetDom();
    filterVisibleItems();
    updateImageSelectionDom();
    initSortables("image_host");
    return true;
  };

  // === LOCAL REFRESH (NO FULL PAGE REBUILD, KEEPS SCROLL / SEARCH / UPLOADS / USER PERSPECTIVE) ===
  window.localRefresh = async function localRefresh() {
    if (_refreshBusy) return;
    if (S.view === "storageSettings") {
      setRefreshButtonsBusy(true);
      try {
        await window.refreshStorageSettings({ urlMode: "none", quietToast: false });
      } finally {
        setRefreshButtonsBusy(false);
      }
      return;
    }
    if (S.view === "users") {
      setRefreshButtonsBusy(true);
      try {
        await window.refreshUsers({ urlMode: "none", preserveFocus: true, quietToast: false });
      } finally {
        setRefreshButtonsBusy(false);
      }
      return;
    }
    const view = S.view;
    if (view !== "drive" && view !== "imageHost") return;
    const prevFolders = view === "imageHost" ? S.imageFolders : S.folders;
    const scroll = imageScrollTop();
    setRefreshButtonsBusy(true);
    try {
      const ok =
        view === "imageHost"
          ? await window.reloadImageItems({ checkUser: true })
          : await window.reloadDriveItems({ checkUser: true });
      if (ok) {
        restoreImageScroll(scroll);
        toast("已刷新当前目录");
      }
    } catch (err) {
      await handleWorkspaceError(err, view, prevFolders, { fromLocalRefresh: true });
    } finally {
      setRefreshButtonsBusy(false);
    }
  };

  // Override navHtml & drawerHtml to add admin-only "用户管理" & "存储设置" + quota box + guarded localRefresh
  window.navHtml = function navHtml(active) {
    const isAdmin = S.role === "admin";
    return `<nav class="nav-group"><button type="button" class="nav ${active === "drive" && !S.managingUser ? "active" : ""}" onclick="closeDrawer();goDrive()">${svgIcon("drive")}<span>我的网盘</span></button><button type="button" class="nav ${active === "imageHost" && !S.managingUser ? "active" : ""}" onclick="closeDrawer();goImageHost()">${svgIcon("image")}<span>我的图床</span></button>${isAdmin ? `<button type="button" class="nav ${active === "users" || S.managingUser ? "active" : ""}" onclick="closeDrawer();goUsers()">${svgIcon("users")}<span>用户管理</span></button><button type="button" class="nav ${active === "storageSettings" ? "active" : ""}" data-nav-storage="1" onclick="closeDrawer();goStorageSettings()">${svgIcon("hardDrive")}<span>存储设置</span></button>` : ""}</nav>`;
  };

  window.drawerHtml = function drawerHtml(active) {
    return `<div class="mobile-drawer-backdrop" id="drawerBackdrop" onclick="closeDrawer()"></div><aside class="mobile-drawer" id="mobileDrawer"><div class="brand">${brandMarkHtml()}<span><b>${esc(S.siteName)}</b><small>${esc(S.username)}</small></span></div>${navHtml(active)}${quotaWidgetHtml()}<div class="drawer-divider"></div><button type="button" class="nav drawer-refresh" data-refresh-btn="1" onclick="closeDrawer();localRefresh()">${svgIcon("refresh")}<span>刷新</span></button><button type="button" class="secondary logout drawer-logout" onclick="logout()">${svgIcon("logOut")}<span>退出登录</span></button></aside>`;
  };

  // === NAVIGATION ACTIONS (HISTORY PUSH + CLEAN STATE TRANSITIONS) ===
  window.enterDriveFolder = function enterDriveFolder(id) {
    const nextId = id || "root";
    if (S.view === "drive" && S.folder === nextId && !S.search) return;
    S.folder = nextId;
    if (!currentTargetUserId()) _lastOwnDriveFolder = nextId;
    S.search = "";
    S.error = "";
    clearAllSelections();
    window.refresh(false, { urlMode: "push" });
  };

  window.enterImageFolder = function enterImageFolder(id) {
    const nextId = id || "root";
    if (S.view === "imageHost" && S.imageFolder === nextId && !S.search) return;
    S.imageFolder = nextId;
    if (!currentTargetUserId()) _lastOwnImageFolder = nextId;
    S.search = "";
    S.error = "";
    clearAllSelections();
    window.refreshImageHost(false, { urlMode: "push" });
  };

  window.setImageViewMode = function setImageViewMode(mode) {
    S.imageViewMode = mode === "list" ? "list" : "grid";
    _imageViewPinnedInTab = true;
    try {
      localStorage.setItem("r2_image_view_mode", S.imageViewMode);
    } catch {}
    syncUrl("replace");
    const scroll = imageScrollTop();
    render();
    requestAnimationFrame(() => restoreImageScroll(scroll));
  };

  window.goDrive = function goDrive() {
    if (S.managingUser) {
      S.managingUser = null;
      S.folder = _lastOwnDriveFolder || "root";
    } else if (S.view !== "drive") {
      S.folder = _lastOwnDriveFolder || "root";
    }
    clearKeyManagerState();
    S.view = "drive";
    S.search = "";
    S.error = "";
    clearAllSelections();
    window.refresh(false, { urlMode: "push" });
  };

  window.goImageHost = function goImageHost() {
    if (S.managingUser) {
      S.managingUser = null;
      S.imageFolder = _lastOwnImageFolder || "root";
    } else if (S.view !== "imageHost") {
      S.imageFolder = _lastOwnImageFolder || "root";
    }
    clearKeyManagerState();
    S.view = "imageHost";
    S.search = "";
    S.error = "";
    clearAllSelections();
    window.refreshImageHost(false, { urlMode: "push" });
  };

  window.goUsers = async function goUsers() {
    if (S.role !== "admin") return;
    S.managingUser = null;
    S.view = "users";
    S.search = "";
    S.error = "";
    clearAllSelections();
    await window.refreshUsers({ urlMode: "push" });
  };

  function initStorageFormFromPayload(data) {
    const dbLim = data?.limits?.dbMaxSingleFileBytes;
    if (dbLim == null) {
      return { mode: "unlimited", value: "", unit: "GiB", saving: false, error: "" };
    }
    const tib = 1024 ** 4;
    const gib = 1024 ** 3;
    const mib = 1024 ** 2;
    if (dbLim >= tib && dbLim % tib === 0) return { mode: "custom", value: String(dbLim / tib), unit: "TiB", saving: false, error: "" };
    if (dbLim >= gib && dbLim % gib === 0) return { mode: "custom", value: String(dbLim / gib), unit: "GiB", saving: false, error: "" };
    if (dbLim >= mib && dbLim % mib === 0) return { mode: "custom", value: String(dbLim / mib), unit: "MiB", saving: false, error: "" };
    if (dbLim >= gib) return { mode: "custom", value: String(Number((dbLim / gib).toFixed(4))), unit: "GiB", saving: false, error: "" };
    return { mode: "custom", value: String(Number((dbLim / mib).toFixed(4))), unit: "MiB", saving: false, error: "" };
  }

  window.goStorageSettings = async function goStorageSettings() {
    if (S.role !== "admin") return;
    clearKeyManagerState();
    S.managingUser = null;
    S.view = "storageSettings";
    S.search = "";
    S.error = "";
    clearAllSelections();
    await window.refreshStorageSettings({ urlMode: "push" });
  };

  window.refreshStorageSettings = async function refreshStorageSettings(opts = {}) {
    const { seq, signal } = beginNavRequest();
    if (opts.urlMode !== "none") syncUrl(opts.urlMode || "replace");
    const scroll = opts.restoreScrollTop || 0;
    try {
      const data = await api("/api/admin/settings/storage", { signal });
      if (seq !== _navSeq) return;
      S.storageSettings = data;
      S.storageForm = initStorageFormFromPayload(data);
      S.error = "";
      render();
      updatePageTitle();
      if (scroll) {
        restoreImageScroll(scroll);
        requestAnimationFrame(() => restoreImageScroll(scroll));
      }
      if (opts.quietToast === false) toast("已刷新存储概况与设置");
    } catch (e) {
      if (seq !== _navSeq || isAbortError(e)) return;
      if (e.status === 401) {
        dropToLoginState(e.message || "登录状态已失效，请重新登录");
        return;
      }
      if (e.status === 403) {
        S.view = "drive";
        syncUrl("replace");
        toast("仅管理员可访问存储设置", true);
        await window.refresh(false, { urlMode: "replace" });
        return;
      }
      if (isNetworkError(e)) {
        toast("网络连接失败，请稍后重试", true);
        return;
      }
      S.error = e.message || "加载存储设置失败";
      render();
    }
  };

  window.refreshUsers = async function refreshUsers(opts = {}) {
    const { seq, signal } = beginNavRequest();
    if (opts.urlMode !== "none") syncUrl(opts.urlMode || "replace");
    const activeSearch = document.activeElement && document.activeElement.id === "userSearchInput";
    const selStart = activeSearch ? document.activeElement.selectionStart : null;
    const selEnd = activeSearch ? document.activeElement.selectionEnd : null;
    const scroll = opts.preserveFocus ? imageScrollTop() : (opts.restoreScrollTop || 0);
    try {
      const q = S.adminSearch ? `?q=${enc(S.adminSearch)}` : "";
      const data = await api(`/api/admin/users${q}`, { signal });
      if (seq !== _navSeq) return;
      S.adminUsers = data.users || [];
      S.adminDisk = data.disk || null;
      S.adminMasterKeyStatus = data.masterKeyStatus || "ok";
      const selfRow = S.adminUsers.find((u) => (S.userId && u.id === S.userId) || u.role === "admin");
      if (selfRow) {
        S.usedBytes = selfRow.usedBytes ?? S.usedBytes;
        S.quotaBytes = selfRow.quotaBytes ?? null;
      }
      S.error = "";
      render();
      updatePageTitle();
      if (opts.preserveFocus || opts.restoreScrollTop) {
        restoreImageScroll(scroll);
        requestAnimationFrame(() => restoreImageScroll(scroll));
      }
      if (activeSearch) {
        const inp = $("userSearchInput");
        if (inp) {
          inp.focus({ preventScroll: true });
          if (selStart != null && selEnd != null) {
            try {
              inp.setSelectionRange(selStart, selEnd);
            } catch {}
          }
        }
      }
      if (opts.quietToast === false) toast("已刷新用户列表");
    } catch (e) {
      if (seq !== _navSeq || isAbortError(e)) return;
      if (e.status === 401) {
        dropToLoginState(e.message || "登录状态已失效，请重新登录");
        return;
      }
      if (isNetworkError(e)) {
        toast("网络连接失败，请稍后重试", true);
        return;
      }
      S.error = e.message || "加载用户列表失败";
      render();
    }
  };

  window.enterManagedUser = function enterManagedUser(userId, targetView = "drive") {
    if (S.role !== "admin") return;
    const found = S.adminUsers.find((u) => u.id === userId) || (S.managingUser && S.managingUser.id === userId ? S.managingUser : null);
    if (!found) return;
    clearKeyManagerState();
    S.managingUser = { id: found.id, username: found.username, status: found.status, quotaBytes: found.quotaBytes };
    S.folder = "root";
    S.imageFolder = "root";
    S.search = "";
    S.error = "";
    clearAllSelections();
    S.view = targetView;
    if (targetView === "imageHost") window.refreshImageHost(false, { urlMode: "push" });
    else window.refresh(false, { urlMode: "push" });
  };

  window.exitManagedUser = function exitManagedUser(dest = "users") {
    S.managingUser = null;
    S.folder = _lastOwnDriveFolder || "root";
    S.imageFolder = _lastOwnImageFolder || "root";
    S.search = "";
    clearAllSelections();
    if (dest === "users" && S.role === "admin") window.goUsers();
    else window.goDrive();
  };

  // === RESTORE VIEW FROM CURRENT BROWSER URL (INIT / F5 / POPSTATE / DIRECT LINK) ===
  async function applyRouteFromLocation({ fromPopstate = false, restoreScroll = false } = {}) {
    const route = parseLocation(location);
    if (route.hadForbidden) {
      const clean = new URL(location.href);
      for (const k of [...clean.searchParams.keys()]) {
        if (FORBIDDEN_QUERY_PARAMS.has(k.toLowerCase())) clean.searchParams.delete(k);
      }
      history.replaceState({ dxwp: true }, "", clean.pathname + clean.search);
    }

    S.sortParam = route.sortParam || "";
    const savedScroll = restoreScroll ? readSavedTabScroll() : 0;
    const urlMode = fromPopstate ? "none" : "replace";

    if ((route.view === "users" || route.view === "storageSettings" || route.targetUserId) && S.role !== "admin") {
      S.managingUser = null;
      S.view = "drive";
      S.folder = "root";
      S.search = "";
      clearAllSelections();
      syncUrl("replace");
      toast("仅管理员可访问该页面，已返回我的网盘", true);
      await window.refresh(false, { urlMode: "replace" });
      return;
    }

    if (route.view === "storageSettings") {
      S.managingUser = null;
      S.view = "storageSettings";
      S.search = "";
      clearAllSelections();
      await window.refreshStorageSettings({ urlMode, restoreScrollTop: savedScroll });
      return;
    }

    if (route.view === "users") {
      S.managingUser = null;
      S.view = "users";
      S.adminSearch = route.q || "";
      S.search = "";
      clearAllSelections();
      await window.refreshUsers({ urlMode, restoreScrollTop: savedScroll });
      return;
    }

    if (route.targetUserId && S.role === "admin") {
      let targetObj = null;
      try {
        const res = await api(`/api/admin/users/${enc(route.targetUserId)}`);
        targetObj = res.user;
      } catch (err) {
        if (err.status === 401) {
          dropToLoginState(err.message || "登录状态已失效，请重新登录");
          return;
        }
        if (err.status === 404) {
          S.managingUser = null;
          S.view = "users";
          S.folder = "root";
          S.imageFolder = "root";
          S.search = "";
          clearAllSelections();
          syncUrl("replace");
          toast("当前管理的用户不存在或已被删除，已返回用户管理", true);
          await window.refreshUsers({ urlMode: "replace" });
          return;
        }
        if (isNetworkError(err)) {
          toast("网络连接失败，请稍后重试", true);
          return;
        }
        S.error = err.message || "读取目标用户失败";
        render();
        return;
      }
      if (targetObj.id === S.userId) {
        S.managingUser = null;
      } else {
        S.managingUser = {
          id: targetObj.id,
          username: targetObj.username,
          status: targetObj.status,
          quotaBytes: targetObj.quotaBytes,
        };
      }
    } else {
      S.managingUser = null;
    }

    clearAllSelections();
    if (route.view === "imageHost") {
      S.view = "imageHost";
      S.imageFolder = route.folderId || "root";
      S.search = route.q || "";
      if (route.viewMode) {
        S.imageViewMode = route.viewMode;
        _imageViewPinnedInTab = true;
      } else {
        _imageViewPinnedInTab = false;
      }
      await window.refreshImageHost(false, { urlMode, restoreScrollTop: savedScroll });
    } else {
      S.view = "drive";
      S.folder = route.folderId || "root";
      S.search = route.q || "";
      await window.refresh(false, { urlMode, restoreScrollTop: savedScroll });
    }
  }

  window.addEventListener("popstate", () => {
    if (S.view === "login" || S.view === "init" || S.view === "loading") return;
    applyRouteFromLocation({ fromPopstate: true, restoreScroll: true });
  });

  function applySessionMe(me) {
    S.userId = me.id || "";
    S.username = me.username;
    S.role = me.role;
    S.csrfToken = me.csrfToken || getCsrfToken();
    S.quotaBytes = me.quotaBytes ?? null;
    S.usedBytes = me.usedBytes ?? 0;
    S.reservedBytes = me.reservedBytes ?? 0;
    S.expiresAt = me.expiresAt ?? null;
  }

  async function enterAfterAuth(me, { fromLoginAction = false } = {}) {
    const prevUid = (() => {
      try {
        return sessionStorage.getItem(LAST_UID_KEY) || "";
      } catch {
        return "";
      }
    })();
    const sameIdentity = Boolean(prevUid && prevUid === me.id);
    applySessionMe(me);
    try {
      sessionStorage.setItem(LAST_UID_KEY, me.id);
    } catch {}

    if (fromLoginAction && !sameIdentity) {
      S.managingUser = null;
      S.folder = "root";
      S.imageFolder = "root";
      S.search = "";
      S.adminSearch = "";
      S.view = "drive";
      history.replaceState({ dxwp: true }, "", "/drive");
      await window.refresh(false, { urlMode: "replace" });
      return;
    }
    await applyRouteFromLocation({ fromPopstate: false, restoreScroll: !fromLoginAction });
  }

  // Override init() to restore exact route from URL on F5 / deep-link open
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
        await enterAfterAuth(me, { fromLoginAction: false });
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

  window.submitInit = async function submitInit(e) {
    e.preventDefault();
    const btn = e.target.querySelector("button.primary");
    if (btn) {
      if (btn.disabled) return;
      btn.disabled = true;
      btn.textContent = "初始化中...";
    }
    const creds = fd(e);
    S.loginUser = creds.username;
    try {
      const me = await api("/api/initialize", { method: "POST", body: JSON.stringify(creds) });
      S.error = "";
      S.loginUser = "";
      await enterAfterAuth(me, { fromLoginAction: true });
    } catch (err) {
      S.error = err.message;
      render();
    }
  };

  window.submitLogin = async function submitLogin(e) {
    e.preventDefault();
    const btn = e.target.querySelector("button.primary");
    if (btn) {
      if (btn.disabled) return;
      btn.disabled = true;
      btn.textContent = "登录中...";
    }
    const creds = fd(e);
    S.loginUser = creds.username;
    try {
      const me = await api("/api/login", { method: "POST", body: JSON.stringify(creds) });
      S.error = "";
      S.loginUser = "";
      await enterAfterAuth(me, { fromLoginAction: true });
    } catch (err) {
      S.error = err.message;
      render();
    }
  };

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
      await enterAfterAuth(me, { fromLoginAction: true });
    } catch (err) {
      S.error = err.message || "密钥登录失败";
      render();
    }
  };

  window.auth = function auth(isInit) {
    app.className = "auth";
    if (isInit) {
      app.innerHTML = `<form class="card" id="initForm"><div class="brand">${brandMarkHtml()}<span><b>${esc(S.siteName)}</b><small>私人网盘</small></span></div><h1>创建系统管理员</h1><p>首次部署需要创建管理员账户。</p>${S.error ? `<div class="alert"><span>${esc(S.error)}</span></div>` : ""}<label><span>用户名</span><input name="username" value="${esc(S.loginUser)}" autocomplete="username" minlength="3" maxlength="32" required></label><label><span>密码</span><span class="pw-wrap"><input name="password" type="password" autocomplete="new-password" minlength="10" required><button type="button" class="pw-toggle" onclick="togglePw(this)" title="显示密码" aria-label="显示密码">${svgIcon("eye")}</button></span></label><button class="primary full">完成初始化</button></form>`;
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

  // Wrap logout to clear ALL identity-scoped management perspective, tab session storage & URL!
  const _origLogout = window.logout;
  window.logout = async function logout() {
    if (_navController) {
      try {
        _navController.abort();
      } catch {}
    }
    _navSeq++;
    S.managingUser = null;
    S.userId = "";
    S.adminUsers = [];
    S.adminSearch = "";
    S.adminMasterKeyStatus = "ok";
    S.storageSettings = null;
    S.storageForm = null;
    S.userModal = null;
    S.userDeleteModal = null;
    S.sortParam = "";
    _lastOwnDriveFolder = "root";
    _lastOwnImageFolder = "root";
    _imageViewPinnedInTab = false;
    clearKeyManagerState();
    clearTabSessionState();
    history.replaceState({}, "", "/");
    const r = await _origLogout();
    updatePageTitle();
    return r;
  };

  // Wrap drive() & imageHost() to inject quota widget, admin banner, resumable recovery banner, and URL search sync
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
    const searchEl = $("search");
    if (searchEl) {
      searchEl.oninput = (e) => {
        S.search = e.target.value;
        filterVisibleItems();
        initSortables("drive");
        clearTimeout(_searchUrlTimer);
        _searchUrlTimer = setTimeout(() => syncUrl("replace"), 180);
      };
    }
    renderResumeBanners();
    if (_refreshBusy) setRefreshButtonsBusy(true);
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
    const searchEl = $("imageSearch");
    if (searchEl) {
      searchEl.oninput = (e) => {
        S.search = e.target.value;
        filterVisibleItems();
        updateImageSelectionDom();
        initSortables("image_host");
        clearTimeout(_searchUrlTimer);
        _searchUrlTimer = setTimeout(() => syncUrl("replace"), 180);
      };
    }
    if (_refreshBusy) setRefreshButtonsBusy(true);
  };

  // Override render() to support S.view === "users" and "storageSettings"
  const _origRender = window.render;
  window.render = function render() {
    if (S.view === "users") {
      destroySortables();
      return usersView();
    }
    if (S.view === "storageSettings") {
      destroySortables();
      return storageSettingsView();
    }
    return _origRender();
  };

  // === ADMIN STORAGE SETTINGS VIEW ===
  function configSourceLabel(src) {
    if (src === "admin_setting") return "管理员自定义";
    if (src === "env_hard_cap") return "运维环境变量硬上限";
    if (src === "admin_and_env_cap") return "受运维环境变量硬上限约束";
    return "默认不限制";
  }

  window.setStorageLimitMode = function setStorageLimitMode(mode) {
    if (!S.storageForm) S.storageForm = { mode: "unlimited", value: "", unit: "GiB", saving: false, error: "" };
    S.storageForm.mode = mode === "custom" ? "custom" : "unlimited";
    S.storageForm.error = "";
    renderPreservingScroll();
    if (S.storageForm.mode === "custom") {
      focusWithoutScroll("storageLimitVal");
    }
  };

  window.submitStorageSettings = async function submitStorageSettings(e) {
    e.preventDefault();
    if (!S.storageForm || S.storageForm.saving) return;
    const isUnlimited = S.storageForm.mode !== "custom";
    let payload = { singleFileUnlimited: true, maxSingleFileBytes: null };
    if (!isUnlimited) {
      const rawVal = ($("storageLimitVal")?.value || "").trim();
      const unit = $("storageLimitUnit")?.value || "GiB";
      S.storageForm.value = rawVal;
      S.storageForm.unit = unit;
      const num = Number(rawVal);
      if (!rawVal || !Number.isFinite(num) || num <= 0) {
        S.storageForm.error = "请输入大于 0 的单文件大小数值";
        renderPreservingScroll();
        return;
      }
      const mult = unit === "TiB" ? 1024 ** 4 : unit === "GiB" ? 1024 ** 3 : 1024 ** 2;
      const bytes = Math.round(num * mult);
      if (!Number.isSafeInteger(bytes) || bytes < 1) {
        S.storageForm.error = "输入的单文件上限超出安全整数范围";
        renderPreservingScroll();
        return;
      }
      payload = { singleFileUnlimited: false, maxSingleFileBytes: bytes };
    }

    S.storageForm.saving = true;
    S.storageForm.error = "";
    renderPreservingScroll();
    try {
      const data = await api("/api/admin/settings/storage", {
        method: "PUT",
        body: JSON.stringify(payload),
      });
      S.storageSettings = data;
      S.storageForm = initStorageFormFromPayload(data);
      toast(payload.singleFileUnlimited ? "已保存：默认不限制单文件大小" : `已保存单文件上限：${fmtSize(payload.maxSingleFileBytes)}`);
      renderPreservingScroll();
    } catch (err) {
      S.storageForm.saving = false;
      S.storageForm.error = err.message || "保存设置失败";
      renderPreservingScroll();
    }
  };

  function storageSettingsView() {
    app.className = "";
    const data = S.storageSettings;
    const disk = data?.disk;
    const usage = data?.appUsage;
    const lim = data?.limits;
    const chk = data?.chunkConfig;
    const form = S.storageForm || { mode: "unlimited", value: "", unit: "GiB", saving: false, error: "" };

    const total = disk?.diskTotalBytes || 0;
    const usedPct = total > 0 ? Math.min(100, Math.round(((disk?.diskUsedBytes || 0) / total) * 100)) : 0;
    const appPct = total > 0 ? Math.min(100, Math.round(((usage?.appTotalBytes || 0) / total) * 100)) : 0;

    const effText = lim?.singleFileUnlimited
      ? "不限制单文件大小（默认）"
      : `${fmtSize(lim?.maxSingleFileBytes || 0)}（${(lim?.maxSingleFileBytes || 0).toLocaleString("en-US")} B）`;

    const envNotice = lim?.envMaxSingleFileBytes != null
      ? `<div class="mk-warn-banner" data-env-cap-notice="1">检测到运维环境变量 <code>R2_DRIVE_MAX_UPLOAD_BYTES</code> 已设置硬上限：<b>${fmtSize(lim.envMaxSingleFileBytes)}</b>。最终生效上限不会超过该值。</div>`
      : "";

    const bodyHtml = !data
      ? `<div class="storage-card"><p class="muted">正在加载服务器存储信息...</p></div>`
      : `
      <div class="storage-grid">
        <section class="storage-card" id="storageOverviewCard">
          <div class="storage-card-head">
            <div>
              <h2>服务器存储概况</h2>
              <p class="muted">容量实时读取服务器文件系统，更换更大磁盘后自动生效，无需重新编译</p>
            </div>
            <span class="storage-pill ok" data-uploadable-pill="1">当前可上传：${fmtSize(disk.diskAvailableForUploadBytes)}</span>
          </div>
          <div class="storage-bar-wrap" aria-label="磁盘占用分布">
            <div class="storage-bar-track">
              <i class="seg-app" style="width:${appPct}%" title="dx-wp 文件占用"></i>
              <i class="seg-other" style="width:${Math.max(0, usedPct - appPct)}%" title="服务器其他占用"></i>
            </div>
            <div class="storage-bar-legend">
              <span><em class="dot app"></em>dx-wp 占用：<b>${fmtSize(usage.appTotalBytes)}</b>（网盘 ${fmtSize(usage.driveTotalBytes)} / ${usage.driveFileCount} 个，图床 ${fmtSize(usage.imageHostTotalBytes)} / ${usage.imageHostFileCount} 张）</span>
              <span><em class="dot other"></em>服务器其他占用：<b>${fmtSize(disk.diskOtherUsedBytes)}</b></span>
              <span><em class="dot free"></em>服务器剩余空间：<b>${fmtSize(disk.diskFreeBytes)}</b></span>
            </div>
          </div>
          <div class="storage-metrics">
            <div class="metric-item"><small>服务器总磁盘空间</small><b data-metric="diskTotal">${fmtSize(disk.diskTotalBytes)}</b></div>
            <div class="metric-item"><small>服务器已用空间</small><b data-metric="diskUsed">${fmtSize(disk.diskUsedBytes)}</b></div>
            <div class="metric-item"><small>服务器剩余空间</small><b data-metric="diskFree">${fmtSize(disk.diskFreeBytes)}</b></div>
            <div class="metric-item"><small>磁盘安全预留空间</small><b data-metric="diskReserve">${fmtSize(disk.diskSafetyReserveBytes)}</b></div>
            <div class="metric-item"><small>进行中上传预留</small><b data-metric="pendingUpload">${fmtSize(disk.globalPendingUploadBytes)}（${usage.activeUploadsCount} 个任务）</b></div>
            <div class="metric-item highlight"><small>当前最大可上传空间</small><b data-metric="diskUploadable">${fmtSize(disk.diskAvailableForUploadBytes)}</b></div>
          </div>
        </section>

        <section class="storage-card" id="storageLimitCard">
          <div class="storage-card-head">
            <div>
              <h2>单文件上传限制</h2>
              <p class="muted">控制单文件体积上限；保存后立即对网页、API 与 CLI 生效，无需重启服务</p>
            </div>
            <span class="storage-pill" data-config-source="${esc(lim.configSource)}">${esc(configSourceLabel(lim.configSource))}</span>
          </div>
          ${envNotice}
          <div class="storage-effective-box">
            <span>当前生效策略：</span>
            <b id="effectiveSingleFileLimit" data-unlimited="${lim.singleFileUnlimited ? "1" : "0"}">${esc(effText)}</b>
          </div>
          <form id="storageSettingsForm" class="storage-form">
            ${form.error ? `<div class="modal-err" role="alert">${esc(form.error)}</div>` : ""}
            <label class="radio-card ${form.mode === "unlimited" ? "active" : ""}">
              <input type="radio" name="singleFileMode" value="unlimited" ${form.mode === "unlimited" ? "checked" : ""} onchange="setStorageLimitMode('unlimited')">
              <span>
                <b>不限制单文件大小（默认）</b>
                <small>不限制单文件大小时，实际可上传大小仍受服务器可用磁盘空间和用户剩余配额约束。</small>
              </span>
            </label>
            <label class="radio-card ${form.mode === "custom" ? "active" : ""}">
              <input type="radio" name="singleFileMode" value="custom" ${form.mode === "custom" ? "checked" : ""} onchange="setStorageLimitMode('custom')">
              <span>
                <b>自定义单文件大小限制</b>
                <small>适合临时限制单个文件体积，支持 MiB、GiB、TiB 单位。</small>
              </span>
            </label>
            ${form.mode === "custom" ? `
            <div class="storage-custom-input">
              <div class="field-row">
                <input id="storageLimitVal" type="number" min="0.01" step="any" placeholder="请输入数值，例如 50" value="${esc(form.value)}" required>
                <select id="storageLimitUnit" aria-label="单文件大小单位">
                  <option value="MiB" ${form.unit === "MiB" ? "selected" : ""}>MiB</option>
                  <option value="GiB" ${form.unit === "GiB" ? "selected" : ""}>GiB</option>
                  <option value="TiB" ${form.unit === "TiB" ? "selected" : ""}>TiB</option>
                </select>
              </div>
            </div>` : ""}
            <div class="storage-form-foot">
              <small class="muted">分片传输：默认 ${fmtSize(chk.recommendedChunkBytes)} / 片（最大 ${fmtSize(chk.maxChunkBytes)} / 片），单次直传保护上限 ${fmtSize(chk.directUploadMaxBytes)}</small>
              <button type="submit" class="primary" id="saveStorageSettingsBtn" ${form.saving ? "disabled" : ""}>${form.saving ? "保存中..." : "保存设置"}</button>
            </div>
          </form>
        </section>
      </div>`;

    app.innerHTML = `<main class="shell"><aside><div class="brand">${brandMarkHtml()}<span><b>${esc(S.siteName)}</b><small>${esc(S.username)}</small></span></div>${navHtml("storageSettings")}${quotaWidgetHtml()}<button type="button" class="secondary logout" onclick="logout()">${svgIcon("logOut")}<span>退出登录</span></button></aside><section class="work"><header><div><h1>存储设置</h1><p class="muted">服务器磁盘动态容量与单文件上传限制 · 仅管理员可见</p></div><div class="head-actions"><button type="button" class="icon" data-refresh-btn="1" onclick="localRefresh()" title="刷新存储信息" aria-label="刷新存储信息">${svgIcon("refresh")}</button></div></header>${S.error ? `<div class="alert"><span>${esc(S.error)}</span></div>` : ""}${bodyHtml}</section><div class="toast" id="appToast" ${S.toast ? "" : "hidden"}>${esc(S.toast)}</div></main>`;
    app.insertAdjacentHTML("afterbegin", drawerHtml("storageSettings"));
    document.querySelector(".work>header").insertAdjacentHTML("afterend", mobileHeader("存储设置", "动态容量与单文件限制", "localRefresh()", "storageSettings"));

    const formEl = $("storageSettingsForm");
    if (formEl) formEl.onsubmit = submitStorageSettings;
    if (_refreshBusy) setRefreshButtonsBusy(true);
  }

  // === ADMIN USER MANAGEMENT VIEW & MODALS ===
  function safeEnvFilenameForUser(user) {
    if (user && user.envFilename) return user.envFilename;
    const raw = String(user?.username || "user").trim();
    const cleaned = raw.replace(/[<>:"/\\|?*\x00-\x1f]/g, "_").replace(/^[.\s]+|[.\s]+$/g, "");
    const base = cleaned || "user";
    return `${/^(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])$/i.test(base) ? `user-${base}` : base}.env`;
  }

  function apiV1RootUrl() {
    return `${location.origin}/api/v1/`;
  }

  function buildAiPromptWithKey(apiKey) {
    return [
      `私人网盘 dx-wp`,
      ``,
      `API：${apiV1RootUrl()}`,
      `KEY：${apiKey}`,
      ``,
      `API 地址同时也是网盘操作文档入口，请先通过 GET 请求读取文档，了解接口使用方式，再根据我的要求执行操作。`,
      ``,
      `如果提供的是 .env 密钥文件，文件内没有变量名，只有一行原始 Key，直接读取文件内容即可。`,
      ``,
      `禁止在回复和日志中泄露密钥。`,
      ``,
      `下面是我的要求：`,
      ``,
    ].join("\n");
  }

  function buildAiPromptEnvMode(user) {
    const envName = safeEnvFilenameForUser(user);
    return [
      `私人网盘 dx-wp`,
      ``,
      `API：${apiV1RootUrl()}`,
      `密钥文件：${envName}`,
      ``,
      `API 地址同时也是网盘操作文档入口，请先通过 GET 请求读取文档，了解接口使用方式，再根据我的要求执行操作。`,
      ``,
      `.env 密钥文件内没有任何变量名，只有一行原始 Key，直接读取文件内容即可，不需要解析变量。`,
      ``,
      `禁止在回复和日志中泄露密钥。`,
      ``,
      `下面是我的要求：`,
      ``,
    ].join("\n");
  }

  window.copyApiRootUrl = async function copyApiRootUrl() {
    closeUserMoreMenus();
    try {
      await writeClipboard(apiV1RootUrl());
      toast("已复制 API 根地址（同时作为操作文档入口）");
    } catch {
      toast("剪贴板写入失败，请手动复制", true);
    }
  };

  window.copyAiPromptEnvMode = async function copyAiPromptEnvMode(userId) {
    closeUserMoreMenus();
    const u = S.adminUsers.find((x) => x.id === userId) || (S.keyManagerModal?.user?.id === userId ? S.keyManagerModal.user : null);
    if (!u) return;
    try {
      await writeClipboard(buildAiPromptEnvMode(u));
      toast(`已复制「${u.username}」的 AI 接入信息（ENV 文件模式，不含密钥）`);
    } catch {
      toast("剪贴板写入失败，请手动复制", true);
    }
  };

  window.copyAiPromptWithKey = async function copyAiPromptWithKey(userId) {
    closeUserMoreMenus();
    const u = S.adminUsers.find((x) => x.id === userId) || (S.keyManagerModal?.user?.id === userId ? S.keyManagerModal.user : null);
    try {
      const keyVal = await resolveModalOrFetchKey(userId);
      await writeClipboard(buildAiPromptWithKey(keyVal));
      toast(`已复制「${u?.username || "用户"}」的 AI 接入信息（含敏感 Key，请妥善保管）`);
    } catch (err) {
      toast(err.message || "复制 AI 接入信息失败", true);
    }
  };

  // Backwards-compatible alias pointing to safe secret-free ENV prompt
  window.copyAiPromptForUser = function copyAiPromptForUser(userId) {
    return window.copyAiPromptEnvMode(userId);
  };

  window.downloadUserKeyEnv = async function downloadUserKeyEnv(userId) {
    closeUserMoreMenus();
    const u = S.adminUsers.find((x) => x.id === userId) || (S.keyManagerModal?.user?.id === userId ? S.keyManagerModal.user : null);
    const fallbackName = safeEnvFilenameForUser(u);
    try {
      const resp = await fetch(`/api/admin/users/${enc(userId)}/key.env`, { credentials: "same-origin", cache: "no-store" });
      if (!resp.ok) {
        const txt = await resp.text();
        throw new Error(parseErr(txt));
      }
      const blob = await resp.blob();
      let filename = fallbackName;
      const cd = resp.headers.get("Content-Disposition") || "";
      const mUtf8 = cd.match(/filename\*=UTF-8''([^;]+)/i);
      if (mUtf8) {
        try {
          filename = decodeURIComponent(mUtf8[1].trim());
        } catch {}
      } else {
        const mAsc = cd.match(/filename="([^"]+)"/i);
        if (mAsc) filename = mAsc[1];
      }
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = filename;
      document.body.appendChild(a);
      a.click();
      a.remove();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
      toast(`已下载纯密钥文件「${filename}」（含敏感登录凭据，请妥善保管）`);
    } catch (err) {
      toast(err.message || "下载 ENV 密钥文件失败", true);
    }
  };

  function closeUserMoreMenus() {
    document.querySelectorAll(".more-menu-popover.open").forEach((el) => el.classList.remove("open"));
  }
  window.toggleUserMoreMenu = function toggleUserMoreMenu(userId, ev) {
    if (ev) ev.stopPropagation();
    const target = document.querySelector(`.more-menu-popover[data-more-menu="${CSS.escape(userId)}"]`);
    const wasOpen = Boolean(target && target.classList.contains("open"));
    closeUserMoreMenus();
    if (target && !wasOpen) target.classList.add("open");
  };
  document.addEventListener("click", (e) => {
    if (!e.target.closest(".more-menu-wrap")) closeUserMoreMenus();
  });

  window.copyPlainText = async function copyPlainText(text, okMsg) {
    try {
      await writeClipboard(text);
      toast(okMsg);
    } catch {
      toast("剪贴板写入失败，请手动复制", true);
    }
  };

  window.openCreateUserModal = function openCreateUserModal() {
    closeUserMoreMenus();
    S.userModal = { mode: "create", username: "", note: "", quotaVal: "", quotaUnit: "GB", expiresDate: "", disabled: false, error: "" };
    renderPreservingScroll();
    focusWithoutScroll("umUsername");
  };

  window.openEditUserModal = function openEditUserModal(userId) {
    closeUserMoreMenus();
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
    renderPreservingScroll();
  };

  window.closeUserModal = function closeUserModal() {
    S.userModal = null;
    renderPreservingScroll();
  };

  // === UNIFIED KEY MANAGER MODAL (CREATE / MANAGE / RESET) ===
  function updateKeyManagerModalDom() {
    const slot = $("keyManagerModalSlot");
    if (slot) {
      slot.innerHTML = keyManagerModalHtml();
    } else if (S.view === "users") {
      renderPreservingScroll();
    }
  }

  async function fetchUserKeyOnDemand(userId, signal) {
    return await api(`/api/admin/users/${enc(userId)}/key`, signal ? { signal } : {});
  }

  async function resolveModalOrFetchKey(userId) {
    const m = S.keyManagerModal;
    if (m && m.user?.id === userId) {
      if (m.apiKey) return m.apiKey;
      if (m._fetchPromise) {
        const res = await m._fetchPromise;
        if (S.keyManagerModal && S.keyManagerModal.user?.id === userId && S.keyManagerModal.apiKey) {
          return S.keyManagerModal.apiKey;
        }
        if (res && res.apiKey) return res.apiKey;
      }
    }
    const data = await fetchUserKeyOnDemand(userId);
    if (S.keyManagerModal && S.keyManagerModal.user?.id === userId) {
      S.keyManagerModal.apiKey = data.apiKey;
      S.keyManagerModal.loading = false;
    }
    return data.apiKey;
  }

  window.openKeyManagerModal = function openKeyManagerModal(userId, opts = {}) {
    closeUserMoreMenus();
    const u = opts.user || S.adminUsers.find((x) => x.id === userId);
    if (!u || u.role === "admin") return;

    clearKeyManagerState();
    const reqSeq = _kmSeq;
    const mode = opts.mode || "manage";
    const initialKey = opts.initialKey || "";
    const canView = Boolean(initialKey || u.canViewKey);

    const modalState = {
      mode,
      user: { ...u },
      apiKey: initialKey,
      revealed: false,
      loading: !initialKey && canView,
      error: "",
      resetConfirmOpen: false,
      resetBusy: false,
      resetError: "",
      _fetchPromise: null,
    };
    S.keyManagerModal = modalState;
    updateKeyManagerModalDom();

    if (!initialKey && canView) {
      const ctrl = new AbortController();
      _kmController = ctrl;
      const p = fetchUserKeyOnDemand(u.id, ctrl.signal)
        .then((data) => {
          if (reqSeq !== _kmSeq || !S.keyManagerModal || S.keyManagerModal.user.id !== u.id) return null;
          S.keyManagerModal.apiKey = data.apiKey || "";
          S.keyManagerModal.loading = false;
          S.keyManagerModal.error = "";
          if (data.envFilename) S.keyManagerModal.user.envFilename = data.envFilename;
          updateKeyManagerModalDom();
          return data;
        })
        .catch((err) => {
          if (isAbortError(err) || reqSeq !== _kmSeq || !S.keyManagerModal || S.keyManagerModal.user.id !== u.id) return null;
          S.keyManagerModal.loading = false;
          if (err.code === "LEGACY_KEY_NOT_VIEWABLE") {
            S.keyManagerModal.user.canViewKey = false;
            S.keyManagerModal.user.keyDecryptState = "legacy_unencrypted";
          } else {
            S.keyManagerModal.error = err.message || "读取当前密钥失败";
          }
          updateKeyManagerModalDom();
          return null;
        });
      modalState._fetchPromise = p;
    }
  };

  window.closeKeyManagerModal = function closeKeyManagerModal() {
    clearKeyManagerState();
    updateKeyManagerModalDom();
  };

  // Backwards-compatible alias
  window.closeKeyRevealModal = window.closeKeyManagerModal;

  window.toggleKeyManagerReveal = async function toggleKeyManagerReveal() {
    const m = S.keyManagerModal;
    if (!m) return;
    if (m.revealed) {
      m.revealed = false;
      updateKeyManagerModalDom();
      return;
    }
    if (!m.apiKey) {
      const uid = m.user.id;
      const seqSnap = _kmSeq;
      m.loading = true;
      updateKeyManagerModalDom();
      try {
        const keyVal = await resolveModalOrFetchKey(uid);
        if (seqSnap !== _kmSeq || !S.keyManagerModal || S.keyManagerModal.user.id !== uid) return;
        S.keyManagerModal.apiKey = keyVal;
        S.keyManagerModal.loading = false;
        S.keyManagerModal.revealed = true;
        updateKeyManagerModalDom();
      } catch (err) {
        if (seqSnap !== _kmSeq || !S.keyManagerModal || S.keyManagerModal.user.id !== uid) return;
        S.keyManagerModal.loading = false;
        toast(err.message || "读取密钥失败", true);
        updateKeyManagerModalDom();
      }
      return;
    }
    m.revealed = true;
    updateKeyManagerModalDom();
  };

  window.copyKeyManagerKey = async function copyKeyManagerKey() {
    const m = S.keyManagerModal;
    if (!m || !m.user?.id) return;
    try {
      const keyVal = await resolveModalOrFetchKey(m.user.id);
      await writeClipboard(keyVal);
      toast("已复制当前有效完整密钥");
    } catch (err) {
      toast(err.message || "剪贴板写入失败，请手动复制", true);
    }
  };

  window.copyKeyManagerCliConfig = async function copyKeyManagerCliConfig() {
    const m = S.keyManagerModal;
    if (!m || !m.user?.id) return;
    try {
      const keyVal = await resolveModalOrFetchKey(m.user.id);
      await writeClipboard(`DXWP_URL=${location.origin}\nDXWP_API_KEY=${keyVal}\n`);
      toast("已复制 CLI 配置（包含敏感密钥，请妥善保管）");
    } catch (err) {
      toast(err.message || "剪贴板写入失败，请手动复制", true);
    }
  };

  window.openKeyResetConfirm = function openKeyResetConfirm() {
    const m = S.keyManagerModal;
    if (!m || m.resetBusy) return;
    m.resetConfirmOpen = true;
    m.resetError = "";
    updateKeyManagerModalDom();
  };

  window.cancelKeyResetConfirm = function cancelKeyResetConfirm() {
    const m = S.keyManagerModal;
    if (!m || m.resetBusy) return;
    m.resetConfirmOpen = false;
    m.resetError = "";
    updateKeyManagerModalDom();
  };

  window.confirmKeyReset = async function confirmKeyReset() {
    const m = S.keyManagerModal;
    if (!m || m.resetBusy) return;
    const uid = m.user.id;
    const seqSnap = _kmSeq;
    m.resetBusy = true;
    m.resetError = "";
    updateKeyManagerModalDom();
    try {
      const res = await api(`/api/admin/users/${enc(uid)}/reset-key`, { method: "POST", body: "{}" });
      if (seqSnap !== _kmSeq || !S.keyManagerModal || S.keyManagerModal.user.id !== uid) return;
      S.keyManagerModal.mode = "reset";
      S.keyManagerModal.user = { ...res.user, canViewKey: true, keyDecryptState: "ok" };
      S.keyManagerModal.apiKey = res.apiKey;
      S.keyManagerModal.revealed = false;
      S.keyManagerModal.loading = false;
      S.keyManagerModal.error = "";
      S.keyManagerModal.resetConfirmOpen = false;
      S.keyManagerModal.resetBusy = false;
      S.keyManagerModal.resetError = "";
      S.keyManagerModal._fetchPromise = null;
      toast(`已重置「${res.user.username}」的访问密钥`);
      await refreshUsers({ urlMode: "none", preserveFocus: true });
    } catch (err) {
      if (seqSnap !== _kmSeq || !S.keyManagerModal || S.keyManagerModal.user.id !== uid) return;
      S.keyManagerModal.resetBusy = false;
      S.keyManagerModal.resetError = err.message || "重置失败";
      updateKeyManagerModalDom();
    }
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
        renderPreservingScroll();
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
        renderPreservingScroll();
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
        toast(`已创建用户「${res.user.username}」`);
        openKeyManagerModal(res.user.id, { mode: "created", user: res.user, initialKey: res.apiKey });
        await refreshUsers({ urlMode: "none", preserveFocus: true });
      } else {
        await api(`/api/admin/users/${enc(m.id)}`, {
          method: "PATCH",
          body: JSON.stringify({ username, note, quotaBytes, expiresAt, disabled }),
        });
        S.userModal = null;
        toast("用户信息已更新");
        await refreshUsers({ urlMode: "none", preserveFocus: true });
      }
    } catch (err) {
      S.userModal.error = err.message || "保存失败";
      S.userModal.username = username;
      S.userModal.note = note;
      S.userModal.quotaVal = qRaw;
      S.userModal.quotaUnit = qUnit;
      S.userModal.expiresDate = expRaw;
      S.userModal.disabled = disabled;
      renderPreservingScroll();
    }
  };

  window.toggleUserDisabled = async function toggleUserDisabled(userId, nextDisabled) {
    closeUserMoreMenus();
    try {
      await api(`/api/admin/users/${enc(userId)}`, { method: "PATCH", body: JSON.stringify({ disabled: nextDisabled }) });
      toast(nextDisabled ? "已禁用该用户（会话与公开分享已停止）" : "已重新启用该用户");
      await refreshUsers({ urlMode: "none", preserveFocus: true });
    } catch (err) {
      toast(err.message || "状态更新失败", true);
    }
  };

  window.openDeleteUserModal = async function openDeleteUserModal(userId) {
    closeUserMoreMenus();
    try {
      const preview = await api(`/api/admin/users/${enc(userId)}/delete-preview`);
      S.userDeleteModal = { ...preview, confirmed: !preview.requiresConfirm, error: "" };
      renderPreservingScroll();
    } catch (err) {
      toast(err.message || "读取用户信息失败", true);
    }
  };

  window.closeDeleteUserModal = function closeDeleteUserModal() {
    S.userDeleteModal = null;
    renderPreservingScroll();
  };

  window.confirmDeleteUser = async function confirmDeleteUser() {
    const m = S.userDeleteModal;
    if (!m) return;
    if (m.requiresConfirm && !$("udConfirmCheck")?.checked) {
      S.userDeleteModal.error = "请先勾选确认删除该用户的全部文件与目录";
      renderPreservingScroll();
      return;
    }
    try {
      await api(`/api/admin/users/${enc(m.id)}?confirm=1`, { method: "DELETE", body: JSON.stringify({ confirmDeleteData: true }) });
      if (S.keyManagerModal && S.keyManagerModal.user?.id === m.id) clearKeyManagerState();
      S.userDeleteModal = null;
      toast(`已删除用户「${m.username}」及其数据`);
      await refreshUsers({ urlMode: "none", preserveFocus: true });
    } catch (err) {
      S.userDeleteModal.error = err.message || "删除失败";
      renderPreservingScroll();
    }
  };

  function userModalHtml() {
    const m = S.userModal;
    if (!m) return "";
    const title = m.mode === "create" ? "新建普通用户" : `编辑用户：${m.username}`;
    return `<div class="modal-backdrop" onclick="if(event.target===this)closeUserModal()"><form class="modal" id="userFormModal">${modalHeader(title, "closeUserModal()")}${m.error ? `<div class="modal-err" role="alert">${esc(m.error)}</div>` : ""}<label><span>用户名称</span><input id="umUsername" value="${esc(m.username)}" minlength="1" maxlength="48" placeholder="例如 a 或 demo-ai" required></label><label><span>备注（可选）</span><input id="umNote" value="${esc(m.note)}" maxlength="200" placeholder="例如 188 开发机源码归档"></label><label><span>空间限制（留空为不限）</span><span class="field-row"><input id="umQuotaVal" type="number" min="0" step="any" placeholder="不限" value="${esc(m.quotaVal)}"><select id="umQuotaUnit"><option value="GB" ${m.quotaUnit === "GB" ? "selected" : ""}>GB</option><option value="MB" ${m.quotaUnit === "MB" ? "selected" : ""}>MB</option></select></span></label><label><span>有效期截止日期（留空为永久）</span><input id="umExpiresDate" type="date" value="${esc(m.expiresDate)}"></label>${m.role !== "admin" ? `<label class="check-row"><input id="umEnabled" type="checkbox" ${!m.disabled ? "checked" : ""}><span>启用该用户（允许密钥登录与 API 上传）</span></label>` : `<input id="umEnabled" type="checkbox" checked hidden>`}<div class="modal-actions"><button type="button" class="secondary" onclick="closeUserModal()">取消</button><button type="submit" class="primary">${m.mode === "create" ? "创建并生成密钥" : "保存修改"}</button></div></form></div>`;
  }

  function keyManagerModalHtml() {
    const m = S.keyManagerModal;
    if (!m) return "";
    const u = m.user;
    const uid = esc(u.id);
    const envName = safeEnvFilenameForUser(u);

    if (m.resetConfirmOpen) {
      return `<div class="modal-backdrop" id="keyResetConfirmBackdrop" onclick="if(event.target===this&&!S.keyManagerModal?.resetBusy)cancelKeyResetConfirm()"><div class="modal km-modal" id="keyResetConfirmModal" role="dialog" aria-modal="true">${modalHeader("重置访问密钥", "cancelKeyResetConfirm()")}<p class="km-sub">用户：<b>${esc(u.username)}</b> · 角色：普通用户</p>${m.resetError ? `<div class="modal-err" role="alert">${esc(m.resetError)}</div>` : ""}<div class="delete-summary"><div><b>确认重置该用户的登录密钥？</b></div><div>重置后原密钥及原登录会话立即失效，已经配置旧密钥的 AI 客户端需要更新凭据。已有文件及公开分享链接不受影响。</div></div><div class="modal-actions"><button type="button" class="secondary" data-km-action="cancel-reset" ${m.resetBusy ? "disabled" : ""} onclick="cancelKeyResetConfirm()">取消</button><button type="button" class="primary danger-primary" data-km-action="confirm-reset" ${m.resetBusy ? "disabled" : ""} onclick="confirmKeyReset()">${m.resetBusy ? "重置中..." : "确认重置"}</button></div></div></div>`;
    }

    const title = m.mode === "created" ? "用户创建成功" : m.mode === "reset" ? "密钥已重置" : "密钥管理";
    const canView = Boolean(m.apiKey || u.canViewKey);
    const isLegacy = !canView && u.keyDecryptState === "legacy_unencrypted";
    const isMasterKeyErr = !canView && (u.keyDecryptState === "master_key_missing" || u.keyDecryptState === "master_key_mismatch" || S.adminMasterKeyStatus === "missing" || S.adminMasterKeyStatus === "invalid");
    const maskedVal = `${u.apiKeyPrefix || "dxwp_sk_"}••••••••••••••••`;
    const displayVal = m.revealed && m.apiKey ? m.apiKey : maskedVal;

    let noticeHtml = "";
    if (m.mode === "created") {
      noticeHtml = `<div class="km-notice success" data-km-banner="created">用户创建成功。访问密钥可用于网页登录和 API 操作，请妥善保管。</div>`;
    } else if (m.mode === "reset") {
      noticeHtml = `<div class="km-notice success" data-km-banner="reset">密钥已重置，旧密钥与旧会话已失效。访问密钥可用于网页登录和 API 操作，请妥善保管。</div>`;
    } else {
      noticeHtml = `<div class="km-notice" data-km-banner="manage">访问密钥可用于网页登录和 API 操作，请妥善保管。</div>`;
    }

    let keyAreaHtml = "";
    if (canView) {
      keyAreaHtml = `<div class="km-key-row"><div class="km-key-box ${m.revealed && m.apiKey ? "revealed" : "masked"}" id="kmKeyDisplay" data-km-revealed="${m.revealed && m.apiKey ? "1" : "0"}">${esc(displayVal)}</div><button type="button" class="km-toggle-btn" data-km-action="toggle-reveal" ${m.loading ? "disabled" : ""} onclick="toggleKeyManagerReveal()">${svgIcon(m.revealed ? "eyeOff" : "eye")}<span>${m.loading ? "读取中..." : m.revealed ? "隐藏" : "查看"}</span></button></div>`;
    } else if (isLegacy) {
      keyAreaHtml = `<div class="km-notice warn" data-km-legacy="1">当前为历史密钥，暂时无法查看。可补录原密钥或重置后使用完整密钥管理功能。</div>`;
    } else if (isMasterKeyErr) {
      keyAreaHtml = `<div class="km-notice warn" data-km-mkerr="1">加密主密钥缺失或不匹配，当前暂时无法查看或下载该密钥；普通 API 摘要认证仍可正常使用，请先从受限备份恢复服务器主密钥。</div>`;
    } else {
      keyAreaHtml = `<div class="km-notice warn">当前密钥状态暂不可查看，可尝试重置密钥后使用完整密钥管理功能。</div>`;
    }

    const disableKeyActions = !canView ? "disabled" : "";
    const disableReset = isMasterKeyErr ? "disabled" : "";

    return `<div class="modal-backdrop" id="keyManagerBackdrop" onclick="if(event.target===this)closeKeyManagerModal()"><div class="modal km-modal" id="keyManagerModal" data-km-mode="${esc(m.mode)}" data-km-user-id="${uid}" role="dialog" aria-modal="true">${modalHeader(title, "closeKeyManagerModal()")}<p class="km-sub">用户：<b>${esc(u.username)}</b> · 角色：普通用户</p>${noticeHtml}${m.error ? `<div class="modal-err" role="alert">${esc(m.error)}</div>` : ""}${keyAreaHtml}<div class="km-btn-grid"><button type="button" class="primary" data-km-action="copy-key" ${disableKeyActions} onclick="copyKeyManagerKey()">${svgIcon("copy")}<span>复制密钥</span></button><button type="button" class="secondary" data-km-action="download-env" ${disableKeyActions} onclick="downloadUserKeyEnv('${uid}')" title="下载纯密钥文件 ${esc(envName)}（含敏感登录凭据）">${svgIcon("download")}<span>下载 ${esc(envName)}</span></button><button type="button" class="secondary" data-km-action="copy-ai-key" ${disableKeyActions} onclick="copyAiPromptWithKey('${uid}')" title="包含当前有效密钥，请妥善保管">${svgIcon("terminal")}<span>AI 接入（含 Key）</span></button><button type="button" class="secondary" data-km-action="copy-ai-env" onclick="copyAiPromptEnvMode('${uid}')" title="不含明文密钥，配合 ${esc(envName)} 使用">${svgIcon("fileCode")}<span>AI 接入（ENV 文件）</span></button><button type="button" class="secondary" data-km-action="copy-cli-config" ${disableKeyActions} onclick="copyKeyManagerCliConfig()" title="DXWP_URL + DXWP_API_KEY 格式（含敏感密钥）">${svgIcon("fileCode")}<span>复制 CLI 配置</span></button><button type="button" class="secondary" data-km-action="copy-api-url" onclick="copyApiRootUrl()" title="复制 API 根地址（同时作为操作文档入口）">${svgIcon("link")}<span>复制 API 地址</span></button></div><div class="km-footer"><button type="button" class="km-reset-btn" data-km-action="open-reset" ${disableReset} onclick="openKeyResetConfirm()">${svgIcon("key")}<span>重置密钥</span></button><button type="button" class="secondary" data-km-action="close" onclick="closeKeyManagerModal()">关闭</button></div></div></div>`;
  }

  function userDeleteModalHtml() {
    const m = S.userDeleteModal;
    if (!m) return "";
    return `<div class="modal-backdrop" onclick="if(event.target===this)closeDeleteUserModal()"><div class="modal" id="userDeleteModal">${modalHeader(`删除用户：${m.username}`, "closeDeleteUserModal()")}${m.error ? `<div class="modal-err" role="alert">${esc(m.error)}</div>` : ""}<div class="delete-summary"><div>目标用户：<b>${esc(m.username)}</b></div><div>文件数量：<b>${m.fileCount}</b> 个 · 文件夹数量：<b>${m.folderCount}</b> 个</div><div>已用空间：<b>${fmtSize(m.usedBytes)}</b> · 进行中上传：<b>${m.activeUploads}</b> 个</div><div>删除后将立即清空该用户的密钥、登录会话、目录、文件与磁盘实体，且不可恢复。</div></div>${m.requiresConfirm ? `<label class="check-row"><input id="udConfirmCheck" type="checkbox"><span>我已确认彻底删除该用户及其全部数据</span></label>` : ""}<div class="modal-actions"><button type="button" class="secondary" onclick="closeDeleteUserModal()">取消</button><button type="button" class="primary danger-primary" onclick="confirmDeleteUser()">确认删除</button></div></div></div>`;
  }

  function userKeyStatusPillHtml(u) {
    if (u.role === "admin" || !u.hasApiKey) return "";
    if (u.canViewKey) {
      return `<div class="key-status-row"><span class="key-status-pill ok">密钥已设置</span></div>`;
    }
    if (u.keyDecryptState === "legacy_unencrypted") {
      return `<div class="key-status-row"><span class="key-status-pill legacy" title="历史摘要密钥暂不可查看，可在密钥管理中补录或重置">历史密钥</span></div>`;
    }
    if (u.keyDecryptState === "master_key_missing" || u.keyDecryptState === "master_key_mismatch") {
      return `<div class="key-status-row"><span class="key-status-pill warn" title="主密钥缺失或不匹配，查看功能暂不可用">暂不可查看</span></div>`;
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
      <td><div class="user-cell-name"><div><b>${esc(u.username)}</b><span class="role-tag ${isAdminRow ? "" : "user"}">${isAdminRow ? "管理员" : "普通用户"}</span></div><small title="${esc(u.note)}">${esc(u.note || (isAdminRow ? "系统管理员" : "普通用户"))}</small>${userKeyStatusPillHtml(u)}</div></td>
      <td>${u.fileCount}</td>
      <td><b>${fmtSize(u.usedBytes)}</b> / ${quotaText}</td>
      <td><div class="user-cell-name"><small>创建：${fmtDate(u.createdAt)}</small><small>最近：${lastText}</small></div></td>
      <td>${expText}</td>
      <td>${statusBadgeHtml(u.status)}</td>
      <td><div class="user-actions">
        ${!isAdminRow ? `<button type="button" class="act-btn blue" onclick="enterManagedUser('${id}','drive')" title="进入该用户网盘">${svgIcon("drive")}<span>网盘</span></button><button type="button" class="act-btn blue" onclick="enterManagedUser('${id}','imageHost')" title="进入该用户图床">${svgIcon("image")}<span>图床</span></button><button type="button" class="act-btn key-manage" data-key-manage-btn="${id}" onclick="openKeyManagerModal('${id}')" title="查看、复制、下载或重置该用户的访问密钥">${svgIcon("key")}<span>密钥管理</span></button><span class="act-sep"></span><button type="button" class="act-btn" onclick="openEditUserModal('${id}')" title="编辑用户资料、配额及有效期">${svgIcon("rename")}<span>编辑</span></button><button type="button" class="act-btn" onclick="toggleUserDisabled('${id}',${u.disabled ? "false" : "true"})" title="${u.disabled ? "启用用户" : "禁用用户"}">${u.disabled ? "启用" : "禁用"}</button><button type="button" class="act-btn danger" onclick="openDeleteUserModal('${id}')" title="删除用户">${svgIcon("delete")}<span>删除</span></button>` : `<button type="button" class="act-btn" onclick="goDrive()">进入我的网盘</button>`}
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
        <div class="user-card-title">
          <div class="user-card-title-row"><b>${esc(u.username)}</b><span class="role-tag ${isAdminRow ? "" : "user"}">${isAdminRow ? "管理员" : "普通用户"}</span></div>
          ${u.note ? `<div class="user-card-note">${esc(u.note)}</div>` : ""}
          ${userKeyStatusPillHtml(u)}
        </div>
        ${statusBadgeHtml(u.status)}
      </div>
      <div class="user-card-meta">
        <span>文件：${u.fileCount} 个</span>
        <span>空间：${fmtSize(u.usedBytes)} / ${quotaText}</span>
        <span>有效期：${expText}</span>
        <span>最近：${u.lastUsedAt ? fmtShortDate(u.lastUsedAt) : "未使用"}</span>
      </div>
      ${!isAdminRow ? `<div class="user-card-actions">
        <button type="button" onclick="enterManagedUser('${id}','drive')">${svgIcon("drive")}<span>网盘</span></button>
        <button type="button" onclick="enterManagedUser('${id}','imageHost')">${svgIcon("image")}<span>图床</span></button>
        <button type="button" class="blue" data-key-manage-btn="${id}" onclick="openKeyManagerModal('${id}')">${svgIcon("key")}<span>密钥管理</span></button>
        <span class="more-menu-wrap"><button type="button" data-more-menu-btn="${id}" onclick="toggleUserMoreMenu('${id}', event)">${svgIcon("moreHorizontal")}<span>更多</span></button><div class="more-menu-popover" data-more-menu="${id}" role="menu">
          <button type="button" role="menuitem" onclick="openEditUserModal('${id}')">${svgIcon("rename")}<span>编辑用户</span></button>
          <button type="button" role="menuitem" onclick="toggleUserDisabled('${id}',${u.disabled ? "false" : "true"})">${svgIcon("ban")}<span>${u.disabled ? "启用用户" : "禁用用户"}</span></button>
          <div class="more-menu-sep"></div>
          <button type="button" role="menuitem" class="danger" onclick="openDeleteUserModal('${id}')">${svgIcon("delete")}<span>删除用户</span></button>
        </div></span>
      </div>` : ""}
    </article>`;
  }

  function usersView() {
    app.className = "";
    const disk = S.adminDisk;
    const diskPill = disk
      ? `<span class="disk-pill">服务器可上传余量：${fmtSize(disk.diskAvailableForUploadBytes)}（已安全预留 ${fmtSize(disk.diskSafetyReserveBytes)}）</span>`
      : "";
    const mkWarn =
      S.adminMasterKeyStatus === "missing" || S.adminMasterKeyStatus === "invalid"
        ? `<div class="mk-warn-banner" role="alert">检测到加密主密钥缺失或异常：现有普通用户 API 摘要认证仍可正常使用，但管理员查看/复制/新建/重置密钥已暂停，请先从受限备份恢复服务器主密钥。</div>`
        : "";
    app.innerHTML = `<main class="shell"><aside><div class="brand">${brandMarkHtml()}<span><b>${esc(S.siteName)}</b><small>${esc(S.username)}</small></span></div>${navHtml("users")}${quotaWidgetHtml()}<button type="button" class="secondary logout" onclick="logout()">${svgIcon("logOut")}<span>退出登录</span></button></aside><section class="work"><header><div><h1>用户管理</h1><p class="muted">共 ${S.adminUsers.length} 个账户 · 仅管理员可见</p></div><div class="head-actions"><button type="button" class="icon" data-refresh-btn="1" onclick="localRefresh()" title="刷新用户列表" aria-label="刷新用户列表">${svgIcon("refresh")}</button><button type="button" class="primary" onclick="openCreateUserModal()">${svgIcon("userPlus")}<span>新建用户</span></button></div></header>${mkWarn}${S.error ? `<div class="alert"><span>${esc(S.error)}</span></div>` : ""}<section class="users-toolbar"><button type="button" class="primary mobile-create-user" onclick="openCreateUserModal()">${svgIcon("userPlus")}<span>新建用户</span></button><input id="userSearchInput" class="search" placeholder="搜索用户名、备注或密钥前缀..." value="${esc(S.adminSearch)}">${diskPill}</section><div class="users-table-wrap"><table class="users-table"><thead><tr><th>用户与备注</th><th>文件数</th><th>已用 / 配额</th><th>创建与最近使用</th><th>有效期</th><th>状态</th><th>操作</th></tr></thead><tbody>${S.adminUsers.map(userRowHtml).join("")}</tbody></table></div><div class="users-cards">${S.adminUsers.map(userCardHtml).join("")}</div></section>${userModalHtml()}<div id="keyManagerModalSlot">${keyManagerModalHtml()}</div>${userDeleteModalHtml()}<div class="toast" id="appToast" ${S.toast ? "" : "hidden"}>${esc(S.toast)}</div></main>`;
    app.insertAdjacentHTML("afterbegin", drawerHtml("users"));
    document.querySelector(".work>header").insertAdjacentHTML("afterend", mobileHeader("用户管理", `共 ${S.adminUsers.length} 个账户`, "localRefresh()", "users"));

    const searchEl = $("userSearchInput");
    if (searchEl) {
      let timer = null;
      searchEl.oninput = (e) => {
        S.adminSearch = e.target.value;
        clearTimeout(timer);
        timer = setTimeout(() => window.refreshUsers({ urlMode: "replace", preserveFocus: true }), 220);
      };
    }
    const form = $("userFormModal");
    if (form) form.onsubmit = submitUserModal;
    document.onkeydown = (e) => {
      if (e.key !== "Escape") return;
      if (document.querySelector(".more-menu-popover.open")) return closeUserMoreMenus();
      if (document.querySelector(".mobile-drawer.open")) return closeDrawer();
      if (S.keyManagerModal?.resetConfirmOpen) cancelKeyResetConfirm();
      else if (S.userDeleteModal) closeDeleteUserModal();
      else if (S.keyManagerModal) closeKeyManagerModal();
      else if (S.userModal) closeUserModal();
    };
    if (_refreshBusy) setRefreshButtonsBusy(true);
  }

  // === BROWSER RESUMABLE CHUNKED UPLOAD ENGINE (TARGET-USER PINNED) ===
  window.enqueueFiles = function enqueueFiles(files, kind) {
    const targetFolderId = kind === "imageHost" ? S.imageFolder : S.folder;
    const targetUserId = currentTargetUserId();
    const targetUsername = targetUserId && S.managingUser ? S.managingUser.username : "";
    const batch = { policy: null };
    [...files].forEach((file) => {
      const t = {
        id: crypto.randomUUID(),
        name: file.name,
        size: file.size,
        folderId: targetFolderId,
        targetFolderId,
        targetUserId,
        targetUsername,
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
        await api(`/api/drive/uploads/${enc(t.uploadId)}`, { method: "DELETE", targetUserId: t.targetUserId || null });
      } catch {}
      removeResumableEntry(t.uploadId);
    }
    t.status = "cancelled";
    t.message = "已取消";
    delete t.file;
    updateUploadDom();
  };

  async function runChunkedUpload(t) {
    const chunkSize = getChunkSize();
    const tUid = t.targetUserId || null;

    if (!t.uploadId) {
      const fp = `${t.name}|${t.size}|${t.file.lastModified}|${t.folderId}`;
      let policy = t.batch?.policy || "cancel";
      let res;
      try {
        res = await api("/api/drive/uploads", {
          method: "POST",
          targetUserId: tUid,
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
          res = await api("/api/drive/uploads", {
            method: "POST",
            targetUserId: tUid,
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
        accountUserId: S.userId,
        name: t.name,
        totalSize: t.size,
        folderId: t.folderId,
        targetUserId: tUid,
        targetUsername: t.targetUsername || "",
        offset: t.offset,
      });
    } else {
      const cur = await api(`/api/drive/uploads/${enc(t.uploadId)}`, { targetUserId: tUid });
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
        };
        if (tUid) patchHdrs["X-Target-User"] = tUid;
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
          accountUserId: S.userId,
          name: t.name,
          totalSize: t.size,
          folderId: t.folderId,
          targetUserId: tUid,
          targetUsername: t.targetUsername || "",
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

    const done = await api(`/api/drive/uploads/${enc(t.uploadId)}/complete`, {
      method: "POST",
      targetUserId: tUid,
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
    const userPill = t.targetUsername ? `<span class="task-user-pill" title="目标用户：${esc(t.targetUsername)}">${esc(t.targetUsername)}</span>` : "";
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
    return `<article class="task" data-upload-id="${esc(t.uploadId || "")}"><div class="task-head"><span class="task-name">${svgIcon(t.status === "done" ? "check" : t.status === "failed" ? "x" : "uploadCloud")}${userPill}<b title="${esc(t.name)}">${esc(t.name)}</b></span><div class="task-tail"><span class="task-status ${t.status}">${status}</span>${ctrls}</div></div>${t.status === "uploading" || t.status === "paused" ? `<div class="bar"><i style="width:${t.progress}%"></i></div>${meta}` : ""}</article>`;
  };

  // Recovery banner after page refresh for unfinished resumable uploads (strictly scoped to current account + target user!)
  function renderResumeBanners() {
    const container = $("driveUploads");
    if (!container) return;
    const activeIds = new Set(S.uploads.map((x) => x.uploadId).filter(Boolean));
    const curTarget = currentTargetUserId();
    const saved = loadSavedResumable().filter(
      (x) => !activeIds.has(x.uploadId) && (!x.accountUserId || x.accountUserId === S.userId) && (x.targetUserId || null) === curTarget
    );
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
      targetUsername: saved.targetUsername || "",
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
    const saved = loadSavedResumable().find((x) => x.uploadId === uploadId);
    try {
      await api(`/api/drive/uploads/${enc(uploadId)}`, { method: "DELETE", targetUserId: saved?.targetUserId || null });
    } catch {}
    removeResumableEntry(uploadId);
    renderResumeBanners();
    toast("已取消未完成上传并释放预留空间");
  };

  // Guard refreshUploadedTarget against cross-user switches & refresh quota bar
  const _origRefreshUploadedTarget = window.refreshUploadedTarget;
  window.refreshUploadedTarget = async function refreshUploadedTarget(t) {
    const curTarget = currentTargetUserId();
    if ((t.targetUserId || null) !== curTarget) return;
    await _origRefreshUploadedTarget(t);
    refreshQuotaWidgetDom();
  };

  // Start application after all v2.1 overrides are registered!
  window.init();
})();
