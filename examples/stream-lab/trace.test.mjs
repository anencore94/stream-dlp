// Compare raw bytes and each little-endian (sent, retained) replay row.
import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';

const oracle = fileURLToPath(new URL('./trace_oracle.py', import.meta.url));
const lines = execFileSync(process.env.LAB_PYTHON, ['-I', oracle],
  {encoding:'utf8', maxBuffer:8 * 1024 * 1024}).trim().split('\n');
const wasm = readFileSync(process.env.STREAMREDACT_WASM);
const {instance:{exports:api}} = await WebAssembly.instantiate(wasm);
const ptr = api.dlp_buffer();
function put(bytes) {
  new Uint8Array(api.memory.buffer, ptr, bytes.length).set(bytes);
  return bytes.length;
}

assert(lines.length>0);
let rows = 0;
for (const [index, line] of lines.entries()) {
  const {pattern, input, width, hit, clean, remove, replace} = JSON.parse(line);
  const data = Buffer.from(input, 'hex');
  const label = 'case '+index+', width '+width;
  assert.equal(api.dlp_configure(put(Buffer.from(JSON.stringify({dlp_patterns:[pattern]})))), 0, label);
  for (const [action, preview, offset, expected] of [
    ['remove', api.dlp_preview, 4096, remove],
    ['replace', api.dlp_preview_marker, 16384, replace],
  ]) {
    const size = preview(put(data), width);
    assert.equal(size, expected.output.length / 2, label+' '+action);
    assert.equal(Buffer.from(api.memory.buffer, ptr, size).toString('hex'), expected.output, label+' '+action);
    const trace = new DataView(api.memory.buffer, ptr+offset);
    assert.equal(expected.trace.length, Math.ceil(data.length / width));
    let previous = 0;
    for (const [i, pair] of expected.trace.entries()) {
      const actual = [trace.getUint16(i*4, true), trace.getUint16(i*4+2, true)];
      const step = label+' '+action+' read '+(i+1);
      const read = Math.min(data.length, (i+1)*width);
      assert(actual[0]>=previous && actual[0]<=size && actual[1]<=read, step);
      previous = actual[0];
      if (action==='replace') {
        assert.deepEqual(actual, pair, step);
      } else {
        // Native SIMD can settle a different prefix than WASM. Retention
        // includes at most one already processed byte of left context.
        for (const [written,held] of [actual,pair]) {
          const settled = read-held;
          assert(written===clean[settled] || (held>0 && written===clean[settled+1]),
            step+' written='+written+' held='+held);
        }
      }
      rows++;
    }
  }
  assert.equal(api.dlp_begin(), 0);
  for (let start=0; start<data.length; start+=width) {
    assert.equal(api.dlp_push(put(data.subarray(start,start+width))), 0);
  }
  assert.equal(api.dlp_finish(), Number(hit !== null), label+' block');
  if (hit !== null) assert.deepEqual([1,2,3].map(i=>api.dlp_result(i)), hit, label+' hit');
}
console.log(lines.length, 'Python/WASM fields and', rows, 'replay rows verified');
