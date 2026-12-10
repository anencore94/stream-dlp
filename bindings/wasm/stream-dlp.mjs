// Browser and Node host for one field at a time. Pass trusted local module bytes.
export async function createScanner(wasm, policy) {
  const module = await WebAssembly.compile(wasm);
  if (WebAssembly.Module.imports(module).length) throw new Error("unexpected WASM imports");
  const { exports: api } = await WebAssembly.instantiate(module);
  if (api.dlp_version() !== 1) throw new Error("unsupported scanner ABI");
  const ptr = api.dlp_buffer();
  const capacity = 65536;
  // Rust allocations can grow memory, invalidating an earlier ArrayBuffer.
  const write = bytes => new Uint8Array(api.memory.buffer, ptr, bytes.length).set(bytes);
  const config = new TextEncoder().encode(JSON.stringify(policy));
  if (config.length > capacity) throw new RangeError("policy exceeds 64 KiB");
  write(config);
  if (api.dlp_configure(config.length) !== 0) throw new Error("invalid DLP policy");
  let state = "idle";
  function requireState(expected) {
    if (state !== expected) {
      state = "failed";
      throw new Error("invalid scanner lifecycle");
    }
  }
  return {
    begin() {
      requireState("idle");
      state = "failed";
      if (api.dlp_begin() !== 0) throw new Error("scanner unavailable");
      state = "active";
    },
    push(bytes) {
      requireState("active");
      state = "failed";
      if (!(bytes instanceof Uint8Array)) throw new TypeError("expected field bytes");
      for (let offset = 0; offset < bytes.length; offset += capacity) {
        const part = bytes.subarray(offset, offset + capacity);
        write(part);
        if (api.dlp_push(part.length) !== 0) throw new Error("field rejected");
      }
      state = "active";
    },
    finish() {
      requireState("active");
      state = "failed";
      const status = api.dlp_finish();
      if (status !== 0 && status !== 1) throw new Error("inspection failed");
      let hit = null;
      if (status === 1) {
        const [family, rule, start, end] = [0,1,2,3].map(i => api.dlp_result(i));
        if (family < 0 || family > 2 || rule < 0 || start < 0 || end <= start) throw new Error("invalid verdict");
        hit = { family, rule, start, end };
      }
      state = "idle";
      return hit;
    },
  };
}
