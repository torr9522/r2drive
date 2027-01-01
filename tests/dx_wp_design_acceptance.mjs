import assert from "node:assert/strict";
import crypto from "node:crypto";
import { createRequire } from "node:module";

const require = createRequire(import.meta.url);
const { chromium, firefox, webkit } = require(process.env.R2_PLAYWRIGHT_PATH || "playwright-core");

const baseURL = process.env.R2_TEST_URL;
const username = process.env.R2_TEST_USERNAME;
const password = process.env.R2_TEST_PASSWORD;
const executablePath = process.env.R2_CHROMIUM || "/usr/bin/chromium";
const runCrossBrowser = process.env.R2_CROSS_BROWSER !== "0";

if (!baseURL || !username || !password) throw new Error("missing R2_TEST_URL / R2_TEST_USERNAME / R2_TEST_PASSWORD");

async function loginPage(page) {
  await page.goto(baseURL, { waitUntil: "networkidle" });
  const title = await page.title();
  assert.equal(title, "dx-wp", `expected title dx-wp, got ${title}`);
  await page.fill('input[name="username"]', username);
  await page.fill('input[name="password"]', password);
  await page.locator("form.card button.primary").click();
  await page.getByRole("heading", { name: "我的网盘" }).waitFor();
}

async function csrfHeader(ctx) {
  const cookies = await ctx.cookies(baseURL);
  const c = cookies.find((x) => x.name === "dx_csrf");
  return c ? { "X-CSRF-Token": decodeURIComponent(c.value) } : {};
}

async function apiJson(ctx, method, path, body) {
  const hdrs = { ...(await csrfHeader(ctx)), ...(body ? { "Content-Type": "application/json" } : {}) };
  const res = await ctx.request.fetch(`${baseURL}${path}`, {
    method,
    headers: hdrs,
    data: body ? JSON.stringify(body) : undefined,
  });
  return { status: res.status(), text: await res.text() };
}

