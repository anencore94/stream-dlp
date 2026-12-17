// Cargo hashes the absolute path of local dependencies outside the workspace.
// Give both crates stable relative identities without copying any Rust sources.
import assert from 'node:assert/strict';
import { copyFileSync, mkdirSync, readFileSync, writeFileSync } from 'node:fs';

const dir = 'dist/lab/workspace';
const wasm = readFileSync('bindings/wasm/Cargo.toml', 'utf8');
const core = readFileSync('Cargo.toml', 'utf8');
const dependency = 'streamredact = { path = "../.." }';
assert(wasm.includes(dependency) && wasm.includes('[lib]'), 'Check the lab WASM manifest layout');
assert(core.includes('[workspace]') && !core.includes('[lib]'), 'Check the lab core manifest layout');

mkdirSync(dir + '/core', {recursive:true});
copyFileSync('bindings/wasm/Cargo.lock', dir + '/Cargo.lock');
writeFileSync(dir + '/Cargo.toml', wasm
  .replace(dependency, 'streamredact = { path = "core" }')
  .replace('[lib]', '[lib]\npath = "../../../bindings/wasm/src/lib.rs"'));
writeFileSync(dir + '/core/Cargo.toml', core
  .replace(/^\[workspace\][\s\S]*?(?=^\[)/m, '[lib]\npath = "../../../../src/lib.rs"\n\n'));
