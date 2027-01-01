/**
 * dx-wp v2.1.0-rc.4 Real Chrome 30-Point Acceptance Suite (Sanitized & Parameterized)
 *
 * Required env vars (NEVER hardcode secrets or production hosts):
 *   DXWP_TEST_URL        e.g. https://mgwp.68362596.xyz
 *   DXWP_TEST_ADMIN_USER e.g. r2testadmin
 *   DXWP_TEST_ADMIN_PASS <admin password>
 * Optional env vars:
 *   DXWP_CHROME_PATH     path to chrome.exe / google-chrome
 *   DXWP_PW_MODULE       path to playwright-core module
 *   DXWP_SHOT_DIR        directory to save masked screenshots
 *   DXWP_DL_DIR          temporary download directory
 *   DXWP_RESTART_CMD     optional shell command to restart r2-drive on test server
 */
import assert from "node:assert/strict";
import crypto from "node:crypto";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { spawnSync } from "node:child_process";
import { createRequire } from "node:module";

const require = createRequire(import.meta.url);
const pwPath = process.env.DXWP_PW_MODULE || "playwright-core";
const { chromium } = require(pwPath);

const FORBIDDEN_HOSTS = new Set(["wp.68362596.xyz", "mgwp1.68362596.xyz", "43.161.235.65", "149.248.38.208"]);

function sha12(text) {
  return crypto.createHash("sha256").update(String(text)).digest("hex").slice(0, 12);
}

function assertPureRawKeyBytes(buf, expectedKey, label) {
  assert.ok(buf.length > 0, `[${label}] empty file`);
  assert.ok(!(buf.length >= 3 && buf[0] === 0xef && buf[1] === 0xbb && buf[2] === 0xbf), `[${label}] UTF-8 BOM detected!`);
  const text = buf.toString("utf8");
  assert.equal(text, expectedKey, `[${label}] raw content mismatch`);
  assert.ok(!text.includes("DXWP_API_KEY"), `[${label}] contains DXWP_API_KEY`);
  assert.ok(!text.includes("="), `[${label}] contains '='`);
  assert.ok(!/[\r\n\s]/.test(text), `[${label}] contains whitespace or newline`);
}

