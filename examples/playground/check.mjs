// To run with an existing Chrome, install playwright-core@1.66.0 in a temporary
// directory, copy this file there and run node <copy> dist/streamredact.html.
// Set CHROME_PATH to select a different executable.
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
  await page.goto(url);
  const status = page.locator("#status");
  const input = page.locator("#input");
  const released = page.locator("#released");
  await page.getByText("Blocked", { exact: true }).waitFor({ timeout: 5000 });
  assert.match(await page.locator("#why").textContent(), /renaming/);
  for (const [label, expected] of [
    ["Reformatted code", "Blocked"], ["Test card", "Blocked"], ["Near miss", "Allowed"],
    ["Clean output", "Allowed"], ["Renamed code", "Blocked"]
  ]) {
    await page.getByRole("button", { name: label, exact: true }).click();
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
  await page.locator("#reset").click();
  assert.equal(await status.textContent(), "Blocked");
  for (const name of ["guide", "licenses"]) {
    await page.locator('[data-dialog="' + name + '"]').click();
    const dialog = page.locator("#" + name);
    assert.ok(await dialog.isVisible());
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
} finally {
  await browser.close();
}
