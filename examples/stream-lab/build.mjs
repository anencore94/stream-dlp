import { readFileSync, writeFileSync } from 'node:fs';
import assert from 'node:assert/strict';

const wasm = readFileSync('dist/lab/target/wasm32-unknown-unknown/release/streamredact_wasm.wasm');
for (const path of ['/Users/', '/private/tmp/', '/home/runner/']) assert(!wasm.includes(path));
const {instance:{exports:api}} = await WebAssembly.instantiate(wasm);
const ptr = api.dlp_buffer();
const put = text => {
  const bytes = Buffer.from(text);
  new Uint8Array(api.memory.buffer, ptr, bytes.length).set(bytes);
  return bytes.length;
};
assert.equal(api.dlp_configure(put(JSON.stringify({dlp_patterns:['DEMO-[0-9]{6}']}))), 0);
for (let width = 1; width <= 32; width++) {
  const n = api.dlp_preview(put('one DEMO-123456 and DEMO-456789!'), width);
  assert.equal(Buffer.from(api.memory.buffer,ptr,n).toString(), 'one  and !');
}
assert.equal(api.dlp_preview(4097,1), -1);
assert.equal(api.dlp_preview(1,0), -1);
const links = ['LICENSE','dist/lab/NOTICE.txt','bindings/python/licenses/RUST-STANDARD-LIBRARY-COPYRIGHT.html'].map(path =>
  '<a download="'+path.split('/').pop()+'" href="data:application/octet-stream;base64,'+
  readFileSync(path).toString('base64')+'">'+path.split('/').pop()+'</a>').join(' · ');
writeFileSync('dist/stream-lab.html', readFileSync('examples/stream-lab/page.html','utf8')
  .replace('/*MODULE*/',wasm.toString('base64')).replace('<!--LICENSES-->',links));
