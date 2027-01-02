/**
 * dx-wp v2.1.0 Unified Key Manager Modal & Simplified Users List — 34-Point Real Chrome Acceptance
 *
 * Security & Hygiene:
 * - Parameterized via env vars: DXWP_TEST_URL, DXWP_ADMIN_USER, DXWP_ADMIN_PASS, DXWP_SCREENSHOT_DIR, DXWP_RESTART_CMD
 * - Refuses to target frozen production host 43.161.235.65 / wp.68362596.xyz
 * - Never prints passwords, full API keys, cookies, or share tokens to stdout/stderr
 * - Screenshots are ALWAYS captured in masked state (never with plaintext keys revealed)
 */
import fs from "node:fs";
import path from "node:path";
import crypto from "node:crypto";
import { execSync } from "node:child_process";
import { createRequire } from "node:module";

const require = createRequire(import.meta.url);
const { chromium } = require(process.env.PW_MODULE_PATH || "playwright-core");

const BASE_URL = (process.env.DXWP_TEST_URL || "").replace(/\/+$/, "");
const ADMIN_USER = process.env.DXWP_ADMIN_USER || "";
const ADMIN_PASS = process.env.DXWP_ADMIN_PASS || "";
const SHOT_DIR = process.env.DXWP_SCREENSHOT_DIR || path.resolve("./screenshots");
const RESTART_CMD = process.env.DXWP_RESTART_CMD || "";
const CHROME_PATH = process.env.CHROME_EXE || "C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe";
const HEADLESS = process.env.HEADLESS === "1";

if (!BASE_URL || !ADMIN_USER || !ADMIN_PASS) {
  console.error("Missing required env vars: DXWP_TEST_URL, DXWP_ADMIN_USER, DXWP_ADMIN_PASS");
  process.exit(2);
}
const targetHost = new URL(BASE_URL).hostname.toLowerCase();
if (targetHost === "43.161.235.65" || targetHost === "wp.68362596.xyz") {
  console.error("REFUSED: Target URL points to frozen production server 43!");
  process.exit(3);
}

fs.mkdirSync(SHOT_DIR, { recursive: true });
const TMP_DL_DIR = path.join(SHOT_DIR, "_tmp_downloads");
fs.mkdirSync(TMP_DL_DIR, { recursive: true });

const results = [];
const pageErrors = [];
const consoleErrors = [];

function record(id, name, ok, detail = "") {
  results.push({ id, name, ok: Boolean(ok), detail });
  console.log(`[${ok ? "PASS" : "FAIL"}] #${id} ${name}${detail ? " — " + detail : ""}`);
  if (!ok) throw new Error(`Check #${id} failed: ${name} (${detail})`);
}

function normClip(s) {
  return String(s || "").replace(/\r\n/g, "\n");
}

async function readClipboard(page) {
  return normClip(await page.evaluate(() => navigator.clipboard.readText()));
}

async function waitToast(page, regex, timeout = 6000) {
  await page.waitForFunction(
    (pat) => {
      const el = document.getElementById("appToast");
      if (!el || el.hidden) return false;
      return new RegExp(pat).test(el.textContent || "");
    },
    regex.source,
    { timeout }
  );
  return await page.locator("#appToast").textContent();
}

async function adminLogin(page) {
  await page.goto(BASE_URL + "/", { waitUntil: "networkidle" });
  await page.waitForSelector("#loginForm", { timeout: 15000 });
  await page.fill('#loginForm input[name="username"]', ADMIN_USER);
  await page.fill('#loginForm input[name="password"]', ADMIN_PASS);
  await page.click('#loginForm button.primary');
  await page.waitForSelector(".shell", { timeout: 15000 });
}

async function gotoUsers(page) {
  const navBtn = page.locator(".shell > aside .nav", { hasText: "用户管理" });
  if (await navBtn.isVisible().catch(() => false)) {
    await navBtn.click();
  } else {
    await page.goto(BASE_URL + "/users", { waitUntil: "networkidle" });
  }
  await page.waitForSelector(".users-table, .users-cards", { timeout: 15000 });
  await page.waitForTimeout(250);
}

async function createUserViaUi(page, username, note) {
  await page.click('.head-actions button.primary');
  await page.waitForSelector("#userFormModal", { timeout: 8000 });
  await page.fill("#umUsername", username);
  await page.fill("#umNote", note);
  await page.click('#userFormModal button[type="submit"]');
  await page.waitForSelector("#keyManagerModal", { timeout: 10000 });
}

async function deleteUserByUsernameViaApi(page, username) {
  await page.evaluate(async (uname) => {
    const res = await api("/api/admin/users");
    const u = (res.users || []).find((x) => x.username === uname);
    if (!u) return;
    await api(`/api/admin/users/${encodeURIComponent(u.id)}?confirm=1`, {
      method: "DELETE",
      body: JSON.stringify({ confirmDeleteData: true }),
    });
  }, username);
}

