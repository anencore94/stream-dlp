// Compare a saved page to a trusted checksum without opening or running the HTML.
import { createHash } from 'node:crypto';
import { createReadStream } from 'node:fs';
import { readFile } from 'node:fs/promises';
import { resolve } from 'node:path';
import { pathToFileURL } from 'node:url';

export async function verifyDownload(checksum, page) {
  const manifest = await readFile(checksum, 'utf8');
  const expected = /^([a-f0-9]{64}) [ *]index\.html\r?\n?$/.exec(manifest);
  if (!expected) throw new Error('Expected one SHA-256 entry for index.html.');
  const hash = createHash('sha256');
  const source = page === '-' ? process.stdin : createReadStream(page);
  for await (const chunk of source) hash.update(chunk);
  const digest = hash.digest('hex');
  if (digest !== expected[1]) {
    throw new Error('Page differs from the verified build. Check the selected workflow run and retry the download.');
  }
  return digest;
}

if (process.argv[1] && pathToFileURL(resolve(process.argv[1])).href === import.meta.url) {
  const [, , checksum, page] = process.argv;
  if (!checksum || !page || process.argv.length !== 4) {
    console.error('Usage: node examples/stream-lab/verify-download.mjs SHA256SUMS <saved-page.html|->');
    process.exitCode = 2;
  } else {
    try {
      console.log('Verified SHA-256', await verifyDownload(checksum, page));
    } catch (error) {
      console.error(error.message);
      process.exitCode = 1;
    }
  }
}
