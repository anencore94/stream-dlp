import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import { fileURLToPath } from 'node:url';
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

test('verify piped bytes without saving or interpreting the page', async t => {
  const dir = await mkdtemp(join(tmpdir(), 'byte-lab-'));
  t.after(() => rm(dir, {recursive:true, force:true}));
  const manifest = join(dir, 'SHA256SUMS');
  const hash = 'ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad';
  await writeFile(manifest, hash+'  index.html\n');
  const cli = fileURLToPath(new URL('./verify-download.mjs', import.meta.url));
  const run = input => spawnSync(process.execPath, [cli,manifest,'-'], {
    cwd:dir, input, encoding:'utf8', timeout:5000,
  });
  const valid = run(Buffer.from('abc'));
  assert.equal(valid.status,0,valid.stderr);
  assert.equal(valid.stdout.trim(),'Verified SHA-256 '+hash);
  for (const input of ['', 'ab', 'abc\n', '<html>private</html>']) {
    const result = run(input);
    assert.equal(result.status,1);
    assert.equal(result.stdout,'');
    assert.match(result.stderr,/differs/);
    assert.doesNotMatch(result.stderr,/private/);
  }
});

test('check saved or piped copies with the digest from the workflow summary', async t => {
  const dir = await mkdtemp(join(tmpdir(), 'byte-lab-'));
  t.after(() => rm(dir, {recursive:true, force:true}));
  const cli = fileURLToPath(new URL('./verify-download.mjs', import.meta.url));
  const hash = 'ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad';
  const run = (...args) => spawnSync(process.execPath, [cli, '--sha256', ...args], {
    cwd:dir, input:'abc', encoding:'utf8', timeout:5000,
  });
  await writeFile(join(dir, 'Saved demo.html'), 'abc');
  for (const page of ['Saved demo.html', '-']) {
    const result = run(hash, page);
    assert.equal(result.status, 0, result.stderr);
    assert.equal(result.stdout.trim(), 'Verified SHA-256 '+hash);
    assert.match(run('0'.repeat(64), page).stderr, /differs/);
  }
  for (const invalid of [hash.slice(1), hash+'0', hash+'\n', hash.toUpperCase(), 'g'.repeat(64)]) {
    const result = run(invalid, 'missing.html');
    assert.equal(result.status, 1);
    assert.match(result.stderr, /64 lowercase/);
  }
  assert.equal(run(hash).status, 2);
  assert.equal(run(hash, '-', 'extra').status, 2);
});
