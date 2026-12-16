import assert from 'node:assert/strict';
import { resolve } from 'node:path';
import { pathToFileURL } from 'node:url';
import { chromium } from 'playwright-core';
const browser=await chromium.launch({channel:'chrome'});
try {
  for(const width of [390,1280]){
    const page=await browser.newPage({viewport:{width,height:960},offline:true});
    const issues=[];
    page.on('pageerror',e=>issues.push(e.message));
    page.on('request',r=>{if(/^https?:/.test(r.url()))issues.push(r.url())});
    await page.goto(pathToFileURL(resolve('dist/stream-lab.html')).href);
    await page.waitForFunction(()=>document.querySelector('#stage').textContent.startsWith('Finished'),null,{timeout:7000});
    assert.equal(await page.textContent('#out'),'job=72  customer=  status=ready');
    assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
    await page.screenshot({path:'dist/lab/preview-'+width+'.png',fullPage:true});
    for(const n of ['1','4','8','16','32','256']){
      await page.selectOption('#size',n);
      assert.equal(await page.textContent('#out'),'job=72  customer=  status=ready');
    }
    await page.selectOption('#mode','Block');
    assert.equal(await page.textContent('#sent'),'0');
    await page.fill('#field','DEMO-12345X');
    assert.equal(await page.textContent('#out'),'DEMO-12345X');
    await page.fill('#rule','[');
    assert(await page.isDisabled('#play'));
    assert.equal(await page.textContent('#out'),'');
    assert.deepEqual(issues,[]);
    console.log(width,'OK');
    await page.close();
  }
} finally {await browser.close()}
