import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { createScanner } from "./stream-dlp.mjs";

const wasm = readFileSync(process.env.STREAM_DLP_WASM);
const reference = JSON.parse(readFileSync(process.env.STREAM_DLP_ORACLE, "utf8"));
const scan = await createScanner(wasm, reference.policy);
let count = 0;
for (const { padding, text, hit } of reference.cases) {
  const input = Buffer.from(" ".repeat(padding) + text);
  for (const width of (padding ? [127, 16384, 65536, 100000] : [1, 7, 512])) {
    scan.begin();
    for (let i = 0; i < input.length; i += width) scan.push(input.subarray(i, i+width));
    assert.deepEqual(scan.finish(), hit);
    count++;
  }
}
await assert.rejects(createScanner(wasm, { ...reference.policy, dlp_cross_turn: true }));
assert.throws(() => scan.finish());
const oversized = await createScanner(wasm, {dlp_patterns:["DEMO"]});
oversized.begin();
assert.throws(() => oversized.push(new Uint8Array(16 * 1024 * 1024 + 1)));
assert.throws(() => oversized.finish());
const { instance: { exports: abi } } = await WebAssembly.instantiate(wasm);
assert.throws(() => abi.memory.grow(1024), RangeError);
assert.equal(abi.dlp_begin(), -1);
assert.equal(abi.dlp_finish(), -1);
assert.equal(abi.dlp_push(1), -1);
assert.equal(abi.dlp_configure(65537), -1);
assert.equal(abi.dlp_result(0), -1);
console.log(count, "native Rust / JavaScript decisions and byte ranges matched");