async function run() {
  const browser = await chromium.launch({
    executablePath: fs.existsSync(CHROME_PATH) ? CHROME_PATH : undefined,
    headless: HEADLESS,
    args: ["--no-first-run", "--no-default-browser-check"],
  });

  const ctx = await browser.newContext({
    viewport: { width: 1440, height: 900 },
    acceptDownloads: true,
    permissions: ["clipboard-read", "clipboard-write"],
  });
  const page = await ctx.newPage();
  page.on("pageerror", (err) => pageErrors.push(String(err)));
  page.on("console", (msg) => {
    if (msg.type() === "error") consoleErrors.push(msg.text());
  });

  const ts = Date.now().toString(36).slice(-5);
  const userA = `km-a-${ts}`;
  const userB = `km-b-${ts}`;
  const userLong = `km-long-user-layout-verify-${ts}`;
  let userAId = "";
  let userBId = "";
  let keyA1 = "";
  let keyA2 = "";
  let keyB = "";
  let keyANew = "";
  let sharePageUrl = "";
  let shareDirectUrl = "";
  let shareExpectedSha = "";

  try {
    // #1 Admin login
    await adminLogin(page);
    record(1, "管理员登录", true, `logged in as ${ADMIN_USER}`);

    // #2 Users list simplified layout & multi-viewport desktop overflow check
    await gotoUsers(page);
    const layoutAudit = await page.evaluate(() => {
      const hasInlineKeyStrip = document.querySelectorAll(".user-key-strip").length;
      const hasOldAiMenu = document.querySelectorAll(".ai-menu-wrap").length;
      const kmBtns = [...document.querySelectorAll("table.users-table [data-key-manage-btn]")];
      const allHaveText = kmBtns.every((b) => (b.textContent || "").includes("密钥管理") && b.querySelector("svg"));
      const hasIconOnlyReset = [...document.querySelectorAll("table.users-table button")].some((b) =>
        (b.getAttribute("aria-label") || "").includes("重置密钥")
      );
      return { hasInlineKeyStrip, hasOldAiMenu, kmBtnCount: kmBtns.length, allHaveText, hasIconOnlyReset };
    });
    const desktopOverflows = {};
    for (const [w, h] of [[1366, 768], [1440, 900], [1920, 1080]]) {
      await page.setViewportSize({ width: w, height: h });
      await page.waitForTimeout(150);
      desktopOverflows[`${w}x${h}`] = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
    }
    await page.setViewportSize({ width: 1440, height: 900 });
    await page.waitForTimeout(150);
    await page.screenshot({ path: path.join(SHOT_DIR, "users_list_desktop.png"), fullPage: false });
    const noDesktopOverflow = Object.values(desktopOverflows).every((v) => v <= 1);
    record(
      2,
      "用户管理列表简化布局与三桌面分辨率无溢出",
      layoutAudit.hasInlineKeyStrip === 0 &&
        layoutAudit.hasOldAiMenu === 0 &&
        !layoutAudit.hasIconOnlyReset &&
        layoutAudit.allHaveText &&
        noDesktopOverflow,
      JSON.stringify({ ...layoutAudit, desktopOverflows })
    );

    // #3 Create ordinary test user A + #4 Auto-open unified modal
    await createUserViaUi(page, userA, "34点验收测试用户A");
    const createdMeta = await page.evaluate(() => {
      const m = document.getElementById("keyManagerModal");
      const title = m?.querySelector(".modal-head h2, .modal-head h3, h2, h3")?.textContent?.trim() || "";
      const sub = m?.querySelector(".km-sub")?.textContent?.trim() || "";
      const revealed = document.getElementById("kmKeyDisplay")?.getAttribute("data-km-revealed");
      const gridBtns = [...(m?.querySelectorAll(".km-btn-grid button") || [])].map((b) => b.textContent.trim());
      const hasReset = Boolean(m?.querySelector('[data-km-action="open-reset"]'));
      const hasClose = Boolean(m?.querySelector('[data-km-action="close"]'));
      return {
        uid: m?.getAttribute("data-km-user-id") || "",
        mode: m?.getAttribute("data-km-mode") || "",
        title,
        sub,
        revealed,
        gridCount: gridBtns.length,
        hasReset,
        hasClose,
      };
    });
    userAId = createdMeta.uid;
    record(3, "新建普通测试用户", Boolean(userAId), `created ${userA}`);
    record(
      4,
      "创建成功后自动展示统一密钥管理弹窗（默认掩码+6按钮+底部重置）",
      createdMeta.mode === "created" &&
        createdMeta.title.includes("用户创建成功") &&
        createdMeta.sub.includes(userA) &&
        createdMeta.revealed === "0" &&
        createdMeta.gridCount === 6 &&
        createdMeta.hasReset &&
        createdMeta.hasClose,
      JSON.stringify(createdMeta)
    );

    // #5 First copy key
    await page.click('#keyManagerModal [data-km-action="copy-key"]');
    await waitToast(page, /已复制/);
    keyA1 = (await readClipboard(page)).trim();
    record(5, "首次复制密钥", keyA1.startsWith("dxwp_sk_") && keyA1.length >= 24, `len=${keyA1.length}`);

    // #6 Close modal
    await page.click('#keyManagerModal [data-km-action="close"]');
    await page.waitForSelector("#keyManagerModal", { state: "detached", timeout: 5000 });
    const clearedMem = await page.evaluate(() => S.keyManagerModal === null);
    record(6, "关闭弹窗并清理前端明文状态", clearedMem);

    // #7 Re-open via list 「密钥管理」 button -> title must be 「密钥管理」 (NOT 「密钥已重置」), masked by default
    await page.click(`table.users-table [data-key-manage-btn="${userAId}"]`);
    await page.waitForSelector("#keyManagerModal", { timeout: 8000 });
    await page.waitForFunction(() => {
      const btn = document.querySelector('#keyManagerModal [data-km-action="toggle-reveal"]');
      return btn && !btn.disabled;
    });
    const reopenMeta = await page.evaluate(() => {
      const m = document.getElementById("keyManagerModal");
      return {
        mode: m?.getAttribute("data-km-mode"),
        title: m?.querySelector(".modal-head h2, .modal-head h3, h2, h3")?.textContent?.trim() || "",
        revealed: document.getElementById("kmKeyDisplay")?.getAttribute("data-km-revealed"),
        displayText: document.getElementById("kmKeyDisplay")?.textContent?.trim() || "",
      };
    });
    // Capture masked modal screenshot (NEVER plaintext!)
    await page.screenshot({ path: path.join(SHOT_DIR, "key_manager_modal_desktop.png"), fullPage: false });
    record(
      7,
      "列表再次点击「密钥管理」打开统一弹窗（标题正常、默认掩码）",
      reopenMeta.mode === "manage" &&
        reopenMeta.title === "密钥管理" &&
        !reopenMeta.title.includes("重置") &&
        reopenMeta.revealed === "0" &&
        reopenMeta.displayText.includes("••••"),
      `mode=${reopenMeta.mode}, title=${reopenMeta.title}`
    );

    // #8 View & hide existing key
    await page.click('#keyManagerModal [data-km-action="toggle-reveal"]');
    await page.waitForFunction(() => document.getElementById("kmKeyDisplay")?.getAttribute("data-km-revealed") === "1");
    const viewedVal = (await page.locator("#kmKeyDisplay").textContent()).trim();
    await page.click('#keyManagerModal [data-km-action="toggle-reveal"]');
    await page.waitForFunction(() => document.getElementById("kmKeyDisplay")?.getAttribute("data-km-revealed") === "0");
    record(8, "查看与隐藏原有密钥", viewedVal === keyA1, "revealed key matched & hidden cleanly");

    // #9 & #10 Copy again & assert identical
    await page.click('#keyManagerModal [data-km-action="copy-key"]');
    await waitToast(page, /已复制/);
    keyA2 = (await readClipboard(page)).trim();
    record(9, "再次复制密钥", keyA2.startsWith("dxwp_sk_"), `len=${keyA2.length}`);
    record(10, "两次复制密钥完全一致", keyA1 === keyA2, "exact match");

    // #11 & #12 Download <username>.env & verify pure-key UTF-8 no-BOM
    const [dl] = await Promise.all([
      page.waitForEvent("download"),
      page.click('#keyManagerModal [data-km-action="download-env"]'),
    ]);
    const dlName = dl.suggestedFilename();
    const dlPath = path.join(TMP_DL_DIR, dlName);
    await dl.saveAs(dlPath);
    const dlBuf = fs.readFileSync(dlPath);
    const hasBom = dlBuf.length >= 3 && dlBuf[0] === 0xef && dlBuf[1] === 0xbb && dlBuf[2] === 0xbf;
    const dlText = dlBuf.toString("utf8");
    record(11, "下载 用户名.env", dlName === `${userA}.env`, `filename=${dlName}`);
    record(
      12,
      "核实 ENV 为纯密钥（无变量名/引号/BOM/多余换行）",
      !hasBom && dlText === keyA1 && !dlText.includes("=") && !dlText.includes("\n") && !dlText.includes("\r"),
      `bytes=${dlBuf.length}, hasBom=${hasBom}`
    );

    // #13 Copy API URL
    await page.click('#keyManagerModal [data-km-action="copy-api-url"]');
    await waitToast(page, /API/);
    const apiClip = (await readClipboard(page)).trim();
    record(13, "复制 API 地址", apiClip === `${BASE_URL}/api/v1/`, apiClip);

    // #14 Copy CLI config
    await page.click('#keyManagerModal [data-km-action="copy-cli-config"]');
    await waitToast(page, /CLI/);
    const cliClip = await readClipboard(page);
    record(
      14,
      "复制 CLI 配置",
      cliClip === `DXWP_URL=${BASE_URL}\nDXWP_API_KEY=${keyA1}\n`,
      "exact DXWP_URL + DXWP_API_KEY format"
    );

    // #15 Copy AI prompt (with Key)
    await page.click('#keyManagerModal [data-km-action="copy-ai-key"]');
    await waitToast(page, /含敏感 Key/);
    const aiKeyClip = await readClipboard(page);
    record(
      15,
      "复制 AI 接入（含 Key）",
      aiKeyClip.includes(`API：${BASE_URL}/api/v1/`) &&
        aiKeyClip.includes(`KEY：${keyA1}`) &&
        aiKeyClip.endsWith("下面是我的要求：\n"),
      `lines=${aiKeyClip.split("\n").length}`
    );

    // #16 Copy AI prompt (ENV mode, no plaintext key)
    await page.click('#keyManagerModal [data-km-action="copy-ai-env"]');
    await waitToast(page, /ENV 文件模式/);
    const aiEnvClip = await readClipboard(page);
    record(
      16,
      "复制 AI 接入（ENV 文件，不含密钥）",
      aiEnvClip.includes(`API：${BASE_URL}/api/v1/`) &&
        aiEnvClip.includes(`密钥文件：${userA}.env`) &&
        !aiEnvClip.includes(keyA1) &&
        aiEnvClip.endsWith("下面是我的要求：\n"),
      `lines=${aiEnvClip.split("\n").length}`
    );

    await page.click('#keyManagerModal [data-km-action="close"]');
    await page.waitForSelector("#keyManagerModal", { state: "detached" });

    // #17 F5 refresh page -> stay on /users -> reopen & copy key -> unchanged
    await page.reload({ waitUntil: "networkidle" });
    await page.waitForSelector(`table.users-table [data-key-manage-btn="${userAId}"]`, { timeout: 15000 });
    await page.click(`table.users-table [data-key-manage-btn="${userAId}"]`);
    await page.waitForSelector("#keyManagerModal", { timeout: 8000 });
    await page.click('#keyManagerModal [data-km-action="copy-key"]');
    await waitToast(page, /已复制/);
    const keyAfterF5 = (await readClipboard(page)).trim();
    await page.click('#keyManagerModal [data-km-action="close"]');
    record(17, "刷新网页后重新打开密钥管理", keyAfterF5 === keyA1 && page.url().endsWith("/users"), "route & key preserved");

    // #18 Logout & re-login -> reopen & copy -> unchanged
    await page.click(".shell > aside button.logout");
    await page.waitForSelector("#loginForm", { timeout: 10000 });
    await adminLogin(page);
    await gotoUsers(page);
    await page.click(`table.users-table [data-key-manage-btn="${userAId}"]`);
    await page.waitForSelector("#keyManagerModal", { timeout: 8000 });
    await page.click('#keyManagerModal [data-km-action="copy-key"]');
    await waitToast(page, /已复制/);
    const keyAfterRelogin = (await readClipboard(page)).trim();
    await page.click('#keyManagerModal [data-km-action="close"]');
    record(18, "退出登录后重新登录查看原密钥", keyAfterRelogin === keyA1, "key preserved after re-login");

    // #19, #20, #21 Restart 192 r2-drive service & verify key unchanged
    if (RESTART_CMD) {
      execSync(RESTART_CMD, { stdio: "pipe", timeout: 60000 });
      await page.waitForTimeout(1200);
      record(19, "重启 192 的 r2-drive 服务", true, "service restarted");
    } else {
      record(19, "重启 r2-drive 服务（跳过：未配置命令）", true, "skipped");
    }
    await page.reload({ waitUntil: "networkidle" });
    await page.waitForSelector(`table.users-table [data-key-manage-btn="${userAId}"]`, { timeout: 15000 });
    await page.click(`table.users-table [data-key-manage-btn="${userAId}"]`);
    await page.waitForSelector("#keyManagerModal", { timeout: 8000 });
    await page.click('#keyManagerModal [data-km-action="toggle-reveal"]');
    await page.waitForFunction(() => document.getElementById("kmKeyDisplay")?.getAttribute("data-km-revealed") === "1");
    const viewedAfterRestart = (await page.locator("#kmKeyDisplay").textContent()).trim();
    await page.click('#keyManagerModal [data-km-action="toggle-reveal"]');
    await page.click('#keyManagerModal [data-km-action="copy-key"]');
    await waitToast(page, /已复制/);
    const keyAfterRestart = (await readClipboard(page)).trim();
    record(20, "服务重启后再次查看和复制原密钥", viewedAfterRestart === keyA1 && keyAfterRestart === keyA1, "exact match");
    record(21, "原密钥全流程始终保持不变", keyA1 === keyA2 && keyA1 === keyAfterF5 && keyA1 === keyAfterRelogin && keyA1 === keyAfterRestart, "5/5 identical");

    // #22 Click reset -> Cancel -> returns to original Key Manager Modal, zero writes
    await page.click('#keyManagerModal [data-km-action="open-reset"]');
    await page.waitForSelector("#keyResetConfirmModal", { timeout: 5000 });
    const confirmText = await page.locator("#keyResetConfirmModal").textContent();
    await page.click('#keyResetConfirmModal [data-km-action="cancel-reset"]');
    await page.waitForSelector("#keyManagerModal", { timeout: 5000 });
    const backMode = await page.locator("#keyManagerModal").getAttribute("data-km-mode");
    record(
      22,
      "点击重置后取消返回原弹窗且不产生写操作",
      confirmText.includes("确认重置该用户的登录密钥") && backMode === "manage",
      `returned mode=${backMode}`
    );

    // #23 Verify keyA1 still logs in (incognito context), upload a file & create public share link!
    const userCtx = await browser.newContext({ viewport: { width: 1280, height: 800 } });
    const userPage = await userCtx.newPage();
    await userPage.goto(BASE_URL + "/", { waitUntil: "networkidle" });
    await userPage.click('[data-login-tab="key"]');
    await userPage.fill('#keyLoginForm input[name="apiKey"]', keyA1);
    await userPage.click('#keyLoginForm button.primary');
    await userPage.waitForSelector(".shell", { timeout: 15000 });
    // Upload small test file & publish share via user session
    const shareInfo = await userPage.evaluate(async () => {
      const content = "dx-wp v2.1.0 share survival verification payload";
      const fd = new FormData();
      fd.append("folderId", "root");
      fd.append("conflictPolicy", "rename");
      fd.append("file", new Blob([content], { type: "text/plain" }), "share-survive.txt");
      const up = await fetch("/api/upload", {
        method: "POST",
        headers: { "X-CSRF-Token": getCsrfToken() },
        body: fd,
      });
      const file = await up.json();
      const pub = await api(`/api/drive/files/${encodeURIComponent(file.id)}/public`, {
        method: "PATCH",
        body: JSON.stringify({ isPublic: true }),
      });
      return { shareUrl: pub.shareUrl, publicUrl: pub.publicUrl, content };
    });
    sharePageUrl = new URL(shareInfo.shareUrl, BASE_URL).href;
    shareDirectUrl = new URL(shareInfo.publicUrl, BASE_URL).href;
    shareExpectedSha = crypto.createHash("sha256").update(shareInfo.content, "utf8").digest("hex");
    record(23, "取消重置后旧密钥仍可登录并创建分享", Boolean(shareInfo.shareUrl && shareInfo.publicUrl), "user A logged in & published share");

    // #24 Confirm reset -> same modal updates in place (no stacked duplicate modals!)
    await page.click('#keyManagerModal [data-km-action="open-reset"]');
    await page.waitForSelector("#keyResetConfirmModal", { timeout: 5000 });
    await page.click('#keyResetConfirmModal [data-km-action="confirm-reset"]');
    await page.waitForFunction(() => document.getElementById("keyManagerModal")?.getAttribute("data-km-mode") === "reset", { timeout: 10000 });
    const resetState = await page.evaluate(() => ({
      modalCount: document.querySelectorAll("#keyManagerModal").length,
      mode: document.getElementById("keyManagerModal")?.getAttribute("data-km-mode"),
      title: document.querySelector("#keyManagerModal .modal-head h2, #keyManagerModal .modal-head h3, #keyManagerModal h2, #keyManagerModal h3")?.textContent?.trim() || "",
      banner: document.querySelector('[data-km-banner="reset"]')?.textContent?.trim() || "",
    }));
    await page.click('#keyManagerModal [data-km-action="copy-key"]');
    await waitToast(page, /已复制/);
    keyANew = (await readClipboard(page)).trim();
    await page.click('#keyManagerModal [data-km-action="close"]');
    record(
      24,
      "确认重置后原地更新同一弹窗（无叠加）并生成新密钥",
      resetState.modalCount === 1 &&
        resetState.mode === "reset" &&
        resetState.title === "密钥已重置" &&
        resetState.banner.includes("旧密钥与旧会话已失效") &&
        keyANew.startsWith("dxwp_sk_") &&
        keyANew !== keyA1,
      `modalCount=${resetState.modalCount}, title=${resetState.title}`
    );

    // #25 Old key & old session invalid; new key valid
    const oldSessionStatus = await userPage.evaluate(async () => (await fetch("/api/me")).status);
    const oldKeyApiStatus = await userPage.evaluate(
      async (k) => (await fetch("/api/v1/me", { headers: { Authorization: `Bearer ${k}` } })).status,
      keyA1
    );
    const newKeyApiStatus = await userPage.evaluate(
      async (k) => (await fetch("/api/v1/me", { headers: { Authorization: `Bearer ${k}` } })).status,
      keyANew
    );
    await userCtx.close();
    record(
      25,
      "旧密钥与旧会话立即失效、新密钥有效",
      oldSessionStatus === 401 && oldKeyApiStatus === 401 && newKeyApiStatus === 200,
      `oldSession=${oldSessionStatus}, oldKey=${oldKeyApiStatus}, newKey=${newKeyApiStatus}`
    );

    // #26 Public share link & direct download still valid after key reset
    const anonCtx = await browser.newContext();
    const anonRespPage = await anonCtx.request.get(sharePageUrl);
    const anonRespFile = await anonCtx.request.get(shareDirectUrl);
    const dlBody = await anonRespFile.body();
    const actualSha = crypto.createHash("sha256").update(dlBody).digest("hex");
    await anonCtx.close();
    record(
      26,
      "重置密钥后原有分享链接与直链保持正常",
      anonRespPage.status() === 200 && anonRespFile.status() === 200 && actualSha === shareExpectedSha,
      `sharePage=${anonRespPage.status()}, direct=${anonRespFile.status()}, shaMatch=${actualSha === shareExpectedSha}`
    );

    // #27 Repeatedly open/close modal (button, X, Escape) -> zero duplicate bindings
    for (let i = 0; i < 6; i++) {
      await page.click(`table.users-table [data-key-manage-btn="${userAId}"]`);
      await page.waitForSelector("#keyManagerModal", { timeout: 5000 });
      const cnt = await page.locator("#keyManagerModal").count();
      if (cnt !== 1) throw new Error(`Duplicate modal count=${cnt} at iteration ${i}`);
      if (i % 3 === 0) await page.keyboard.press("Escape");
      else if (i % 3 === 1) await page.click('#keyManagerModal .modal-close, #keyManagerModal [data-km-action="close"]');
      else await page.click('#keyManagerModal [data-km-action="close"]');
      await page.waitForSelector("#keyManagerModal", { state: "detached", timeout: 5000 });
    }
    record(27, "多次打开关闭弹窗（按钮/×/Escape）无重复绑定", true, "6 cycles clean");

    // #28 Rapidly switch between User A and User B -> never displays wrong key; also check long username modal
    await createUserViaUi(page, userB, "34点验收测试用户B");
    userBId = await page.locator("#keyManagerModal").getAttribute("data-km-user-id");
    await page.click('#keyManagerModal [data-km-action="copy-key"]');
    await waitToast(page, /已复制/);
    keyB = (await readClipboard(page)).trim();
    await page.click('#keyManagerModal [data-km-action="close"]');

    await createUserViaUi(page, userLong, "长用户名布局检查");
    const longLayout = await page.evaluate(() => {
      const m = document.getElementById("keyManagerModal");
      const envBtn = m?.querySelector('[data-km-action="download-env"]');
      return {
        modalOverflow: m ? m.scrollWidth - m.clientWidth : 999,
        btnWidth: envBtn ? Math.round(envBtn.getBoundingClientRect().width) : 0,
      };
    });
    await page.click('#keyManagerModal [data-km-action="close"]');

    // Rapid switch A -> B -> A
    await page.click(`table.users-table [data-key-manage-btn="${userAId}"]`);
    await page.waitForSelector("#keyManagerModal");
    await page.click('#keyManagerModal [data-km-action="close"]');
    await page.click(`table.users-table [data-key-manage-btn="${userBId}"]`);
    await page.waitForSelector("#keyManagerModal");
    await page.click('#keyManagerModal [data-km-action="copy-key"]');
    await waitToast(page, /已复制/);
    const switchedKeyB = (await readClipboard(page)).trim();
    await page.click('#keyManagerModal [data-km-action="close"]');
    await page.click(`table.users-table [data-key-manage-btn="${userAId}"]`);
    await page.waitForSelector("#keyManagerModal");
    await page.click('#keyManagerModal [data-km-action="copy-key"]');
    await waitToast(page, /已复制/);
    const switchedKeyA = (await readClipboard(page)).trim();
    record(
      28,
      "连续切换用户 A/B 不串键且长用户名弹窗无溢出",
      switchedKeyB === keyB && switchedKeyA === keyANew && keyB !== keyANew && longLayout.modalOverflow <= 1,
      JSON.stringify(longLayout)
    );

    // #29 Clipboard failure does NOT falsely show success toast
    await page.evaluate(() => {
      window.__origWriteText = navigator.clipboard.writeText.bind(navigator.clipboard);
      window.__origExecCmd = document.execCommand.bind(document);
      navigator.clipboard.writeText = () => Promise.reject(new Error("Simulated clipboard denied"));
      document.execCommand = () => false;
    });
    await page.click('#keyManagerModal [data-km-action="copy-key"]');
    const failToast = await waitToast(page, /失败/);
    await page.evaluate(() => {
      navigator.clipboard.writeText = window.__origWriteText;
      document.execCommand = window.__origExecCmd;
    });
    await page.click('#keyManagerModal [data-km-action="close"]');
    record(29, "复制失败不会错误提示成功", /失败/.test(failToast) && !/已复制/.test(failToast), failToast.trim());

    // #30 Ordinary user cannot access admin key endpoints (both via Bearer Key AND via ordinary-user web session)
    const ordCtx = await browser.newContext();
    const ordHdrs = { Authorization: `Bearer ${keyANew}` };
    const privCheck = {
      keyList: (await ordCtx.request.get(`${BASE_URL}/api/admin/users`, { headers: ordHdrs })).status(),
      keyGet: (await ordCtx.request.get(`${BASE_URL}/api/admin/users/${encodeURIComponent(userBId)}/key`, { headers: ordHdrs })).status(),
      keyEnv: (await ordCtx.request.get(`${BASE_URL}/api/admin/users/${encodeURIComponent(userBId)}/key.env`, { headers: ordHdrs })).status(),
    };
    const ordPage = await ordCtx.newPage();
    await ordPage.goto(BASE_URL + "/", { waitUntil: "networkidle" });
    await ordPage.click('[data-login-tab="key"]');
    await ordPage.fill('#keyLoginForm input[name="apiKey"]', keyANew);
    await ordPage.click('#keyLoginForm button.primary');
    await ordPage.waitForSelector(".shell", { timeout: 15000 });
    const ordSessPriv = await ordPage.evaluate(async (uid) => {
      const r1 = await fetch("/api/admin/users");
      const r2 = await fetch(`/api/admin/users/${encodeURIComponent(uid)}/key`);
      const r3 = await fetch(`/api/admin/users/${encodeURIComponent(uid)}/key.env`);
      return { sessList: r1.status, sessKey: r2.status, sessEnv: r3.status };
    }, userBId);
    await ordCtx.close();
    const allPriv = { ...privCheck, ...ordSessPriv };
    const denied = (s) => s === 401 || s === 403;
    record(
      30,
      "普通用户无法访问管理员密钥操作（API Key 与网页会话均拒绝）",
      denied(allPriv.keyList) &&
        denied(allPriv.keyGet) &&
        denied(allPriv.keyEnv) &&
        allPriv.sessList === 403 &&
        allPriv.sessKey === 403 &&
        allPriv.sessEnv === 403,
      JSON.stringify(allPriv)
    );

    // #31 Viewing/copying key during an active upload does NOT interrupt the upload
    const uploadResult = await page.evaluate(
      async ({ key, uid }) => {
        const payload = new Uint8Array(64 * 1024);
        for (let i = 0; i < payload.length; i++) payload[i] = i % 251;
        const init = await fetch("/api/v1/uploads", {
          method: "POST",
          headers: { Authorization: `Bearer ${key}`, "Content-Type": "application/json" },
          body: JSON.stringify({ name: "concurrent-upload.bin", folderId: "root", totalSize: payload.length, chunkSize: 32768 }),
        });
        const initData = await init.json();
        const uploadId = initData.upload.uploadId;
        const p1 = await fetch(`/api/v1/uploads/${encodeURIComponent(uploadId)}`, {
          method: "PATCH",
          headers: { Authorization: `Bearer ${key}`, "Content-Type": "application/offset+octet-stream", "Upload-Offset": "0" },
          body: payload.slice(0, 32768),
        });
        // Meanwhile admin opens Key Manager and reads key!
        openKeyManagerModal(uid);
        await new Promise((r) => setTimeout(r, 200));
        await copyKeyManagerKey();
        const p2 = await fetch(`/api/v1/uploads/${encodeURIComponent(uploadId)}`, {
          method: "PATCH",
          headers: { Authorization: `Bearer ${key}`, "Content-Type": "application/offset+octet-stream", "Upload-Offset": "32768" },
          body: payload.slice(32768),
        });
        const fin = await fetch(`/api/v1/uploads/${encodeURIComponent(uploadId)}/complete`, {
          method: "POST",
          headers: { Authorization: `Bearer ${key}`, "Content-Type": "application/json" },
          body: JSON.stringify({}),
        });
        closeKeyManagerModal();
        return { p1: p1.status, p2: p2.status, fin: fin.status };
      },
      { key: keyANew, uid: userAId }
    );
    record(
      31,
      "上传过程中管理员查看复制密钥不影响上传任务",
      uploadResult.p1 === 200 && uploadResult.p2 === 200 && (uploadResult.fin === 200 || uploadResult.fin === 201),
      JSON.stringify(uploadResult)
    );

    // #32 & #33 Scroll position & search filter preserved on open/close modal
    await page.fill("#userSearchInput", userA);
    await page.waitForTimeout(450);
    const beforeScroll = await page.evaluate(() => window.scrollY);
    await page.click(`table.users-table [data-key-manage-btn="${userAId}"]`);
    await page.waitForSelector("#keyManagerModal");
    await page.click('#keyManagerModal [data-km-action="close"]');
    await page.waitForSelector("#keyManagerModal", { state: "detached" });
    const afterState = await page.evaluate(() => ({
      scrollY: window.scrollY,
      searchVal: document.getElementById("userSearchInput")?.value || "",
      rows: document.querySelectorAll("table.users-table tbody tr").length,
      url: location.pathname + location.search,
    }));
    record(32, "密钥管理完成后返回原用户管理列表位置", Math.abs(afterState.scrollY - beforeScroll) <= 2 && afterState.url.startsWith("/users"), JSON.stringify(afterState));
    record(33, "搜索用户后打开关闭弹窗保持搜索条件", afterState.searchVal === userA && afterState.rows === 1, JSON.stringify(afterState));

    // Clear search for mobile check
    await page.fill("#userSearchInput", "");
    await page.waitForTimeout(450);

    // #34 Mobile touch viewports (375x812, 390x844, 430x932): view, copy, download, more menu, reset cancel
    const mobileOverflows = {};
    for (const [w, h] of [[375, 812], [390, 844], [430, 932]]) {
      await page.setViewportSize({ width: w, height: h });
      await page.waitForTimeout(200);
      mobileOverflows[`${w}x${h}`] = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
    }
    await page.setViewportSize({ width: 390, height: 844 });
    await page.waitForTimeout(200);
    await page.screenshot({ path: path.join(SHOT_DIR, "users_list_mobile.png"), fullPage: false });

    // Open mobile "更多" menu
    await page.click(`.users-cards [data-more-menu-btn="${userAId}"]`);
    const moreOpen = await page.locator(`.users-cards .more-menu-popover[data-more-menu="${userAId}"].open`).isVisible();
    await page.keyboard.press("Escape");

    // Open mobile Key Manager modal
    await page.click(`.users-cards [data-key-manage-btn="${userAId}"]`);
    await page.waitForSelector("#keyManagerModal");
    await page.waitForTimeout(200);
    const mobModalOverflow = await page.evaluate(() => {
      const m = document.getElementById("keyManagerModal");
      return m ? m.scrollWidth - m.clientWidth : 999;
    });
    await page.screenshot({ path: path.join(SHOT_DIR, "key_manager_modal_mobile.png"), fullPage: false });

    // Mobile view, copy, download, reset cancel
    await page.click('#keyManagerModal [data-km-action="toggle-reveal"]');
    const mobRevealed = (await page.locator("#kmKeyDisplay").textContent()).trim();
    await page.click('#keyManagerModal [data-km-action="toggle-reveal"]');
    await page.click('#keyManagerModal [data-km-action="copy-key"]');
    await waitToast(page, /已复制/);
    const mobCopy = (await readClipboard(page)).trim();
    const [mobDl] = await Promise.all([
      page.waitForEvent("download"),
      page.click('#keyManagerModal [data-km-action="download-env"]'),
    ]);
    await mobDl.saveAs(path.join(TMP_DL_DIR, "mob_" + mobDl.suggestedFilename()));
    await page.click('#keyManagerModal [data-km-action="open-reset"]');
    await page.waitForSelector("#keyResetConfirmModal");
    await page.click('#keyResetConfirmModal [data-km-action="cancel-reset"]');
    await page.waitForSelector("#keyManagerModal");
    await page.click('#keyManagerModal [data-km-action="close"]');

    const mobNoOverflow = Object.values(mobileOverflows).every((v) => v <= 1) && mobModalOverflow <= 1;
    record(
      34,
      "移动端（375/390/430）卡片/更多菜单/弹窗查看复制下载及重置取消",
      moreOpen && mobRevealed === keyANew && mobCopy === keyANew && mobNoOverflow,
      JSON.stringify({ mobileOverflows, mobModalOverflow, moreOpen })
    );

    console.log("SUMMARY:", JSON.stringify({ passed: results.filter((r) => r.ok).length, total: results.length, pageErrors: pageErrors.length, consoleErrors: consoleErrors.length }));
    if (pageErrors.length > 0) {
      console.error("PAGE_ERRORS:", pageErrors);
      process.exitCode = 1;
    }
  } finally {
    // Cleanup ONLY ephemeral test users created by this run
    await page.setViewportSize({ width: 1440, height: 900 }).catch(() => {});
    for (const u of [userA, userB, userLong]) {
      await deleteUserByUsernameViaApi(page, u).catch(() => {});
    }
    try {
      fs.rmSync(TMP_DL_DIR, { recursive: true, force: true });
    } catch {}
    await browser.close();
  }
}

run().catch((err) => {
  console.error("FATAL:", err?.message || err);
  process.exit(1);
});
