// Smoke-test the same trusted local file and Python fixtures outside Chrome.
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import { pathToFileURL } from 'node:url';
import { firefox, webkit } from 'playwright-core';
import { checkSnippets } from './snippets.mjs';

const engine = [firefox, webkit].find(item => item.name() === process.argv[2]);
assert(engine && process.env.LAB_PYTHON, 'Set LAB_PYTHON and choose firefox or webkit');
const browser = await engine.launch();
try {
  console.log(engine.name(), browser.version());
  for (const width of [320, 390, 1280]) {
    const page = await browser.newPage({
      viewport: { width, height: width < 500 ? 700 : 900 },
      hasTouch: width < 500,
      ...(engine === webkit ? { isMobile: width < 500 } : {}),
    });
    const failures = [];
    page.on('pageerror', error => failures.push(error.message));
    // WebKit offline mode can also prevent file:// navigation.
    await page.route(/^https?:/, route => {
      failures.push('unexpected network request');
      return route.abort();
    });
    await page.addInitScript({path: createRequire(import.meta.url).resolve('axe-core/axe.min.js')});
    await page.goto(pathToFileURL('dist/stream-lab.html').href);
    await page.waitForFunction(() => !document.querySelector('#copy').disabled);
    assert.equal(await page.textContent('#out'), 'job=72  customer=  status=ready');
    assert.deepEqual(await page.evaluate(async () =>
      (await window.axe.run()).violations.map(v => v.id)), []);

    for (const id of ['output', 'python', 'settings']) {
      const link = page.locator('nav a[href="#' + id + '"]');
      if (width < 500) await link.tap();
      else await link.press('Enter');
      await page.waitForFunction(id => document.activeElement.id === id, id);
    }
    await page.evaluate(() => { document.documentElement.style.fontSize = '200%'; });
    assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
    await page.evaluate(() => { document.documentElement.style.fontSize = ''; });
    if (width === 320) await checkSnippets(page, process.env.LAB_PYTHON);
    assert.deepEqual(failures, []);
    await page.close();
    console.log(width, 'OK');
  }
} finally {
  await browser.close();
}
