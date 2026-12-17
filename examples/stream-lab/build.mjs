import { readFileSync, writeFileSync } from 'node:fs';
import assert from 'node:assert/strict';
import { resolve } from 'node:path';

const wasm = readFileSync('dist/lab/target/wasm32-unknown-unknown/release/streamredact_wasm.wasm');
const localPaths = ['/Users/', '/private/tmp/', '/home/runner/'];
if (process.env.CARGO_HOME) localPaths.push(resolve(process.env.CARGO_HOME, 'registry', 'src') + '/');
for (const path of localPaths) {
  assert(!wasm.includes(path), 'Unexpected local build path in lab module');
}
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
for (const [pattern, input, expected] of [
  ['DEMO-[0-9]{6}', 'DEMO-123456 and DEMO-456789!', '[ID] and [ID]!'],
  ['aba', 'ababa', '[ID]'],
  ['x', 'x'.repeat(4096), '[ID]'.repeat(4096)],
  ['x', '', ''],
]) {
  assert.equal(api.dlp_configure(put(JSON.stringify({dlp_patterns:[pattern]}))), 0);
  for (const width of [1,4,8,16,32,256]) {
    const n = api.dlp_preview_marker(put(input), width);
    assert.equal(n, Buffer.byteLength(expected));
    assert.equal(Buffer.from(api.memory.buffer,ptr,n).toString(), expected);
    const trace = new DataView(api.memory.buffer,ptr+16384);
    let sent = 0;
    for (let row = 0; row < Math.ceil(input.length / width); row++) {
      const next = trace.getUint16(row*4,true);
      assert(next >= sent && next <= n);
      sent = next;
    }
  }
}
assert.equal(api.dlp_preview_marker(4097,1), -1);
assert.equal(api.dlp_preview_marker(1,0), -1);
assert.equal(api.dlp_preview(4097,1), -1);
assert.equal(api.dlp_preview(1,0), -1);
const links = [
  ['LICENSE','License'],
  ['dist/lab/NOTICE.txt','Notices'],
  ['bindings/python/licenses/RUST-STANDARD-LIBRARY-COPYRIGHT.html','Rust standard library copyright'],
].map(([path,label]) => {
  const name = path.split('/').pop();
  const data = readFileSync(path).toString('base64');
  return `<a download="${name}" href="data:application/octet-stream;base64,${data}">${label}</a>`;
}).join(' ');
writeFileSync('dist/stream-lab.html', readFileSync('examples/stream-lab/page.html','utf8')
  .replace('/*MODULE*/',wasm.toString('base64')).replace('<!--LICENSES-->',links));
