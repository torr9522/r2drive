import fs from "node:fs";
import crypto from "node:crypto";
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

const sha = buf => crypto.createHash("sha256").update(buf).digest("hex");

const browser = await chromium.launch({ executablePath, headless: true, args: ["--no-sandbox"] });
const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 }, acceptDownloads: true });
await ctx.grantPermissions(["clipboard-read", "clipboard-write"], { origin: baseURL });
const page = await ctx.newPage();
const pageErrors = [];
page.on("pageerror", e => pageErrors.push(e.message));

const createdFileIds = [];
const createdFolderIds = [];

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

try {
  await page.goto(baseURL, { waitUntil: "networkidle" });
  await page.fill('input[name="username"]', username);
  await page.fill('input[name="password"]', password);
  await page.click('#loginForm button.primary');
  await page.locator("h1", { hasText: "我的网盘" }).waitFor({ timeout: 10000 });

  // Create test folder & subfolder + upload test file with Chinese/special chars
  const fRes = await api("/api/drive/folders", { method: "POST", body: JSON.stringify({ name: "r2_accept_folder", parentId: "root" }) });
  assert.equal(fRes.status, 200);
  createdFolderIds.push(fRes.data.id);

  const payload = Buffer.from("round2-share-payload-" + Date.now() + "-" + "A".repeat(2048));
  const expectedSha = sha(payload);
  const origName = "r2_accept_文档 #1 %20 & test.txt";
  const tmpPath = "/tmp/" + origName;
  fs.writeFileSync(tmpPath, payload);

  await page.reload({ waitUntil: "networkidle" });
  await page.locator("h1", { hasText: "我的网盘" }).waitFor({ timeout: 10000 });
  await page.setInputFiles("#fileInput", tmpPath);
  const fileRow = page.locator('.drive-file-group [data-item-type="file"]', { hasText: "r2_accept_文档" });
  await fileRow.waitFor({ timeout: 10000 });
  const fileId = await fileRow.getAttribute("data-item-id");
  createdFileIds.push(fileId);
  try { fs.unlinkSync(tmpPath); } catch {}

  const folderRow = page.locator('.drive-folder-group [data-item-type="folder"]', { hasText: "r2_accept_folder" });
  await folderRow.waitFor({ timeout: 5000 });

  // === PART A: ICON REDESIGN ACCEPTANCE (Desktop 1366, 1440, 1920 + Mobile 375, 390, 430) ===
  const iconReport = { desktop: {}, mobile: {} };
  for (const [w, h] of [[1366, 768], [1440, 900], [1920, 1080]]) {
    await page.setViewportSize({ width: w, height: h });
    await page.waitForTimeout(150);
    const check = await page.evaluate(() => {
      const fRow = document.querySelector('.drive-file-group [data-item-type="file"]');
      const dRow = document.querySelector('.drive-folder-group [data-item-type="folder"]');
      const inspectRow = (row) => {
        const groups = [...row.querySelectorAll(".actions .action-group")];
        const btns = [...row.querySelectorAll(".actions .action-group button")].filter(b => getComputedStyle(b).display !== "none");
        let minW = 999, minH = 999, overlap = false;
        const rects = btns.map(b => b.getBoundingClientRect());
        for (let i = 0; i < rects.length; i++) {
          minW = Math.min(minW, Math.round(rects[i].width));
          minH = Math.min(minH, Math.round(rects[i].height));
          if (i > 0 && rects[i].left < rects[i - 1].right - 0.5) overlap = true;
        }
        const allHaveSvg = btns.every(b => b.querySelector("svg"));
        const allHaveMeta = btns.every(b => b.getAttribute("title") && b.getAttribute("aria-label") && b.getAttribute("data-tip"));
        const shareColor = getComputedStyle(row.querySelector(".action-group-share button")).color;
        const dangerColor = getComputedStyle(row.querySelector(".action-group-danger button")).color;
        const visibleLabels = [...row.querySelectorAll(".actions .action-label")].filter(s => getComputedStyle(s).display !== "none").map(s => s.textContent);
        return { groupCount: groups.length, btnCount: btns.length, minW, minH, overlap, allHaveSvg, allHaveMeta, shareColor, dangerColor, visibleLabels };
      };
      return {
        pageOverflow: document.documentElement.scrollWidth > document.documentElement.clientWidth,
        file: inspectRow(fRow),
        folder: inspectRow(dRow),
      };
    });
    assert.equal(check.pageOverflow, false, `Desktop ${w}x${h} page overflow`);
    assert.equal(check.file.groupCount, 4);
    assert.equal(check.file.btnCount, 8);
    assert.equal(check.folder.groupCount, 4);
    assert.equal(check.folder.btnCount, 6);
    assert.ok(check.file.minW >= 32 && check.file.minH >= 32, `File button too small at ${w}: ${check.file.minW}x${check.file.minH}`);
    assert.ok(check.folder.minW >= 32 && check.folder.minH >= 32, `Folder button too small at ${w}`);
    assert.equal(check.file.overlap, false, `File button overlap at ${w}`);
    assert.equal(check.folder.overlap, false, `Folder button overlap at ${w}`);
    assert.equal(check.file.allHaveSvg, true);
    assert.equal(check.file.allHaveMeta, true);
    assert.equal(check.file.shareColor, "rgb(37, 99, 235)");
    assert.equal(check.file.dangerColor, "rgb(220, 38, 38)");
    if (w >= 1680) assert.ok(check.file.visibleLabels.includes("直链") && check.file.visibleLabels.includes("分享页"));
    iconReport.desktop[`${w}x${h}`] = check;
    if (w === 1440 || w === 1920) {
      await page.screenshot({ path: `/tmp/r2drive_icons_${w}.png` });
    }
  }

  for (const [w, h] of [[375, 812], [390, 844], [430, 932]]) {
    await page.setViewportSize({ width: w, height: h });
    await page.waitForTimeout(150);
    const mCheck = await page.evaluate(() => {
      const fRow = document.querySelector('.drive-file-group [data-item-type="file"]');
      const visBtns = [...fRow.querySelectorAll(".actions button")].filter(b => getComputedStyle(b).display !== "none");
      return {
        overflow: document.body.scrollWidth > document.documentElement.clientWidth,
        visibleBtnCount: visBtns.length,
        titles: visBtns.map(b => b.getAttribute("title")),
        minSize: Math.min(...visBtns.map(b => Math.min(b.getBoundingClientRect().width, b.getBoundingClientRect().height))),
      };
    });
    assert.equal(mCheck.overflow, false, `Mobile ${w}x${h} overflow`);
    assert.equal(mCheck.visibleBtnCount, 4, `Mobile ${w}x${h} should show 4 buttons (move, up, down, more)`);
    assert.ok(mCheck.minSize >= 32, `Mobile button too small: ${mCheck.minSize}`);
    await fileRow.locator(".mobile-drive-more-button").click();
    await page.locator(".drive-more-sheet.open").waitFor({ timeout: 5000 });
    await page.locator(".drive-more-sheet.open button", { hasText: "取消" }).click();
    iconReport.mobile[`${w}x${h}`] = mCheck;
  }

  // === PART B: COMPREHENSIVE SHARE PAGE ACCEPTANCE (Incognito, SHA256, Idempotency, Rename, Move, Private, Folder) ===
  await page.setViewportSize({ width: 1440, height: 900 });
  await fileRow.getByTitle("分享直链").click();
  await page.locator("#appToast").getByText("直链已复制").waitFor({ timeout: 5000 });
  const directUrl = await page.evaluate(() => navigator.clipboard.readText());

  await fileRow.getByTitle("分享页").click();
  await page.locator("#appToast").getByText("分享页链接已复制").waitFor({ timeout: 5000 });
  const shareUrl = await page.evaluate(() => navigator.clipboard.readText());

  const dTok = new URL(directUrl).pathname.split("/")[2];
  const sTok = new URL(shareUrl).pathname.split("/")[2];
  assert.equal(dTok, sTok, "Direct link and share page must use identical token");
  assert.equal(new URL(shareUrl).origin, baseURL);

  // Fresh incognito context (NO admin cookies)
  const anonCtx = await browser.newContext({ viewport: { width: 1366, height: 768 }, acceptDownloads: true });
  const anon = await anonCtx.newPage();
  const anonErrors = [];
  anon.on("pageerror", e => anonErrors.push(e.message));

  // 1. Open share page in incognito & verify metadata + download SHA256
  const sResp = await anon.goto(shareUrl, { waitUntil: "networkidle" });
  assert.equal(sResp.status(), 200);
  assert.equal((await anon.locator("h1").textContent()).trim(), origName);
  const dlHref = await anon.locator("a[download]").getAttribute("href");
  const shareDlBody = await (await anon.request.get(new URL(dlHref, baseURL).href)).body();
  assert.equal(sha(shareDlBody), expectedSha, "Share page download SHA256 mismatch");

  // 2. Direct link & legacy filename path in incognito
  const directDlBody = await (await anon.request.get(directUrl)).body();
  assert.equal(sha(directDlBody), expectedSha, "Direct link download SHA256 mismatch");
  const legacyRes = await anon.request.get(directUrl + "/legacy_old_name.txt");
  assert.equal(legacyRes.status(), 200);
  assert.equal(sha(await legacyRes.body()), expectedSha);

  // 3. Trailing space tolerance
  assert.equal((await anon.request.get(shareUrl + "%20")).status(), 200);

  // 4. Repeated PATCH {isPublic: true} must NOT rotate active token
  const repRes = await api(`/api/drive/files/${encodeURIComponent(fileId)}/public`, { method: "PATCH", body: JSON.stringify({ isPublic: true }) });
  assert.equal(repRes.status, 200);
  assert.equal(repRes.data.shareUrl, shareUrl, "Repeated public PATCH must keep active shareUrl");
  assert.equal((await anon.request.get(shareUrl)).status(), 200);

  // 5. Rename file -> SAME shareUrl still works & shows new filename & exact SHA256
  const renamedName = "r2_accept_已重命名_file.txt";
  const renRes = await api(`/api/drive/files/${encodeURIComponent(fileId)}`, { method: "PATCH", body: JSON.stringify({ name: renamedName }) });
  assert.equal(renRes.status, 200);
  const afterRenPage = await anon.goto(shareUrl, { waitUntil: "networkidle" });
  assert.equal(afterRenPage.status(), 200);
  assert.equal((await anon.locator("h1").textContent()).trim(), renamedName);
  const renDlHref = await anon.locator("a[download]").getAttribute("href");
  assert.equal(sha(await (await anon.request.get(new URL(renDlHref, baseURL).href)).body()), expectedSha);

  // 6. Move file into r2_accept_folder -> SAME shareUrl & directUrl still work + folder share works!
  const moveRes = await api("/api/items/move", {
    method: "POST",
    body: JSON.stringify({ category: "drive", items: [{ type: "file", id: fileId }], folderId: fRes.data.id, conflictPolicy: "cancel" })
  });
  assert.equal(moveRes.status, 200);
  assert.equal((await anon.request.get(shareUrl)).status(), 200);
  assert.equal((await anon.request.get(directUrl)).status(), 200);

  // Folder share page in incognito
  await page.reload({ waitUntil: "networkidle" });
  await page.locator('.drive-folder-group [data-item-type="folder"]', { hasText: "r2_accept_folder" }).getByTitle("分享").click();
  await page.locator("#appToast").getByText("文件夹分享链接已复制").waitFor({ timeout: 5000 });
  const folderShareUrl = await page.evaluate(() => navigator.clipboard.readText());
  const fSharePage = await anon.goto(folderShareUrl, { waitUntil: "networkidle" });
  assert.equal(fSharePage.status(), 200);
  const folderFileDlHref = await anon.locator(".download-button").first().getAttribute("href");
  assert.equal(sha(await (await anon.request.get(new URL(folderFileDlHref, baseURL).href)).body()), expectedSha);

  // 7. Set private -> share page returns friendly HTML 404, direct link returns 404
  assert.equal((await api(`/api/drive/files/${encodeURIComponent(fileId)}/public`, { method: "PATCH", body: JSON.stringify({ isPublic: false }) })).status, 200);
  const privHtmlResp = await anon.goto(shareUrl, { waitUntil: "networkidle" });
  assert.equal(privHtmlResp.status(), 404);
  const privH1 = (await anon.locator("h1").textContent()).trim();
  assert.equal(privH1, "分享链接不存在或已失效");
  assert.equal((await anon.request.get(directUrl)).status(), 404);

  // 8. Re-publish -> brand new token, old shareUrl stays 404, new shareUrl returns 200
  const pubAgain = await api(`/api/drive/files/${encodeURIComponent(fileId)}/public`, { method: "PATCH", body: JSON.stringify({ isPublic: true }) });
  assert.equal(pubAgain.status, 200);
  assert.notEqual(pubAgain.data.shareUrl, shareUrl);
  assert.equal((await anon.request.get(shareUrl)).status(), 404);
  assert.equal((await anon.request.get(pubAgain.data.shareUrl)).status(), 200);

  await anonCtx.close();

  console.log(JSON.stringify({
    status: "PASS",
    tokenSha256Prefix: sha(Buffer.from(dTok)).slice(0, 12),
    iconReport,
    shareChecks: {
      newShare200: true,
      incognitoSha256Match: true,
      legacyPath200: true,
      trailingSpace200: true,
      repeatedPublicIdempotent: true,
      afterRename200: true,
      afterMove200: true,
      folderShare200: true,
      privateFriendlyHtml404: privH1,
      republishNewTokenOld404: true,
    },
    pageErrors: pageErrors.length,
    anonErrors: anonErrors.length,
  }, null, 2));
} finally {
  for (const id of createdFileIds) {
    await api(`/api/drive/files/${encodeURIComponent(id)}`, { method: "DELETE" }).catch(() => {});
  }
  for (const id of createdFolderIds) {
    await api(`/api/drive/folders/${encodeURIComponent(id)}`, { method: "DELETE" }).catch(() => {});
  }
  await browser.close();
}