async function main() {
  const prefix = `dxwp-acc-${Date.now()}`;
  const createdFiles = [];
  const createdFolders = [];
  const browser = await chromium.launch({ executablePath, headless: true, args: ["--no-sandbox"] });
  const context = await browser.newContext({ viewport: { width: 1440, height: 900 }, permissions: ["clipboard-read", "clipboard-write"] });
  const page = await context.newPage();
  const pageErrors = [];
  page.on("pageerror", (e) => pageErrors.push(String(e)));

  try {
    // 1. Brand & favicon check
    const statusRes = await context.request.get(`${baseURL}/api/status`);
    assert.equal(statusRes.status(), 200);
    const statusJson = await statusRes.json();
    assert.equal(statusJson.siteName, "dx-wp");
    const favRes = await context.request.get(`${baseURL}/favicon.svg`);
    assert.equal(favRes.status(), 200);
    assert.match(await favRes.text(), /<svg/);

    await loginPage(page);
    const sidebarBrand = await page.locator(".shell > aside .brand b").textContent();
    assert.equal(sidebarBrand.trim(), "dx-wp");

    // 2. Responsive breakpoints & single-header check (19 viewports)
    const desktopWidths = [768, 919, 920, 921, 922, 1024, 1280, 1366, 1440, 1536, 1679, 1680, 1920, 2560];
    for (const w of desktopWidths) {
      await page.setViewportSize({ width: w, height: 900 });
      await page.waitForTimeout(40);
      const st = await page.evaluate(() => {
        const d = document.querySelector(".work > header:not(.mobile-header)");
        const m = document.querySelector(".work > header.mobile-header");
        const vis = (el) => !!el && getComputedStyle(el).display !== "none" && el.getBoundingClientRect().height > 0;
        return { d: vis(d), m: vis(m), overflow: document.documentElement.scrollWidth > window.innerWidth + 1 };
      });
      assert.equal(st.overflow, false, `overflow at width ${w}`);
      if (w <= 920) {
        assert.equal(st.d, false, `desktop header visible at ${w}`);
        assert.equal(st.m, true, `mobile header hidden at ${w}`);
      } else {
        assert.equal(st.d, true, `desktop header hidden at ${w}`);
        assert.equal(st.m, false, `mobile header visible at ${w}`);
      }
    }
    for (const [w, h] of [[320, 568], [360, 800], [375, 812], [390, 844], [430, 932]]) {
      await page.setViewportSize({ width: w, height: h });
      await page.waitForTimeout(40);
      const overflow = await page.evaluate(() => document.documentElement.scrollWidth > window.innerWidth + 1);
      assert.equal(overflow, false, `mobile overflow at ${w}x${h}`);
    }
    await page.setViewportSize({ width: 1440, height: 900 });

    // 3. Create fixture file + folder for small-limit precision & anonymous share flow
    const payload = Buffer.from(`dx-wp acceptance payload ${prefix}\n`, "utf-8");
    const expectedSha = crypto.createHash("sha256").update(payload).digest("hex");
    const upRes = await context.request.post(`${baseURL}/api/upload`, {
      headers: await csrfHeader(context),
      multipart: { folderId: "root", file: { name: `${prefix}.txt`, mimeType: "text/plain", buffer: payload } },
    });
    assert.ok(upRes.status() === 200 || upRes.status() === 201, `upload status ${upRes.status()}`);
    const upData = await upRes.json(); const fileItem = upData.file || upData;
    createdFiles.push(fileItem.id);

    const dirRes = await apiJson(context, "POST", "/api/drive/folders", { name: `${prefix}-dir`, parentId: "root" });
    assert.ok(dirRes.status === 200 || dirRes.status === 201, `folder status ${dirRes.status}`);
    const dirData = JSON.parse(dirRes.text); const dirItem = dirData.folder || dirData;
    createdFolders.push(dirItem.id);

    // 4. Small traffic limit precision (5120 B -> 5 KB -> preserved on untouched save)
    const limPatch = await apiJson(context, "PATCH", `/api/drive/files/${fileItem.id}`, { downloadLimitBytes: 5120 });
    assert.equal(limPatch.status, 200);
    await page.getByTitle("刷新").first().click();
    const row = page.locator(`[data-item-id="${fileItem.id}"]`);
    await row.waitFor();
    assert.equal((await row.locator(".limit-btn").textContent()).trim(), "5 KB");
    await row.locator(".limit-btn").click();
    assert.equal(await page.locator('#limitForm input[type="number"]').inputValue(), "5");
    assert.equal(await page.locator("#limitUnit").inputValue(), "KB");
    await Promise.all([
      page.waitForResponse((r) => r.url().includes(`/api/drive/files/${fileItem.id}`) && r.ok()),
      page.locator("#limitForm button.primary").click(),
    ]);
    assert.equal((await row.locator(".limit-btn").textContent()).trim(), "5 KB");

    // 5. Full anonymous share flow + zero spurious scrollbar + idempotency + revoke/republish
    await Promise.all([
      page.waitForResponse((r) => r.url().includes(`/api/drive/files/${fileItem.id}/public`) && r.ok()),
      row.locator('button[title="分享页"]').click(),
    ]);
    await page.waitForTimeout(150);
    const shareUrl1 = (await page.evaluate(() => navigator.clipboard.readText())).trim();
    assert.ok(shareUrl1.includes("/share/"), `unexpected share URL: ${shareUrl1}`);

    const anonCtx = await browser.newContext({ viewport: { width: 1440, height: 900 } });
    const anonPage = await anonCtx.newPage();
    const anonErrors = [];
    anonPage.on("pageerror", (e) => anonErrors.push(String(e)));
    await anonPage.goto(shareUrl1, { waitUntil: "networkidle" });
    const scrollInfo = await anonPage.evaluate(() => ({
      sh: document.documentElement.scrollHeight,
      ih: window.innerHeight,
      sw: document.documentElement.scrollWidth,
      cw: document.documentElement.clientWidth,
    }));
    assert.ok(scrollInfo.sh <= scrollInfo.ih + 1, `spurious vertical scrollbar on share page: ${JSON.stringify(scrollInfo)}`);
    const dlHref = await anonPage.getByRole("link", { name: "下载文件", exact: true }).getAttribute("href");
    const dlResp = await anonCtx.request.get(new URL(dlHref, baseURL).toString());
    assert.equal(dlResp.status(), 200);
    const actualSha = crypto.createHash("sha256").update(await dlResp.body()).digest("hex");
    assert.equal(actualSha, expectedSha);

    // Repeat share page & direct link -> token idempotent
    await row.locator('button[title="分享页"]').click();
    await page.waitForTimeout(100);
    assert.equal((await page.evaluate(() => navigator.clipboard.readText())).trim(), shareUrl1);
    await row.locator('button[title="分享直链"]').click();
    await page.waitForTimeout(100);
    const directUrl = (await page.evaluate(() => navigator.clipboard.readText())).trim();
    assert.ok(directUrl.includes("/public/"));
    assert.equal((await anonCtx.request.get(shareUrl1)).status(), 200);

    // Rename & move preserve share URL
    assert.equal((await apiJson(context, "PATCH", `/api/drive/files/${fileItem.id}`, { name: `${prefix}-ren.txt` })).status, 200);
    assert.equal((await apiJson(context, "POST", "/api/items/move", { category: "drive", folderId: dirItem.id, conflictPolicy: "cancel", items: [{ type: "file", id: fileItem.id }] })).status, 200);
    assert.equal((await anonCtx.request.get(shareUrl1)).status(), 200);

    // Private revokes; republish issues new token while old stays 404
    assert.equal((await apiJson(context, "PATCH", `/api/drive/files/${fileItem.id}/public`, { isPublic: false })).status, 200);
    assert.equal((await anonCtx.request.get(shareUrl1)).status(), 404);
    const repub = await apiJson(context, "PATCH", `/api/drive/files/${fileItem.id}/public`, { isPublic: true });
    assert.equal(repub.status, 200);
    const repData = JSON.parse(repub.text); const shareUrl2 = repData.shareUrl || repData.sharePageUrl || `${baseURL}/share/${repData.shareToken}`;
    assert.notEqual(shareUrl2, shareUrl1);
    assert.equal((await anonCtx.request.get(shareUrl2)).status(), 200);
    assert.equal((await anonCtx.request.get(shareUrl1)).status(), 404);
    assert.equal(anonErrors.length, 0);
    await anonCtx.close();

    // 6. Optional cross-browser smoke (Firefox + Playwright WebKit)
    const cross = {};
    if (runCrossBrowser) {
      for (const [name, launcher] of [["firefox", firefox], ["webkit", webkit]]) {
        const b = await launcher.launch({ headless: true });
        const c = await b.newContext({ viewport: { width: 1440, height: 900 } });
        const p = await c.newPage();
        const errs = [];
        p.on("pageerror", (e) => errs.push(String(e)));
        await loginPage(p);
        const desk = await p.evaluate(() => ({
          d: getComputedStyle(document.querySelector(".work > header:not(.mobile-header)")).display !== "none",
          m: getComputedStyle(document.querySelector(".work > header.mobile-header")).display !== "none",
          ov: document.documentElement.scrollWidth > window.innerWidth + 1,
        }));
        assert.deepEqual(desk, { d: true, m: false, ov: false }, `${name} desktop header/overflow failed`);
        await p.setViewportSize({ width: 390, height: 844 });
        await p.waitForTimeout(50);
        const mob = await p.evaluate(() => ({
          d: getComputedStyle(document.querySelector(".work > header:not(.mobile-header)")).display !== "none",
          m: getComputedStyle(document.querySelector(".work > header.mobile-header")).display !== "none",
          ov: document.documentElement.scrollWidth > window.innerWidth + 1,
        }));
        assert.deepEqual(mob, { d: false, m: true, ov: false }, `${name} mobile header/overflow failed`);
        assert.equal(errs.length, 0, `${name} pageErrors: ${errs}`);
        cross[name] = "PASS";
        await b.close();
      }
    }

    assert.equal(pageErrors.length, 0, `pageErrors: ${pageErrors}`);
    console.log(JSON.stringify({ brand: "dx-wp", breakpoints: 19, smallLimitPrecision: true, shareFlow: true, cross, pageErrors: 0 }));
  } finally {
    for (const id of createdFiles) {
      await context.request.delete(`${baseURL}/api/drive/files/${id}`, { headers: await csrfHeader(context) }).catch(() => {});
    }
    for (const id of createdFolders) {
      await context.request.delete(`${baseURL}/api/drive/folders/${id}`, { headers: await csrfHeader(context) }).catch(() => {});
    }
    await browser.close();
  }
}

main().catch((err) => {
  console.error(err);
  process.exit(1);
});
