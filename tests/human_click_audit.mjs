import fs from "node:fs";
import assert from "node:assert/strict";
import { createRequire } from "node:module";

const require = createRequire(import.meta.url);
const { chromium } = require(process.env.R2_PLAYWRIGHT_PATH || "playwright-core");

const FORBIDDEN_HOSTS = ["wp.68362596.xyz", "mgwp1.68362596.xyz", "43.161.235.65", "149.248.38.208"];
const baseURL = (process.env.R2_TEST_URL || "").replace(/\/+$/, "");
const username = process.env.R2_TEST_USERNAME || "";
const password = process.env.R2_TEST_PASSWORD || "";
const executablePath = process.env.R2_CHROMIUM || "/usr/bin/chromium";
if (!baseURL || !username || !password) throw new Error("missing R2_TEST_URL / R2_TEST_USERNAME / R2_TEST_PASSWORD");
const parsedHost = new URL(baseURL).hostname.toLowerCase();
if (FORBIDDEN_HOSTS.includes(parsedHost)) throw new Error(`ABORTED BY PRODUCTION GUARD: forbidden host ${parsedHost}`);

const PREFIX = "audit_hct_";

const VALID_PNG = Buffer.from(
  "89504e470d0a1a0a0000000d4948445200000001000000010802000000907753de0000000c4944415408d763f8cfc000000301010018dd8db00000000049454e44ae426082",
  "hex"
);
const VALID_GIF = Buffer.from("47494638396101000100800000ffffff00000021f90401000000002c00000000010001000002024401003b", "hex");

const findings = [];
const results = {};
function record(scenario, ok, details = {}) {
  results[scenario] = { ok, ...details };
  console.log(`[RESULT] ${scenario}: ${ok ? "PASS" : "ISSUE"} ${JSON.stringify(details)}`);
}
function bug(id, severity, summary, evidence) {
  findings.push({ id, severity, summary, evidence });
  console.log(`[BUG] ${id} (${severity}): ${summary} | ${JSON.stringify(evidence)}`);
}

const browser = await chromium.launch({ executablePath, headless: true, args: ["--no-sandbox"] });
const context = await browser.newContext({ viewport: { width: 1366, height: 768 }, acceptDownloads: true });
await context.grantPermissions(["clipboard-read", "clipboard-write"], { origin: baseURL });
const page = await context.newPage();

const pageErrors = [];
const consoleErrors = [];
page.on("pageerror", e => pageErrors.push(e.message));
page.on("console", m => { if (m.type() === "error") consoleErrors.push(m.text()); });

async function api(path, opt = {}) {
  return await page.evaluate(async ({ path, opt }) => {
    const h = new Headers(opt.headers || {});
    if (opt.body && typeof opt.body === "string") h.set("content-type", "application/json");
    const cs=decodeURIComponent((document.cookie.match(/(?:^|;\s*)dx_csrf=([^;]+)/)||[])[1]||""); if(cs && !h.has("x-csrf-token")) h.set("x-csrf-token", cs); const r = await fetch(path, { ...opt, headers: h });
    const t = await r.text();
    let d = null;
    try { d = t ? JSON.parse(t) : null; } catch { d = t; }
    return { status: r.status, ok: r.ok, data: d };
  }, { path, opt });
}

async function cleanupAllTestItems() {
  try {
    const foldersRes = await api("/api/drive/folders");
    if (foldersRes.ok) {
      const testFolders = foldersRes.data.filter(f => f.name.startsWith(PREFIX));
      const allFolderIds = ["root", ...testFolders.map(f => f.id)];
      for (const fid of allFolderIds) {
        const filesRes = await api(`/api/drive/files?folderId=${encodeURIComponent(fid)}`);
        if (filesRes.ok) {
          for (const fl of filesRes.data) {
            if (fid !== "root" || fl.name.startsWith(PREFIX)) {
              await api(`/api/drive/files/${encodeURIComponent(fl.id)}`, { method: "DELETE" });
            }
          }
        }
      }
      for (let pass = 0; pass < 6; pass++) {
        const cur = await api("/api/drive/folders");
        if (!cur.ok) break;
        const rem = cur.data.filter(f => f.name.startsWith(PREFIX));
        if (!rem.length) break;
        const parents = new Set(rem.map(f => f.parentId));
        for (const f of rem) {
          if (!parents.has(f.id)) {
            await api(`/api/drive/folders/${encodeURIComponent(f.id)}`, { method: "DELETE" });
          }
        }
      }
    }
    const imgFoldersRes = await api("/api/image-host/folders");
    if (imgFoldersRes.ok) {
      const testImgFolders = imgFoldersRes.data.filter(f => f.name.startsWith(PREFIX));
      const allIds = ["root", ...testImgFolders.map(f => f.id)];
      for (const fid of allIds) {
        const filesRes = await api(`/api/image-host/files?folderId=${encodeURIComponent(fid)}`);
        if (filesRes.ok) {
          for (const fl of filesRes.data) {
            if (fid !== "root" || fl.name.startsWith(PREFIX)) {
              await api(`/api/image-host/files/${encodeURIComponent(fl.id)}`, { method: "DELETE" });
            }
          }
        }
      }
      for (let pass = 0; pass < 6; pass++) {
        const cur = await api("/api/image-host/folders");
        if (!cur.ok) break;
        const rem = cur.data.filter(f => f.name.startsWith(PREFIX));
        if (!rem.length) break;
        const parents = new Set(rem.map(f => f.parentId));
        for (const f of rem) {
          if (!parents.has(f.id)) {
            await api(`/api/image-host/folders/${encodeURIComponent(f.id)}`, { method: "DELETE" });
          }
        }
      }
    }
  } catch (e) {
    console.error("Cleanup error:", e.message);
  }
}

