import assert from 'node:assert/strict';
import { mkdtemp, rm, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import test from 'node:test';
import { verifyDownload } from './verify-download.mjs';

test('verify a renamed page, reject truncation and ambiguous manifests', async t => {
  const dir = await mkdtemp(join(tmpdir(), 'byte-lab-'));
  t.after(() => rm(dir, {recursive:true, force:true}));
  const page = join(dir, 'Saved demo.html');
  const manifest = join(dir, 'SHA256SUMS');
  const hash = 'ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad';
  await writeFile(page, 'abc');
  for (const line of [hash+'  index.html\n', hash+' *index.html\r\n']) {
    await writeFile(manifest, line);
    assert.equal(await verifyDownload(manifest, page), hash);
  }
  await writeFile(page, 'ab');
  await assert.rejects(verifyDownload(manifest, page), /differs/);
  for (const text of ['', hash+'  old.html', (hash+'  index.html\n').repeat(2)]) {
    await writeFile(manifest, text);
    await assert.rejects(verifyDownload(manifest, page), /Expected one/);
  }
});
