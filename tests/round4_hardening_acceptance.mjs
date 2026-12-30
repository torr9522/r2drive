import assert from "node:assert/strict";
import { createRequire } from "node:module";

const require = createRequire(import.meta.url);
const { chromium } = require(process.env.R2_PLAYWRIGHT_PATH || "playwright-core");

const baseURL = process.env.R2_TEST_URL;
const username = process.env.R2_TEST_USERNAME;
const password = process.env.R2_TEST_PASSWORD;
const executablePath = process.env.R2_CHROMIUM || "/usr/bin/chromium";
const shotPath = process.env.R2_CONFLICT_SHOT || "";

if (!baseURL || !username || !password) throw new Error("missing R2_TEST_URL / R2_TEST_USERNAME / R2_TEST_PASSWORD");

async function main() {
  const prefix = `r4-hard-${Date.now()}`;
  const browser = await chromium.launch({ executablePath, headless: true, args: ["--no-sandbox"] });
  const context = await browser.newContext({ viewport: { width: 1440, height: 900 } });
  const page = await context.newPage();
  const pageErrors = [];
  page.on("pageerror", (e) => pageErrors.push(String(e)));

  let workFolderId = null;

  async function csrfToken() {
    const cookies = await context.cookies(baseURL);
    const c = cookies.find((x) => x.name === "dx_csrf");
    return c ? decodeURIComponent(c.value) : "";
  }

  try {
    // 1. Check security headers on SPA
    const rootRes = await context.request.get(baseURL);
    assert.equal(rootRes.status(), 200);
    const hdrs = rootRes.headers();
    assert.ok((hdrs["x-content-type-options"] || "").toLowerCase().includes("nosniff"));
    assert.equal(hdrs["x-frame-options"], "DENY");
    assert.ok((hdrs["content-security-policy"] || "").includes("frame-ancestors 'none'"));

    // 2. Login via real UI
    await page.goto(baseURL, { waitUntil: "networkidle" });
    await page.locator('input[name="username"]').fill(username);
    await page.locator('input[name="password"]').fill(password);
    await page.locator("form.card button.primary").click();
    await page.getByRole("heading", { name: "我的网盘" }).waitFor();

    // 3. Browser CSRF enforcement: missing X-CSRF-Token -> 403; valid token -> 200
    const noCsrfStatus = await page.evaluate(async (name) => {
      const r = await fetch("/api/drive/folders", {
        method: "POST",
        headers: { "content-type": "application/json" },
        body: JSON.stringify({ name, parentId: "root" }),
      });
      return r.status;
    }, `${prefix}-csrf-blocked`);
    assert.equal(noCsrfStatus, 403, "POST without X-CSRF-Token must be 403");

    // 4. Create working folder via UI + verify duplicate folder creation keeps modal open with input & error
    await page.getByRole("button", { name: "新建文件夹" }).click();
    await page.locator("#driveActionName").fill(prefix);
    await page.locator('#driveActionForm button[type="submit"]').click();
    const workRow = page.locator('.drive-folder-group > [data-item-id]', { hasText: prefix });
    await workRow.waitFor();
    workFolderId = await workRow.getAttribute("data-item-id");

    // Attempt duplicate folder creation in same parent -> modal stays open with inline error & preserved input!
    await page.getByRole("button", { name: "新建文件夹" }).click();
    await page.locator("#driveActionName").fill(prefix);
    await page.locator('#driveActionForm button[type="submit"]').click();
    const modalErr = page.locator("#driveActionForm .modal-err");
    await modalErr.waitFor();
    assert.match(await modalErr.textContent(), /同名文件夹/);
    assert.equal(await page.locator("#driveActionName").inputValue(), prefix);
    await page.locator("#driveActionForm button", { hasText: "取消" }).click();

    // Enter workFolder
    await workRow.locator(".name").click();
    await page.locator(".crumbs button", { hasText: prefix }).waitFor();

    // 5. Upload initial file, then upload duplicate -> Conflict Modal -> test Skip, then Auto-Rename, then Batch policy
    await page.locator("#fileInput").setInputFiles({
      name: "demo.txt",
      mimeType: "text/plain",
      buffer: Buffer.from("original-v1"),
    });
    await page.locator('.drive-file-group > [data-item-id]', { hasText: "demo.txt" }).waitFor();

    // Upload duplicate -> Conflict Modal appears -> optional screenshot -> choose 跳过
    await page.locator("#fileInput").setInputFiles({
      name: "demo.txt",
      mimeType: "text/plain",
      buffer: Buffer.from("duplicate-skip"),
    });
    const conflictDialog = page.locator("#uploadConflictBackdrop");
    await conflictDialog.waitFor();
    if (shotPath) {
      await page.screenshot({ path: shotPath, fullPage: false });
    }
    await conflictDialog.getByRole("button", { name: "跳过", exact: true }).click();
    await conflictDialog.waitFor({ state: "detached" });
    await page.locator("#driveUploads .task", { hasText: "同名已跳过" }).waitFor();

    // Upload duplicate again -> choose 自动重命名 -> creates "demo (1).txt"
    await page.locator("#fileInput").setInputFiles({
      name: "demo.txt",
      mimeType: "text/plain",
      buffer: Buffer.from("duplicate-rename"),
    });
    await conflictDialog.waitFor();
    await conflictDialog.getByRole("button", { name: "自动重命名", exact: true }).click();
    await conflictDialog.waitFor({ state: "detached" });
    await page.locator('.drive-file-group > [data-item-id]', { hasText: "demo (1).txt" }).waitFor();

    // Batch conflict with "对本批次后续同名冲突使用相同选择" checked -> auto-renames both without second prompt
    await page.locator("#fileInput").setInputFiles([
      { name: "demo.txt", mimeType: "text/plain", buffer: Buffer.from("batch-1") },
      { name: "demo (1).txt", mimeType: "text/plain", buffer: Buffer.from("batch-2") },
    ]);
    await conflictDialog.waitFor();
    await page.locator("#uploadConflictApplyBatch").check();
    await conflictDialog.getByRole("button", { name: "自动重命名", exact: true }).click();
    await conflictDialog.waitFor({ state: "detached" });
    await page.locator('.drive-file-group > [data-item-id]', { hasText: "demo (2).txt" }).waitFor();
    await page.locator('.drive-file-group > [data-item-id]', { hasText: "demo (1) (1).txt" }).waitFor();

    // 6. Rename conflict preserves modal input and shows inline error; self-rename succeeds
    const row1 = page.locator('.drive-file-group > [data-item-id]', { hasText: "demo (1).txt" }).first();
    await row1.locator('button[title="重命名"]').click();
    await page.locator("#driveActionName").fill("demo.txt");
    await page.locator('#driveActionForm button[type="submit"]').click();
    await page.locator("#driveActionForm .modal-err").waitFor();
    assert.match(await page.locator("#driveActionForm .modal-err").textContent(), /同名文件/);
    assert.equal(await page.locator("#driveActionName").inputValue(), "demo.txt");
    // Change to self-name -> succeeds cleanly
    await page.locator("#driveActionName").fill("demo (1).txt");
    await page.locator('#driveActionForm button[type="submit"]').click();
    await page.locator("#driveActionForm").waitFor({ state: "detached" });

    assert.equal(pageErrors.length, 0, `pageErrors: ${pageErrors}`);
    console.log(JSON.stringify({
      securityHeaders: true,
      csrfRejected403: true,
      duplicateFolderModalPreserved: true,
      uploadConflictSkipAndRename: true,
      batchApplyPolicy: true,
      renameConflictPreserved: true,
      pageErrors: 0,
    }));
  } finally {
    if (workFolderId) {
      const ct = await csrfToken();
      const filesRes = await context.request.get(`${baseURL}/api/drive/files?folderId=${encodeURIComponent(workFolderId)}`);
      if (filesRes.ok()) {
        for (const f of await filesRes.json()) {
          await context.request.delete(`${baseURL}/api/drive/files/${encodeURIComponent(f.id)}`, { headers: { "X-CSRF-Token": ct } }).catch(() => {});
        }
      }
      await context.request.delete(`${baseURL}/api/drive/folders/${encodeURIComponent(workFolderId)}`, { headers: { "X-CSRF-Token": ct } }).catch(() => {});
    }
    await browser.close();
  }
}

main().catch((err) => {
  console.error(err);
  process.exit(1);
});
