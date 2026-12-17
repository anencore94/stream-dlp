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
  return verifyDigest(expected[1], page);
}

async function verifyDigest(expected, page) {
  if (!/^[a-f0-9]{64}$/.test(expected)) throw new Error('Expected 64 lowercase hexadecimal digits.');
  const hash = createHash('sha256');
  const source = page === '-' ? process.stdin : createReadStream(page);
  for await (const chunk of source) hash.update(chunk);
  const digest = hash.digest('hex');
  if (digest !== expected) {
    throw new Error('Page differs from the verified build. Check the selected workflow run and retry the download.');
  }
  return digest;
}

if (process.argv[1] && pathToFileURL(resolve(process.argv[1])).href === import.meta.url) {
  const direct = process.argv[2] === '--sha256';
  const [checksum, page] = process.argv.slice(direct ? 3 : 2);
  if (!checksum || !page || process.argv.length !== (direct ? 5 : 4)) {
    console.error('Usage: node examples/stream-lab/verify-download.mjs <SHA256SUMS|--sha256 HEX> <saved-page.html|->');
    process.exitCode = 2;
  } else {
    try {
      const verify = direct ? verifyDigest : verifyDownload;
      console.log('Verified SHA-256', await verify(checksum, page));
    } catch (error) {
      console.error(error.message);
      process.exitCode = 1;
    }
  }
}
