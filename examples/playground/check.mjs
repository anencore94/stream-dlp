import { createRequire } from "node:module";
import assert from "node:assert/strict";
import { resolve } from "node:path";
import { pathToFileURL } from "node:url";
import { chromium } from "playwright-core";

const url = pathToFileURL(resolve(process.argv[2] || "dist/streamredact.html")).href;
const browser = await chromium.launch(process.env.CHROME_PATH
  ? { executablePath: process.env.CHROME_PATH } : { channel: "chrome" });

async function check(width, height) {
  const page = await browser.newPage({ viewport: { width, height }, offline: true });
  const errors = [];
  page.on("pageerror", error => errors.push(error.message));
  page.on("request", request => {
    if (/^https?:/.test(request.url())) errors.push("Unexpected network request");
  });
  page.on("console", msg => {
    if (msg.type() === "error") errors.push(msg.text().slice(0, 140));
  });
  await page.addInitScript({ path: createRequire(import.meta.url).resolve("axe-core/axe.min.js") });
  await page.goto(url);
  async function audit() {
    const issues = await page.evaluate(async () =>
      (await window.axe.run()).violations.map(v => [v.id, v.nodes.map(n => n.target)]));
    assert.deepEqual(issues, []);
    assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
  }
  const status = page.locator("#status");
  const input = page.locator("#input");
  const released = page.locator("#released");
  await page.getByText("Blocked", { exact: true }).waitFor({ timeout: 5000 });
  assert.match(await page.locator("#why").textContent(), /renaming/);
  await audit();
  await page.keyboard.press("Tab");
  assert.equal(await page.evaluate(() => document.activeElement.dataset.dialog), "guide");
  await page.keyboard.press("Enter");
  assert.ok(await page.getByRole("dialog", { name: "Test an agent policy" }).isVisible());
  await audit();
  await page.keyboard.press("Escape");
  assert.equal(await page.evaluate(() => document.activeElement.dataset.dialog), "guide");
  for (const [label, expected] of [
    ["Renamed code", "Blocked"], ["Reformatted code", "Blocked"], ["Test card", "Blocked"], ["Near miss", "Allowed"],
    ["Unrelated code", "Allowed"], ["Clean output", "Allowed"]
  ]) {
    await page.keyboard.press("Tab");
    const button = page.getByRole("button", { name: label, exact: true });
    assert.ok(await button.evaluate(el => el === document.activeElement));
    await page.keyboard.press("Space");
    assert.equal(await button.getAttribute("aria-pressed"), "true");
    assert.equal(await page.locator('[aria-pressed="true"]').count(), 1);
    assert.equal(await status.textContent(), expected);
    assert.equal(await released.textContent(),
      expected === "Allowed" ? await page.locator("#size").textContent() : "0 B");
  }
  for (const [value, expected, bytes] of [
    ["안녕", "Allowed", "6 B"], ["PROJECT-ORION", "Blocked", "0 B"],
    ["a".repeat(16384), "Allowed", "16384 B"], ["가".repeat(5462), "Too large", "0 B"],
    ["", "Waiting", "0 B"]
  ]) {
    await input.fill(value);
    assert.equal(await status.textContent(), expected);
    assert.equal(await released.textContent(), bytes);
  }
  assert.equal(await page.locator('[aria-pressed="true"]').count(), 0);
  await page.locator("#reset").click();
  assert.equal(await status.textContent(), "Allowed");
  await page.getByRole("button", { name: "Renamed code" }).click();
  assert.equal(await status.textContent(), "Blocked");
  for (const name of ["guide", "licenses"]) {
    await page.locator('[data-dialog="' + name + '"]').click();
    const dialog = page.locator("#" + name);
    assert.ok(await dialog.isVisible());
    await audit();
    await dialog.getByRole("button").click();
    assert.ok(!await dialog.isVisible());
  }
  assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
  assert.deepEqual(errors, []);
  console.log(width, "sample, reset, edit, size, dialog, layout and offline checks passed");
  await page.close();
}

try {
  await check(1440, 920);
  await check(390, 844);
  await check(320, 640);
} finally {
  await browser.close();
}
