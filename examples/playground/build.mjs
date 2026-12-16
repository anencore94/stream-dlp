// Build one offline page from the same WASM and notices as the Go/JS bundle.
import assert from "node:assert/strict";
import { readFileSync, writeFileSync } from "node:fs";
import { join, resolve } from "node:path";
import { pathToFileURL } from "node:url";

const bundle = resolve(readFileSync("dist/p2/bundle-path", "utf8").trim());
const fixtures = "bindings/python/python/streamredact_adapter/pilot";
const read = (root, name) => readFileSync(join(root, name), "utf8");
const wasm = readFileSync(join(bundle, "streamredact_wasm.wasm"));
// Rust panic locations can retain Cargo registry paths in a release build.
for (const prefix of ["/Users/", "/home/runner/", "/var/folders/", "/private/tmp/"]) {
  assert.ok(!wasm.includes(prefix), "Rebuild the WASM bundle without host paths");
}
const policy = JSON.parse(read(fixtures, "policy.json"));
const cases = read(fixtures, "cases.jsonl").trim().split("\n").map(JSON.parse);
policy.dlp_code_sources = policy.dlp_code_files.map(name => read(fixtures, name));
delete policy.dlp_code_files;

// Only tool results are plain fields. The CLI handles structured calls and transcripts.
const results = cases.filter(item => "result" in item);
assert.equal(results.length, 6, "Check the sample buttons when changing the pilot cases");
const { createScanner } = await import(pathToFileURL(join(bundle, "streamredact.mjs")));
const scanner = await createScanner(wasm, policy);
for (const sample of results) {
  scanner.begin();
  scanner.push(Buffer.from(sample.result));
  assert.equal(scanner.finish() ? "block" : "allow", sample.expect);
}
const payload = { policy, samples: results.map(item => item.result), wasm: wasm.toString("base64") };
const notices = ["LICENSE", "THIRD-PARTY-NOTICES.txt", "RUST-STANDARD-LIBRARY-COPYRIGHT.html"].map(name =>
  '<a download="' + name + '" href="data:application/octet-stream;base64,' +
  readFileSync(join(bundle, name)).toString("base64") + '">' + name + '</a>'
);
const page = read(import.meta.dirname, "page.html")
  .replace("<!--NOTICES-->", () => notices.join("\n"))
  .replace("/*SCANNER*/", () => read(bundle, "streamredact.mjs"))
  .replace("/*SAMPLES*/", () => JSON.stringify(payload).replaceAll("<", "\\u003c"));
const output = process.argv[2] || "dist/streamredact.html";
writeFileSync(output, page);
console.log("Verified", results.length, "tool results and wrote", output);