try {
  // === SCENARIO 1: Login, Wrong Password -> Right Password, Refresh, Logout, Desktop Viewports ===
  await page.goto(baseURL, { waitUntil: "networkidle" });
  await page.locator("h1", { hasText: "登录网盘" }).waitFor({ timeout: 10000 });
  await page.fill('input[name="username"]', username);
  await page.fill('input[name="password"]', "wrong_pwd_check_123");
  await page.click('#loginForm button.primary');
  await page.locator(".alert").waitFor({ timeout: 5000 });
  const wrongErr = (await page.locator(".alert").textContent()).trim();

  await page.fill('input[name="username"]', username);
  await page.fill('input[name="password"]', password);
  await page.click('#loginForm button.primary');
  await page.locator("h1", { hasText: "我的网盘" }).waitFor({ timeout: 10000 });
  const staleAlertAfterLogin = await page.locator(".work > .alert").count();
  if (staleAlertAfterLogin > 0) {
    const txt = (await page.locator(".work > .alert").textContent()).trim();
    bug("BUG-LOGIN-STALE-ALERT", "P2", "Stale login error alert persists on Drive dashboard after successful login", { text: txt });
  }
  await page.reload({ waitUntil: "networkidle" });
  await page.locator("h1", { hasText: "我的网盘" }).waitFor({ timeout: 10000 });
  const desktopOverflows = {};
  for (const [w, h] of [[1366, 768], [1440, 900], [1920, 1080]]) {
    await page.setViewportSize({ width: w, height: h });
    const d = await page.evaluate(() => ({ sw: document.documentElement.scrollWidth, cw: document.documentElement.clientWidth }));
    desktopOverflows[`${w}x${h}`] = d.sw > d.cw;
  }
  await page.setViewportSize({ width: 1366, height: 768 });
  await page.click('.shell > aside button.logout');
  await page.locator("h1", { hasText: "登录网盘" }).waitFor({ timeout: 10000 });
  await page.fill('input[name="username"]', username);
  await page.fill('input[name="password"]', password);
  await page.click('#loginForm button.primary');
  await page.locator("h1", { hasText: "我的网盘" }).waitFor({ timeout: 10000 });
  record("S1_Auth_Layout", true, { wrongErr, staleAlertAfterLogin, desktopOverflows });

  await cleanupAllTestItems();
  await page.reload({ waitUntil: "networkidle" });
  await page.locator("h1", { hasText: "我的网盘" }).waitFor({ timeout: 10000 });

  // === SCENARIO 2: Folder creation, multi-level nav, parent row, breadcrumbs, rename, delete ===
  await page.getByRole("button", { name: "新建文件夹" }).click();
  await page.fill("#driveActionName", `${PREFIX}dir_a`);
  await page.click('#driveActionForm button[type="submit"]');
  await page.locator('.drive-folder-group [data-item-type="folder"]', { hasText: `${PREFIX}dir_a` }).waitFor({ timeout: 5000 });

  await page.locator('.drive-folder-group [data-item-type="folder"] .name', { hasText: `${PREFIX}dir_a` }).click();
  await page.locator(".crumbs button", { hasText: `${PREFIX}dir_a` }).waitFor({ timeout: 5000 });
  const emptyDirVisible = await page.locator(".drive-empty").isVisible();
  assert.equal(emptyDirVisible, true, "Empty folder should show empty state");

  await page.getByRole("button", { name: "新建文件夹" }).click();
  await page.fill("#driveActionName", `${PREFIX}sub_1`);
  await page.click('#driveActionForm button[type="submit"]');
  await page.locator('.drive-folder-group [data-item-type="folder"]', { hasText: `${PREFIX}sub_1` }).waitFor({ timeout: 5000 });
  const emptyAfterChild = await page.locator(".drive-empty").isVisible();
  assert.equal(emptyAfterChild, false, "Folder with child should hide empty state");

  await page.locator('.drive-folder-group [data-item-type="folder"] .name', { hasText: `${PREFIX}sub_1` }).click();
  await page.locator(".crumbs button", { hasText: `${PREFIX}sub_1` }).waitFor({ timeout: 5000 });

  await page.getByRole("button", { name: "新建文件夹" }).click();
  await page.fill("#driveActionName", `${PREFIX}grand_1`);
  await page.click('#driveActionForm button[type="submit"]');
  await page.locator('.drive-folder-group [data-item-type="folder"]', { hasText: `${PREFIX}grand_1` }).waitFor({ timeout: 5000 });

  await page.locator('button.name', { hasText: "返回上级目录" }).click();
  await page.locator('.drive-folder-group [data-item-type="folder"]', { hasText: `${PREFIX}sub_1` }).waitFor({ timeout: 5000 });
  await page.locator('.crumbs button', { hasText: "我的网盘" }).click();
  await page.locator('.drive-folder-group [data-item-type="folder"]', { hasText: `${PREFIX}dir_a` }).waitFor({ timeout: 5000 });

  await page.getByRole("button", { name: "新建文件夹" }).click();
  await page.fill("#driveActionName", `${PREFIX}temp_del`);
  await page.click('#driveActionForm button[type="submit"]');
  const tempRow = page.locator('.drive-folder-group [data-item-type="folder"]', { hasText: `${PREFIX}temp_del` });
  await tempRow.waitFor({ timeout: 5000 });
  await tempRow.locator('button[title="重命名"]').click();
  await page.fill("#driveActionName", `${PREFIX}temp_del_renamed`);
  await page.click('#driveActionForm button[type="submit"]');
  const renRow = page.locator('.drive-folder-group [data-item-type="folder"]', { hasText: `${PREFIX}temp_del_renamed` });
  await renRow.waitFor({ timeout: 5000 });
  await renRow.locator('button[title="删除"]').click();
  await page.click('#driveActionForm button[type="submit"]');
  await renRow.waitFor({ state: "detached", timeout: 5000 });
  record("S2_Folder_Navigation", true, { emptyDirVisible, emptyAfterChild });

  // === SCENARIO 3: File Upload ===
  const headerBeforeUpload = (await page.locator(".work > header p.muted").textContent()).trim();
  const f1Path = "/tmp/audit_hct_f1.txt";
  const f2Path = "/tmp/audit_hct_f2.txt";
  const bigPath = "/tmp/audit_hct_big.bin";
  const big2Path = "/tmp/audit_hct_frozen.bin";
  fs.writeFileSync(f1Path, "hello-r2drive-file-1-" + "x".repeat(4096));
  fs.writeFileSync(f2Path, "hello-r2drive-file-2-" + "y".repeat(4096));
  fs.writeFileSync(bigPath, Buffer.alloc(3 * 1024 * 1024, 0x41));
  fs.writeFileSync(big2Path, Buffer.alloc(2 * 1024 * 1024, 0x42));

  await page.setInputFiles("#fileInput", f1Path);
  await page.locator('.drive-file-group [data-item-type="file"]', { hasText: "audit_hct_f1.txt" }).waitFor({ timeout: 10000 });
  const headerAfterUpload = (await page.locator(".work > header p.muted").textContent()).trim();
  if (headerBeforeUpload === headerAfterUpload) {
    bug("BUG-STATS-HEADER-STALE", "P2", "Drive header file count/size does not update after local upload refresh (reloadDriveItems)", {
      before: headerBeforeUpload, after: headerAfterUpload
    });
  }
  const fileInputValAfter = await page.locator("#fileInput").evaluate(el => el.value);
  if (fileInputValAfter !== "") {
    bug("BUG-FILE-INPUT-NOT-RESET", "P2", "Drive #fileInput value is not reset after onchange, preventing re-uploading the same file", {
      value: fileInputValAfter
    });
  }

  await page.evaluate(() => { window.__auditShell = document.querySelector(".shell"); });
  await page.locator("#search").focus();
  await page.locator("#search").fill("audit_hct");
  await page.setInputFiles("#fileInput", [f2Path, bigPath]);
  const searchFocusedDuringUpload = await page.evaluate(() => document.activeElement?.id === "search");
  const shellSameDuringUpload = await page.evaluate(() => document.querySelector(".shell") === window.__auditShell);
  await page.locator("#search").fill("");

  await page.locator('.drive-file-group [data-item-type="file"]', { hasText: "audit_hct_big.bin" }).waitFor({ timeout: 25000 });
  await page.locator('.drive-file-group [data-item-type="file"]', { hasText: "audit_hct_f2.txt" }).waitFor({ timeout: 10000 });

  await page.setInputFiles("#fileInput", big2Path);
  await page.locator('.drive-folder-group [data-item-type="folder"] .name', { hasText: `${PREFIX}dir_a` }).click();
  await page.locator(".crumbs button", { hasText: `${PREFIX}dir_a` }).waitFor({ timeout: 5000 });
  for (let _w = 0; _w < 120; _w++) { if (await page.evaluate(() => S.uploads.every(u => u.status === "done" || u.status === "failed"))) break; await page.waitForTimeout(200); }
  const rootFilesAfterFrozen = (await api("/api/drive/files?folderId=root")).data;
  const dirAId = (await api("/api/drive/folders")).data.find(x => x.name === `${PREFIX}dir_a`).id;
  const dirAFilesAfterFrozen = (await api(`/api/drive/files?folderId=${encodeURIComponent(dirAId)}`)).data;
  const frozenInRoot = rootFilesAfterFrozen.some(f => f.name === "audit_hct_frozen.bin");
  const frozenInDirA = dirAFilesAfterFrozen.some(f => f.name === "audit_hct_frozen.bin");
  assert.equal(frozenInRoot, true, "Frozen upload must land in root");
  assert.equal(frozenInDirA, false, "Frozen upload must NOT land in switched folder");

  await page.evaluate(() => {
    const dt = new DataTransfer();
    dt.items.add(new File(["drag-drop-content"], "audit_hct_dragged.txt", { type: "text/plain" }));
    const drop = document.getElementById("drop");
    drop.dispatchEvent(new DragEvent("dragover", { bubbles: true, cancelable: true, dataTransfer: dt }));
    drop.dispatchEvent(new DragEvent("drop", { bubbles: true, cancelable: true, dataTransfer: dt }));
  });
  await page.locator('.drive-file-group [data-item-type="file"]', { hasText: "audit_hct_dragged.txt" }).waitFor({ timeout: 10000 });
  await page.locator('.crumbs button', { hasText: "我的网盘" }).click();
  await page.locator('.drive-file-group [data-item-type="file"]', { hasText: "audit_hct_f1.txt" }).waitFor({ timeout: 10000 });
  record("S3_Upload_Queue", true, {
    searchFocusedDuringUpload, shellSameDuringUpload, frozenInRoot, frozenInDirA,
    headerBeforeUpload, headerAfterUpload, fileInputValAfter
  });

  // === SCENARIO 4 & 5: File & Folder Management ===
  await page.getByRole("button", { name: "新建文件夹" }).click();
  await page.fill("#driveActionName", `${PREFIX}dir_b`);
  await page.click('#driveActionForm button[type="submit"]');
  await page.locator('.drive-folder-group [data-item-type="folder"]', { hasText: `${PREFIX}dir_b` }).waitFor({ timeout: 5000 });

  const rowF1 = page.locator('.drive-file-group [data-item-type="file"]', { hasText: "audit_hct_f1.txt" });
  const rowF2 = page.locator('.drive-file-group [data-item-type="file"]', { hasText: "audit_hct_f2.txt" });
  await rowF1.locator(".item-select").click();
  await rowF2.locator(".item-select").click();
  assert.equal((await page.locator("#managementBar .selection-count").textContent()).trim(), "已选择 2 项");

  await page.locator("#managementBar button", { hasText: "移动到" }).click();
  await page.locator("#conflictPolicy").waitFor({ timeout: 5000 });
  await page.selectOption("#conflictPolicy", "rename");
  await page.locator(".move-folder", { hasText: `${PREFIX}dir_a` }).click();
  const selectDisplayAfterNav = await page.locator("#conflictPolicy").inputValue();
  const statePolicyAfterNav = await page.evaluate(() => S.moveModal?.conflictPolicy);
  if (selectDisplayAfterNav !== statePolicyAfterNav) {
    bug("BUG-MOVE-CONFLICT-SELECT-DESYNC", "P2", "Move modal <select id='conflictPolicy'> resets display to 'cancel' after navigating folder while S.moveModal.conflictPolicy stays 'rename'", {
      selectDisplay: selectDisplayAfterNav, stateValue: statePolicyAfterNav
    });
  }
  await page.click(".move-modal .primary");
  await page.locator("#appToast", { hasText: "移动完成" }).waitFor({ timeout: 10000 });
  const moveToast = (await page.locator("#appToast").textContent()).trim();

  await page.locator('.drive-folder-group [data-item-type="folder"] .name', { hasText: `${PREFIX}dir_a` }).click();
  await page.locator('.drive-file-group [data-item-type="file"]', { hasText: "audit_hct_f1.txt" }).waitFor({ timeout: 5000 });

  const dlPromise = page.waitForEvent("download");
  await page.locator('.drive-file-group [data-item-type="file"]', { hasText: "audit_hct_f1.txt" }).locator('button[title="下载"]').click();
  const dl = await dlPromise;
  const dlName = dl.suggestedFilename();
  await dl.cancel();

  await page.locator('.drive-file-group [data-item-type="file"]', { hasText: "audit_hct_f1.txt" }).locator('button[title="重命名"]').click();
  await page.fill("#driveActionName", "audit_hct_f1_ren.txt");
  await page.click('#driveActionForm button[type="submit"]');
  await page.locator('.drive-file-group [data-item-type="file"]', { hasText: "audit_hct_f1_ren.txt" }).waitFor({ timeout: 5000 });

  await page.locator('.drive-file-group [data-item-type="file"]', { hasText: "audit_hct_f1_ren.txt" }).locator(".limit-btn").click();
  await page.locator("#limitForm").waitFor({ timeout: 5000 });
  await page.keyboard.press("Escape");
  await page.waitForTimeout(200);
  if (await page.locator("#limitForm").count() > 0) {
    bug("BUG-LIMIT-MODAL-ESCAPE", "P2", "Pressing Escape does not close Download Limit modal (S.limitModal missing in drive() onkeydown)", { stillOpen: true });
    await page.click('#limitForm button.secondary');
  }

  const fileNamesBeforeOrder = await page.locator('.drive-file-group [data-item-type="file"] .name b').allTextContents();
  await page.locator('.drive-file-group [data-item-type="file"]').nth(1).locator('button[title="上移"]').click();
  await page.waitForTimeout(600);
  const fileNamesAfterOrder = await page.locator('.drive-file-group [data-item-type="file"] .name b').allTextContents();
  await page.reload({ waitUntil: "networkidle" });
  await page.locator('.drive-folder-group [data-item-type="folder"] .name', { hasText: `${PREFIX}dir_a` }).click();
  await page.locator('.drive-file-group [data-item-type="file"]', { hasText: "audit_hct_f1_ren.txt" }).waitFor({ timeout: 5000 });
  const fileNamesAfterReload = await page.locator('.drive-file-group [data-item-type="file"] .name b').allTextContents();

  await page.locator('.crumbs button', { hasText: "我的网盘" }).click();
  await page.locator('.drive-folder-group [data-item-type="folder"]', { hasText: `${PREFIX}dir_a` }).locator('button[title="删除"]').click();
  await page.click('#driveActionForm button[type="submit"]');
  await page.locator(".work > .alert").waitFor({ timeout: 5000 });
  const nonEmptyErr = (await page.locator(".work > .alert").textContent()).trim();
  if (await page.locator(".work > .alert button").count()) await page.click(".work > .alert button");

  const folderNamesBefore = await page.locator('.drive-folder-group [data-item-type="folder"] .name b').allTextContents();
  await page.locator('.drive-folder-group [data-item-type="folder"]').nth(1).locator('button[title="上移"]').click();
  await page.waitForTimeout(600);
  const folderNamesAfter = await page.locator('.drive-folder-group [data-item-type="folder"] .name b').allTextContents();

  await page.locator('.drive-folder-group [data-item-type="folder"]', { hasText: `${PREFIX}dir_a` }).locator('button[title="移动"]').click();
  await page.locator(".move-folder", { hasText: `${PREFIX}dir_b` }).click();
  await page.click(".move-modal .primary");
  await page.waitForTimeout(600);
  assert.equal(await page.locator('.drive-folder-group [data-item-type="folder"]', { hasText: `${PREFIX}dir_a` }).count(), 0);

  record("S4_S5_File_Folder_Mgmt", true, {
    dlName, moveToast, nonEmptyErr,
    fileNamesBeforeOrder, fileNamesAfterOrder, fileNamesAfterReload,
    folderNamesBefore, folderNamesAfter
  });

  // === SCENARIO 6: Sharing ===
  await page.locator('.drive-folder-group [data-item-type="folder"] .name', { hasText: `${PREFIX}dir_b` }).click();
  await page.locator('.drive-folder-group [data-item-type="folder"]', { hasText: `${PREFIX}dir_a` }).waitFor({ timeout: 5000 });

  await Promise.all([
    page.waitForResponse((r) => r.url().includes("/public") && r.ok()),
    page.locator('.drive-folder-group [data-item-type="folder"]', { hasText: `${PREFIX}dir_a` }).locator('button[title="分享"]').click(),
  ]);
  await page.waitForTimeout(150);
  const folderShareUrl = await page.evaluate(() => navigator.clipboard.readText());
  assert.match(folderShareUrl, /\/share\/folder\//);

  await page.locator('.drive-folder-group [data-item-type="folder"] .name', { hasText: `${PREFIX}dir_a` }).click();
  const f1RenRow = page.locator('.drive-file-group [data-item-type="file"]', { hasText: "audit_hct_f1_ren.txt" });
  await f1RenRow.waitFor({ timeout: 5000 });
  // v2.1: newly uploaded files & folders default to private; verify & publish explicitly for folder-share child checks
  await Promise.all([
    page.waitForResponse((r) => r.url().includes("/public") && r.ok()),
    f1RenRow.locator('button[title="分享直链"]').click(),
  ]);
  await page.waitForTimeout(150);
  const directUrl = await page.evaluate(() => navigator.clipboard.readText());
  assert.match(directUrl, /\/public\//);
  await f1RenRow.locator('button[title="分享页"]').click();
  await page.waitForTimeout(150);
  const sharePageUrl = await page.evaluate(() => navigator.clipboard.readText());
  assert.match(sharePageUrl, /\/share\//);
  // Publish sibling file & sub_1 inside dir_a so incognito folder share lists >=2 files and sub_1
  const siblingFiles = page.locator('.drive-file-group [data-item-type="file"] button.privacy.private');
  while ((await siblingFiles.count()) > 0) {
    await Promise.all([
      page.waitForResponse((r) => r.url().includes("/public") && r.ok()),
      siblingFiles.first().click(),
    ]);
    await page.waitForTimeout(100);
  }
  const sub1Row = page.locator('.drive-folder-group [data-item-type="folder"]', { hasText: `${PREFIX}sub_1` });
  if ((await sub1Row.locator("button.privacy.private").count()) > 0) {
    await Promise.all([
      page.waitForResponse((r) => r.url().includes("/public") && r.ok()),
      sub1Row.locator("button.privacy.private").click(),
    ]);
    await page.waitForTimeout(100);
  }

  const anonCtx = await browser.newContext({ viewport: { width: 1366, height: 768 }, acceptDownloads: true });
  const anonPage = await anonCtx.newPage();
  const anonPageErrors = [];
  anonPage.on("pageerror", e => anonPageErrors.push(e.message));

  await anonPage.goto(sharePageUrl, { waitUntil: "networkidle" });
  const shareH1 = (await anonPage.locator("h1").textContent()).trim();
  const anonDl1P = anonPage.waitForEvent("download");
  await anonPage.locator('a[download]').click();
  const anonDl1 = await anonDl1P;
  await anonDl1.cancel();

  await anonPage.goto(folderShareUrl, { waitUntil: "networkidle" });
  const dlButtons = anonPage.locator(".download-button");
  const dlBtnCount = await dlButtons.count();
  assert.ok(dlBtnCount >= 2);
  for (let i = 0; i < 2; i++) {
    const p = anonPage.waitForEvent("download");
    await dlButtons.nth(i).click();
    const d = await p;
    await d.cancel();
  }
  await anonPage.locator('ul li a', { hasText: `${PREFIX}sub_1` }).click();
  await anonPage.locator("h1", { hasText: `${PREFIX}sub_1` }).waitFor({ timeout: 5000 });
  await anonPage.locator("a.back").click();
  await anonPage.locator("h1", { hasText: `${PREFIX}dir_a` }).waitFor({ timeout: 5000 });

  await f1RenRow.locator(".privacy").click();
  await page.waitForTimeout(400);
  const privResp = await anonPage.request.get(directUrl);
  const privShareResp = await anonPage.request.get(sharePageUrl);
  assert.equal(privResp.status(), 404);
  assert.equal(privShareResp.status(), 404);

  await f1RenRow.locator(".privacy").click();
  await page.waitForTimeout(400);
  const oldStill404 = (await anonPage.request.get(directUrl)).status();
  assert.equal(oldStill404, 404);
  await anonCtx.close();
  record("S6_Sharing_Incognito", true, {
    shareH1, dlBtnCount, privStatus: privResp.status(), oldStill404, anonPageErrors: anonPageErrors.length
  });

  // === SCENARIO 7: Search ===
  await page.fill("#search", "audit_hct_f1_ren.txt");
  const fullMatchCount = await page.locator('.drive-file-group [data-item-type="file"]:not([hidden])').count();
  await page.fill("#search", "f1_ren");
  const partialMatchCount = await page.locator('.drive-file-group [data-item-type="file"]:not([hidden])').count();
  await page.fill("#search", "sub_1");
  const folderMatchCount = await page.locator('.drive-folder-group [data-item-type="folder"]:not([hidden])').count();
  await page.fill("#search", "definitely_no_such_thing_xyz");
  const searchEmptyVisible = await page.locator(".search-empty").isVisible();
  const dirEmptyDuringNoMatch = await page.locator(".drive-empty").isVisible();
  assert.equal(searchEmptyVisible, true);
  assert.equal(dirEmptyDuringNoMatch, false);
  await page.fill("#search", "audit_hct");
  await page.locator('.drive-file-group [data-item-type="file"]:not([hidden])').first().locator('button[title="上移"]').click();
  const reorderSearchToast = (await page.locator("#appToast").textContent()).trim();
  await page.locator('.crumbs button', { hasText: "我的网盘" }).click();
  await page.locator('.drive-folder-group [data-item-type="folder"]', { hasText: `${PREFIX}dir_b` }).waitFor({ timeout: 10000 });
  assert.equal(await page.locator("#search").inputValue(), "");
  record("S7_Search", true, {
    fullMatchCount, partialMatchCount, folderMatchCount, searchEmptyVisible, dirEmptyDuringNoMatch, reorderSearchToast
  });

  // === SCENARIO 8: Image Host ===
  await page.locator('.shell > aside button', { hasText: "我的图床" }).click();
  await page.locator("h1", { hasText: "我的图床" }).waitFor({ timeout: 5000 });
  const imgHeaderBefore = (await page.locator(".work > header p.muted").textContent()).trim();

  await page.getByRole("button", { name: "新建文件夹" }).click();
  await page.fill("#imageFolderName", `${PREFIX}img_dir`);
  await page.click('#imageFolderForm button.primary');
  await page.locator('.image-folder-group [data-item-type="folder"]', { hasText: `${PREFIX}img_dir` }).waitFor({ timeout: 5000 });

  const img1Path = "/tmp/audit_hct_ok1.png";
  const badImgPath = "/tmp/audit_hct_bad.png";
  const img2Path = "/tmp/audit_hct_ok2.gif";
  fs.writeFileSync(img1Path, VALID_PNG);
  fs.writeFileSync(badImgPath, Buffer.from("NOT_A_REAL_PNG_FILE"));
  fs.writeFileSync(img2Path, VALID_GIF);

  await page.setInputFiles("#imageFileInput", [img1Path, badImgPath, img2Path]);
  for (let _w = 0; _w < 80; _w++) { if (await page.evaluate(() => S.uploads.filter(u => u.kind === "imageHost").every(u => u.status === "done" || u.status === "failed"))) break; await page.waitForTimeout(200); }
  await page.locator('.image-file-group [data-item-type="file"]', { hasText: "audit_hct_ok1.png" }).waitFor({ timeout: 5000 });
  await page.locator('.image-file-group [data-item-type="file"]', { hasText: "audit_hct_ok2.gif" }).waitFor({ timeout: 5000 });
  const badCardExists = await page.locator('.image-file-group [data-item-type="file"]', { hasText: "audit_hct_bad.png" }).count();
  assert.equal(badCardExists, 0);
  const imgHeaderAfter = (await page.locator(".work > header p.muted").textContent()).trim();
  if (imgHeaderBefore === imgHeaderAfter) {
    bug("BUG-IMG-HEADER-STALE", "P2", "Image Host header count ('0 张图片') does not update after upload (reloadImageItems)", {
      before: imgHeaderBefore, after: imgHeaderAfter
    });
  }
  const imgInputValAfter = await page.locator("#imageFileInput").evaluate(el => el.value);
  if (imgInputValAfter !== "") {
    bug("BUG-IMG-INPUT-NOT-RESET", "P2", "Image Host #imageFileInput value is not reset after onchange", { value: imgInputValAfter });
  }
  const silentSError = await page.evaluate(() => S.error);
  if (silentSError) {
    bug("BUG-UPLOAD-SILENT-S-ERROR", "P2", "Failed upload sets S.error silently; next render (e.g. previewing an image) pops up stale red alert banner", {
      silentSError
    });
  }

  await page.locator('.image-file-group [data-item-type="file"]', { hasText: "audit_hct_ok1.png" }).locator("button", { hasText: "预览" }).click();
  await page.locator(".image-preview-modal img").waitFor({ timeout: 5000 });
  const alertPoppedOnPreview = await page.locator(".work > .alert").count();
  await page.click(".image-close");

  await page.locator('.view-toggle button', { hasText: "列表模式" }).click();
  await page.locator(".image-list-row").first().waitFor({ timeout: 5000 });
  assert.equal(await page.evaluate(() => localStorage.getItem("r2_image_view_mode")), "list");
  await page.locator('.view-toggle button', { hasText: "图片模式" }).click();
  await page.locator(".image-card").first().waitFor({ timeout: 5000 });

  const card1 = page.locator('.image-file-group [data-item-type="file"]', { hasText: "audit_hct_ok1.png" });
  await card1.locator("button", { hasText: "复制直链" }).click();
  const cDirect = await page.evaluate(() => navigator.clipboard.readText());
  await card1.locator("button", { hasText: "复制 Markdown" }).click();
  const cMd = await page.evaluate(() => navigator.clipboard.readText());
  await card1.locator("button", { hasText: "复制 HTML" }).click();
  const cHtml = await page.evaluate(() => navigator.clipboard.readText());
  assert.match(cDirect, /\/public\//);
  assert.match(cMd, /^!\[audit_hct_ok1\.png\]\(/);
  assert.match(cHtml, /^<img src="/);

  const imgFallbackToast = await page.evaluate(async () => {
    S.toastPriorityUntil = 0;
    const orig = navigator.clipboard.writeText;
    navigator.clipboard.writeText = () => Promise.reject(new Error("blocked"));
    try {
      const f = S.imageFiles.find(x => x.name === "audit_hct_ok1.png");
      await copyImageFormat(f.id, "direct");
      return document.getElementById("appToast")?.textContent || "";
    } finally {
      navigator.clipboard.writeText = orig;
    }
  });
  if (imgFallbackToast.includes("失败")) {
    bug("BUG-IMG-COPY-NO-FALLBACK", "P2", "copyImageFormat() bypasses writeClipboard() fallback and fails when navigator.clipboard is unavailable/denied", {
      toast: imgFallbackToast
    });
  }

  await card1.locator("button", { hasText: "移动" }).click();
  await page.locator(".move-folder", { hasText: `${PREFIX}img_dir` }).click();
  await page.click(".move-modal .primary");
  await page.waitForTimeout(500);

  await page.locator('.image-file-group [data-item-type="file"]', { hasText: "audit_hct_ok2.gif" }).locator(".image-select").click();
  await page.click("#imageBatchDeleteButton");
  await page.locator(".modal button.danger-primary").click();
  await page.waitForTimeout(500);
  record("S8_Image_Host", true, {
    badCardExists, imgHeaderBefore, imgHeaderAfter, alertPoppedOnPreview, imgFallbackToast
  });

  // === SCENARIO 9: Abnormal Behaviors ===
  await page.locator('.shell > aside button', { hasText: "我的网盘" }).click();
  await page.locator("h1", { hasText: "我的网盘" }).waitFor({ timeout: 5000 });

  await page.getByRole("button", { name: "新建文件夹" }).click();
  await page.fill("#driveActionName", `${PREFIX}dbl_click`);
  await page.evaluate(() => {
    const form = document.getElementById("driveActionForm");
    form.requestSubmit();
    form.requestSubmit();
  });
  await page.waitForTimeout(800);
  const dblCount = await page.locator('.drive-folder-group [data-item-type="folder"]', { hasText: `${PREFIX}dbl_click` }).count();
  if (dblCount > 1) {
    bug("BUG-DOUBLE-SUBMIT-MODAL", "P2", "Rapid double submit in driveActionForm creates duplicate folders because submit button is not disabled during inflight request", {
      createdCount: dblCount
    });
  }

  await page.getByRole("button", { name: "新建文件夹" }).click();
  await page.fill("#driveActionName", "bad/name");
  await page.click('#driveActionForm button[type="submit"]');
  await page.locator(".modal-err, .work > .alert").first().waitFor({ timeout: 5000 });
  const badNameAlert = (await page.locator(".modal-err, .work > .alert").first().textContent()).trim();
  if (await page.locator("#driveActionForm").count()) await page.locator("#driveActionForm button", { hasText: "取消" }).click();
  else if (await page.locator(".work > .alert button").count()) if (await page.locator(".work > .alert button").count()) await page.click(".work > .alert button");

  const patchRootRes = await api("/api/drive/folders/root", { method: "PATCH", body: JSON.stringify({ name: "hack" }) });
  if (patchRootRes.status === 500) {
    bug("BUG-PATCH-ROOT-500", "P1", "PATCH /api/drive/folders/root returns HTTP 500 instead of 400 (missing root guard in rename_folder / set_folder_public / rename_image_host_folder)", {
      status: patchRootRes.status, data: patchRootRes.data
    });
  }
  const patchRootPubRes = await api("/api/drive/folders/root/public", { method: "PATCH", body: JSON.stringify({ isPublic: true }) });
  const patchImgRootRes = await api("/api/image-host/folders/root", { method: "PATCH", body: JSON.stringify({ name: "hack" }) });
  const nonObjJsonRes = await api("/api/drive/folders", { method: "POST", body: JSON.stringify(["not-an-object"]) });
  if (nonObjJsonRes.status === 500) {
    bug("BUG-NON-OBJECT-JSON-500", "P2", "Sending non-object JSON payload (e.g. array) to API returns HTTP 500 instead of 400", {
      status: nonObjJsonRes.status, data: nonObjJsonRes.data
    });
  }
  const nonStrNameRes = await api("/api/drive/folders", { method: "POST", body: JSON.stringify({ name: 12345 }) });
  if (nonStrNameRes.status === 500) {
    bug("BUG-NON-STRING-NAME-500", "P2", "Sending non-string name in JSON returns HTTP 500 instead of 400", {
      status: nonStrNameRes.status, data: nonStrNameRes.data
    });
  }
  const anyFile = (await api("/api/drive/files?folderId=root")).data[0];
  let publicPostStatus = null;
  if (anyFile?.publicUrl) {
    const pubPath = new URL(anyFile.publicUrl).pathname;
    publicPostStatus = (await api(pubPath, { method: "POST" })).status;
    if (publicPostStatus !== 405) {
      bug("BUG-PUBLIC-METHOD-GATE", "P2", "/public/<token> accepts POST instead of returning 405 Method Not Allowed", {
        status: publicPostStatus
      });
    }
  }

  await page.route("**/api/drive/folders", route => route.request().method() === "POST" ? route.abort("failed") : route.continue());
  await page.getByRole("button", { name: "新建文件夹" }).click();
  await page.fill("#driveActionName", `${PREFIX}netfail`);
  await page.click('#driveActionForm button[type="submit"]');
  await page.locator(".modal-err, .work > .alert").first().waitFor({ timeout: 5000 });
  const netFailAlert = (await page.locator(".modal-err, .work > .alert").first().textContent()).trim();
  if (await page.locator("#driveActionForm").count()) await page.locator("#driveActionForm button", { hasText: "取消" }).click();
  await page.unroute("**/api/drive/folders");
  if (await page.locator(".work > .alert button").count()) await page.click(".work > .alert button");
  record("S9_Abnormal_Behaviors", true, {
    dblCount, badNameAlert, patchRootStatus: patchRootRes.status, patchRootPubStatus: patchRootPubRes.status,
    patchImgRootStatus: patchImgRootRes.status, nonObjJsonStatus: nonObjJsonRes.status,
    nonStrNameStatus: nonStrNameRes.status, publicPostStatus, netFailAlert
  });

  // === SCENARIO 10: Mobile Operations (375x812, 390x844, 430x932) ===
  const mobileChecks = {};
  for (const [w, h] of [[375, 812], [390, 844], [430, 932]]) {
    await page.setViewportSize({ width: w, height: h });
    await page.waitForTimeout(200);
    const dims = await page.evaluate(() => ({ sw: document.body.scrollWidth, cw: document.documentElement.clientWidth }));
    await page.click(".mobile-menu-button");
    await page.locator("#mobileDrawer.open").waitFor({ timeout: 5000 });
    await page.locator("#mobileDrawer .nav", { hasText: "我的图床" }).click();
    await page.locator(".mobile-header .mobile-title b", { hasText: "我的图床" }).waitFor({ timeout: 5000 });
    const imgDims = await page.evaluate(() => ({ sw: document.body.scrollWidth, cw: document.documentElement.clientWidth }));

    await page.click(".mobile-menu-button");
    await page.locator("#mobileDrawer.open").waitFor({ timeout: 5000 });
    await page.locator("#mobileDrawer .nav", { hasText: "我的网盘" }).click();
    await page.locator(".mobile-header .mobile-title b", { hasText: "我的网盘" }).waitFor({ timeout: 5000 });

    const firstFile = page.locator('.drive-file-group [data-item-type="file"]').first();
    const moreBtnBox = await firstFile.locator(".mobile-drive-more-button").boundingBox();
    await firstFile.locator(".mobile-drive-more-button").click();
    await page.locator(".drive-more-sheet.open").waitFor({ timeout: 5000 });
    await page.locator(".drive-more-sheet.open button", { hasText: "复制分享页链接" }).click();
    await page.locator("#appToast").getByText("分享页链接已复制").waitFor({ timeout: 5000 });

    // Also test mobile folder Action Sheet & reorder button
    const firstFolder = page.locator('.drive-folder-group [data-item-type="folder"]').first();
    await firstFolder.locator(".mobile-drive-more-button").click();
    await page.locator(".drive-more-sheet.open").waitFor({ timeout: 5000 });
    await page.locator(".drive-more-sheet.open button", { hasText: "复制文件夹分享链接" }).click();
    await page.locator("#appToast").getByText("文件夹分享链接已复制").waitFor({ timeout: 5000 });

    mobileChecks[`${w}x${h}`] = {
      driveOverflow: dims.sw > dims.cw,
      imgOverflow: imgDims.sw > imgDims.cw,
      moreBtnSize: moreBtnBox ? `${Math.round(moreBtnBox.width)}x${Math.round(moreBtnBox.height)}` : null
    };
  }

  await page.setViewportSize({ width: 375, height: 812 });
  await page.click(".mobile-menu-button");
  await page.locator("#mobileDrawer.open").waitFor({ timeout: 5000 });
  await page.click("#mobileDrawer .drawer-logout");
  await page.locator("h1", { hasText: "登录网盘" }).waitFor({ timeout: 5000 });
  const drawerOpenStuckOnLogin = await page.evaluate(() => document.body.classList.contains("drawer-open"));
  if (drawerOpenStuckOnLogin) {
    bug("BUG-MOBILE-LOGOUT-DRAWER-STUCK", "P2", "Logging out from mobile drawer leaves body.drawer-open (overflow:hidden) stuck on the login screen", {
      drawerOpenStuckOnLogin: true
    });
  }
  await page.fill('input[name="username"]', username);
  await page.fill('input[name="password"]', password);
  await page.click('#loginForm button.primary');
  await page.locator(".mobile-header .mobile-title b", { hasText: "我的网盘" }).waitFor({ timeout: 10000 });
  record("S10_Mobile_Operations", true, { mobileChecks, drawerOpenStuckOnLogin });

  console.log("=== SUMMARY ===");
  console.log(JSON.stringify({
    pageErrors,
    consoleErrorsCount: consoleErrors.length,
    bugsCount: findings.length,
    bugs: findings
  }, null, 2));
} finally {
  await cleanupAllTestItems();
  await browser.close();
  for (const p of ["/tmp/audit_hct_f1.txt", "/tmp/audit_hct_f2.txt", "/tmp/audit_hct_big.bin", "/tmp/audit_hct_frozen.bin", "/tmp/audit_hct_ok1.png", "/tmp/audit_hct_bad.png", "/tmp/audit_hct_ok2.gif"]) {
    try { fs.unlinkSync(p); } catch {}
  }
}