async function main() {
  const baseURL = (process.env.DXWP_TEST_URL || "").trim().replace(/\/+$/, "");
  const adminUser = (process.env.DXWP_TEST_ADMIN_USER || "").trim();
  const adminPass = process.env.DXWP_TEST_ADMIN_PASS || "";
  assert.ok(baseURL && adminUser && adminPass, "Missing DXWP_TEST_URL / DXWP_TEST_ADMIN_USER / DXWP_TEST_ADMIN_PASS");
  const host = new URL(baseURL).hostname.toLowerCase();
  if (FORBIDDEN_HOSTS.has(host)) throw new Error(`Refusing to run against forbidden production host: ${host}`);

  const shotDir = process.env.DXWP_SHOT_DIR || path.join(os.tmpdir(), "dxwp-rc4-shots");
  const dlDir = process.env.DXWP_DL_DIR || fs.mkdtempSync(path.join(os.tmpdir(), "dxwp-rc4-dl-"));
  fs.mkdirSync(shotDir, { recursive: true });
  fs.mkdirSync(dlDir, { recursive: true });

  const launchOpts = { headless: process.env.DXWP_HEADLESS === "1", args: ["--window-size=1440,920"] };
  if (process.env.DXWP_CHROME_PATH) launchOpts.executablePath = process.env.DXWP_CHROME_PATH;
  const browser = await chromium.launch(launchOpts);
  const ctx = await browser.newContext({
    viewport: { width: 1440, height: 900 },
    permissions: ["clipboard-read", "clipboard-write"],
    acceptDownloads: true,
  });
  const page = await ctx.newPage();
  const pageErrors = [];
  page.on("pageerror", (e) => pageErrors.push(String(e)));

  async function adminApi(method, apiPath, body = null) {
    return await page.evaluate(
      async ({ method, apiPath, body }) => {
        const cs = decodeURIComponent((document.cookie.match(/(?:^|;\s*)dx_csrf=([^;]+)/) || [])[1] || "");
        const h = new Headers();
        if (body !== null) h.set("content-type", "application/json");
        if (method !== "GET" && cs) h.set("x-csrf-token", cs);
        const r = await fetch(apiPath, { method, headers: h, body: body !== null ? JSON.stringify(body) : undefined });
        const t = await r.text();
        let j = {};
        try {
          j = JSON.parse(t);
        } catch {}
        return { status: r.status, data: j };
      },
      { method, apiPath, body }
    );
  }

  async function downloadEnvViaClick(locator) {
    const dlPromise = page.waitForEvent("download", { timeout: 20000 });
    await locator.click();
    const dl = await dlPromise;
    const suggested = dl.suggestedFilename();
    const dest = path.join(dlDir, `${Date.now()}-${suggested}`);
    await dl.saveAs(dest);
    const bytes = fs.readFileSync(dest);
    fs.unlinkSync(dest);
    return { suggested, bytes };
  }

  const createdIds = [];
  const report = { checks: {}, promptsSanitized: {}, viewports: {}, pageErrors: 0 };

  try {
    // 1. Admin login
    await page.goto(baseURL, { waitUntil: "networkidle" });
    await page.locator('input[name="username"]').fill(adminUser);
    await page.locator('input[name="password"]').fill(adminPass);
    await page.locator("#loginForm button.primary").click();
    await page.getByRole("heading", { name: "我的网盘" }).waitFor({ timeout: 20000 });

    // Clean leftover temp users 'a' or '中文测试' if any (NEVER touch r2testadmin or demo-ai!)
    const u0 = (await adminApi("GET", "/api/admin/users")).data.users || [];
    for (const u of u0) {
      if (u.username === "a" || u.username === "中文测试") {
        await adminApi("DELETE", `/api/admin/users/${encodeURIComponent(u.id)}?confirm=1`);
      }
    }

    // 2. Navigate to 用户管理 & create 1-char ordinary user 'a'
    await page.getByRole("button", { name: "用户管理" }).first().click();
    await page.getByRole("heading", { name: "用户管理" }).waitFor();
    await page.getByRole("button", { name: "新建用户" }).first().click();
    await page.locator("#umUsername").fill("a");
    await page.locator("#umNote").fill("RC4 纯密钥 ENV 验收用户");
    await page.locator('#userFormModal button[type="submit"]').click();
    await page.locator("#keyRevealModal").waitFor();
    await page.locator('#keyRevealModal button:has-text("关闭")').click();
    await page.locator("#keyRevealModal").waitFor({ state: "detached" });

    const uList1 = (await adminApi("GET", "/api/admin/users")).data.users || [];
    const userA = uList1.find((x) => x.username === "a");
    assert.ok(userA, "User 'a' not created!");
    createdIds.push(userA.id);
    const aRow = page.locator('tr[data-user-id]', { hasText: "RC4 纯密钥 ENV 验收用户" });
    await aRow.waitFor();

    // 3-5. View, hide, copy key
    await aRow.locator('button[title="查看密钥"]').click();
    await aRow.locator("[data-key-display].revealed").waitFor();
    const revealedKey = (await aRow.locator("[data-key-display].revealed").textContent()).trim();
    assert.ok(revealedKey.startsWith("dxwp_sk_"));
    await aRow.locator('button[title="隐藏密钥"]').click();
    const maskedText = (await aRow.locator("[data-key-display]").textContent()).trim();
    assert.ok(maskedText.includes("••••") && !maskedText.includes(revealedKey));

    await aRow.locator('button:has-text("复制密钥")').click();
    await page.waitForTimeout(200);
    const copiedKey = (await page.evaluate(() => navigator.clipboard.readText())).trim();
    assert.equal(copiedKey, revealedKey);

    // 6-12. Download a.env & inspect raw bytes (UTF-8 no BOM, single raw key, no variables/spaces/newlines)
    const dl1 = await downloadEnvViaClick(aRow.locator('button[aria-label="下载 ENV"]'));
    assert.equal(dl1.suggested, "a.env", `Expected a.env, got ${dl1.suggested}`);
    assertPureRawKeyBytes(dl1.bytes, copiedKey, "dl1");

    // 15. F5 refresh -> stays on /users -> download a.env #2
    await page.reload({ waitUntil: "networkidle" });
    assert.ok(page.url().includes("/users"));
    await aRow.waitFor();
    const dl2 = await downloadEnvViaClick(aRow.locator('button[aria-label="下载 ENV"]'));
    assert.equal(dl2.suggested, "a.env");
    assertPureRawKeyBytes(dl2.bytes, copiedKey, "dl2_after_f5");

    // 16. Logout & re-login -> download a.env #3
    await page.locator(".shell > aside button.logout").click();
    await page.locator("#loginForm").waitFor({ timeout: 15000 });
    await page.locator('input[name="username"]').fill(adminUser);
    await page.locator('input[name="password"]').fill(adminPass);
    await page.locator("#loginForm button.primary").click();
    await page.getByRole("heading", { name: "我的网盘" }).waitFor();
    await page.getByRole("button", { name: "用户管理" }).first().click();
    await aRow.waitFor();
    const dl3 = await downloadEnvViaClick(aRow.locator('button[aria-label="下载 ENV"]'));
    assertPureRawKeyBytes(dl3.bytes, copiedKey, "dl3_after_relogin");

    // 17-18. Optional service restart -> download a.env #4
    let restartVerified = false;
    if (process.env.DXWP_RESTART_CMD) {
      const r = spawnSync("powershell", ["-NoProfile", "-Command", process.env.DXWP_RESTART_CMD], { encoding: "utf8", timeout: 60000 });
      assert.equal(r.status, 0, `Restart cmd failed: ${r.stderr}`);
      const dl4 = await downloadEnvViaClick(aRow.locator('button[aria-label="下载 ENV"]'));
      assertPureRawKeyBytes(dl4.bytes, copiedKey, "dl4_after_restart");
      restartVerified = true;
    }
    report.checks.p1_to_p18_envDownloadPersistence = {
      ok: true,
      filename: dl1.suggested,
      utf8NoBom: true,
      pureRawKeyOnly: true,
      downloadsMatched: restartVerified ? 4 : 3,
      restartVerified,
      keySha12: sha12(copiedKey),
    };

    // 19-24. Open AI popover menu -> screenshot (ZERO plaintext key visible!) -> copy API, Direct Key prompt, ENV prompt
    await aRow.locator('button[data-ai-menu-btn]').click();
    await aRow.locator(".ai-menu-popover.open").waitFor();
    await page.screenshot({ path: path.join(shotDir, "01_desktop_rc4_users_ai_menu.png") });

    await aRow.locator('.ai-menu-popover button:has-text("复制 API 根地址")').click();
    await page.waitForTimeout(180);
    const copiedApi = (await page.evaluate(() => navigator.clipboard.readText())).trim();
    assert.equal(copiedApi, `${baseURL}/api/v1/`);

    await aRow.locator('button[data-ai-menu-btn]').click();
    await aRow.locator('.ai-menu-popover button:has-text("复制 AI 接入（含 Key")').click();
    await page.waitForTimeout(200);
    const promptKey = (await page.evaluate(() => navigator.clipboard.readText())).replace(/\r\n/g, "\n");
    assert.ok(promptKey.includes(`API：${baseURL}/api/v1/`));
    assert.ok(promptKey.includes(`KEY：${copiedKey}`));
    assert.ok(promptKey.includes("API 地址同时也是网盘操作文档入口"));
    assert.ok(promptKey.includes("文件内没有变量名，只有一行原始 Key"));
    assert.ok(promptKey.endsWith("下面是我的要求：\n"), `Prompt must end with '下面是我的要求：\\n', got: ${JSON.stringify(promptKey.slice(-30))}`);

    await aRow.locator('button[data-ai-menu-btn]').click();
    await aRow.locator('.ai-menu-popover button:has-text("复制 AI 接入（ENV 文件")').click();
    await page.waitForTimeout(200);
    const promptEnv = (await page.evaluate(() => navigator.clipboard.readText())).replace(/\r\n/g, "\n");
    assert.ok(promptEnv.includes(`API：${baseURL}/api/v1/`));
    assert.ok(promptEnv.includes("密钥文件：a.env"));
    assert.ok(!promptEnv.includes(copiedKey), "SECURITY VIOLATION: ENV prompt leaked plaintext key!");
    assert.ok(promptEnv.includes("API 地址同时也是网盘操作文档入口"));
    assert.ok(promptEnv.includes(".env 密钥文件内没有任何变量名，只有一行原始 Key"));
    assert.ok(promptEnv.endsWith("下面是我的要求：\n"));

    report.promptsSanitized.directKeyMode = promptKey.replaceAll(copiedKey, "<REDACTED_API_KEY>");
    report.promptsSanitized.envFileMode = promptEnv;
    report.checks.p19_to_p24_promptsExact = true;

    // 25. Ordinary user cannot access admin /key.env (403)
    const ordCtx = await browser.newContext();
    assert.equal((await ordCtx.request.post(`${baseURL}/api/login/key`, { data: { apiKey: copiedKey }, headers: { Origin: baseURL } })).status(), 200);
    assert.equal((await ordCtx.request.get(`${baseURL}/api/admin/users/${encodeURIComponent(userA.id)}/key.env`)).status(), 403);
    await ordCtx.close();
    report.checks.p25_ordinaryUserCannotDownloadKeyEnv = true;

    // 26. Chinese username -> 中文测试.env
    await page.getByRole("button", { name: "新建用户" }).first().click();
    await page.locator("#umUsername").fill("中文测试");
    await page.locator("#umNote").fill("RC4 中文 ENV 文件名验收");
    await page.locator('#userFormModal button[type="submit"]').click();
    await page.locator("#keyRevealModal").waitFor();
    const zhKey = (await page.locator("#revealedApiKey").textContent()).trim();
    const dlZh = await downloadEnvViaClick(page.locator('#keyRevealModal button:has-text("下载 中文测试.env")'));
    assert.equal(dlZh.suggested, "中文测试.env");
    assertPureRawKeyBytes(dlZh.bytes, zhKey, "dl_zh");
    await page.locator('#keyRevealModal button:has-text("关闭")').click();
    const uList2 = (await adminApi("GET", "/api/admin/users")).data.users || [];
    const zhUser = uList2.find((x) => x.username === "中文测试");
    createdIds.push(zhUser.id);
    report.checks.p26_chineseEnvFilename = { ok: true, filename: dlZh.suggested };

    // 27-29. Upload public shared file under user 'a' -> reset key -> old ENV 401, new ENV 200, public share STILL 200!
    const upForm = new FormData();
    upForm.append("file", new Blob(["rc4-share-survives-reset"]), "share-check.txt");
    const upRes = await ctx.request.post(`${baseURL}/api/v1/upload?path=/rc4chk`, {
      headers: { Authorization: `Bearer ${copiedKey}` },
      multipart: { file: { name: "share-check.txt", mimeType: "text/plain", buffer: Buffer.from("rc4-share-survives-reset") } },
    });
    assert.equal(upRes.status(), 201);
    const fidShare = (await upRes.json()).file.id;
    const shRes = await ctx.request.post(`${baseURL}/api/v1/files/${encodeURIComponent(fidShare)}/share`, {
      headers: { Authorization: `Bearer ${copiedKey}` },
      data: { isPublic: true },
    });
    assert.equal(shRes.status(), 200);
    const pubUrl = (await shRes.json()).file.publicUrl;

    await aRow.locator('button[title*="重置密钥"]').click();
    await page.locator("#resetKeyModal").waitFor();
    await page.locator('#resetKeyModal button:has-text("确认重置密钥")').click();
    await page.locator("#keyRevealModal").waitFor();
    const newKey = (await page.locator("#revealedApiKey").textContent()).trim();
    assert.notEqual(newKey, copiedKey);
    await page.locator('#keyRevealModal button:has-text("关闭")').click();

    const dlNew = await downloadEnvViaClick(aRow.locator('button[aria-label="下载 ENV"]'));
    assertPureRawKeyBytes(dlNew.bytes, newKey, "dl_after_reset");
    assert.equal((await ctx.request.get(`${baseURL}/api/v1/me`, { headers: { Authorization: `Bearer ${copiedKey}` } })).status(), 401);
    assert.equal((await ctx.request.get(`${baseURL}/api/v1/me`, { headers: { Authorization: `Bearer ${newKey}` } })).status(), 200);
    const anonCtx = await browser.newContext();
    assert.equal((await anonCtx.request.get(pubUrl)).status(), 200, "Public share broke after key reset!");
    await anonCtx.close();
    report.checks.p27_to_p29_resetInvalidatesOldEnvAndPreservesShare = true;

    // 30. Desktop (1366/1440/1920) & Mobile (375/390/430) zero-overflow + mobile download ENV + masked screenshot
    for (const vp of [{ width: 1366, height: 768 }, { width: 1440, height: 900 }, { width: 1920, height: 1080 }]) {
      await page.setViewportSize(vp);
      await page.waitForTimeout(120);
      const ov = await page.evaluate(() => document.documentElement.scrollWidth > window.innerWidth + 1);
      assert.equal(ov, false, `Desktop users overflow at ${vp.width}x${vp.height}`);
      report.viewports[`desktop_${vp.width}x${vp.height}`] = { overflow: false };
    }
    const mobCtx = await browser.newContext({ viewport: { width: 390, height: 844 }, hasTouch: true, isMobile: true, acceptDownloads: true });
    const mp = await mobCtx.newPage();
    mp.on("pageerror", (e) => pageErrors.push(String(e)));
    await mp.goto(baseURL, { waitUntil: "networkidle" });
    await mp.locator('input[name="username"]').fill(adminUser);
    await mp.locator('input[name="password"]').fill(adminPass);
    await mp.locator("#loginForm button.primary").click();
    await mp.locator(".mobile-menu-button").waitFor({ timeout: 20000 });
    await mp.goto(`${baseURL}/users`, { waitUntil: "networkidle" });
    await mp.locator(".users-cards").waitFor();
    for (const vp of [{ width: 375, height: 812 }, { width: 390, height: 844 }, { width: 430, height: 932 }]) {
      await mp.setViewportSize(vp);
      await mp.waitForTimeout(120);
      const ov = await mp.evaluate(() => document.documentElement.scrollWidth > window.innerWidth + 1);
      assert.equal(ov, false, `Mobile users overflow at ${vp.width}x${vp.height}`);
      report.viewports[`mobile_${vp.width}x${vp.height}`] = { overflow: false };
    }
    await mp.setViewportSize({ width: 390, height: 844 });
    await mp.screenshot({ path: path.join(shotDir, "02_mobile_390_rc4_users.png") });
    // Verify mobile card ENV download works cleanly too
    const mobCard = mp.locator('.user-card', { hasText: "RC4 纯密钥 ENV 验收用户" });
    const mobDlPromise = mp.waitForEvent("download", { timeout: 15000 });
    await mobCard.locator('button:has-text("下载 ENV")').click();
    const mobDl = await mobDlPromise;
    assert.equal(mobDl.suggestedFilename(), "a.env");
    await mobCtx.close();
    report.checks.p30_mobileLayoutAndDownloadOk = true;

    // Wipe clipboard so no sensitive key stays in Windows clipboard
    await page.evaluate(() => navigator.clipboard.writeText("").catch(() => {}));

    report.pageErrors = pageErrors.length;
    assert.equal(pageErrors.length, 0, `Page errors: ${pageErrors}`);
    console.log(JSON.stringify(report, null, 2));
  } finally {
    for (const id of createdIds) {
      await adminApi("DELETE", `/api/admin/users/${encodeURIComponent(id)}?confirm=1`).catch(() => {});
    }
    await browser.close();
  }
}

main().catch((e) => {
  console.error(e);
  process.exit(1);
});
