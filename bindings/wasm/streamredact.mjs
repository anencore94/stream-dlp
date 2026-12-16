// Browser and Node host for one field at a time. Pass trusted local module bytes.
export async function createScanner(wasm, policy) {
  const module = await WebAssembly.compile(wasm);
  if (WebAssembly.Module.imports(module).length) throw new Error("unexpected WASM imports");
  const { exports: api } = await WebAssembly.instantiate(module);
  if (api.dlp_version() !== 1) throw new Error("unsupported scanner ABI");
  const ptr = api.dlp_buffer();
  const capacity = 65536;
  // Rust allocations can grow memory, invalidating an earlier ArrayBuffer.
  const write = (bytes, offset = 0) => new Uint8Array(api.memory.buffer, ptr + offset, bytes.length).set(bytes);
  const config = new TextEncoder().encode(JSON.stringify(policy));
  if (config.length > capacity) throw new RangeError("policy exceeds 64 KiB");
  write(config);
  if (api.dlp_configure(config.length) !== 0) throw new Error("invalid DLP policy");
  let pending = 0;
  let length = 0;
  function flush() {
    if (api.dlp_push(pending) !== 0) throw new Error("field rejected");
    pending = 0;
  }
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
      length = 0;
      if (api.dlp_begin() !== 0) throw new Error("scanner unavailable");
      state = "active";
    },
    push(bytes) {
      requireState("active");
      state = "failed";
      if (!(bytes instanceof Uint8Array)) throw new TypeError("expected field bytes");
      length += bytes.length;
      if (length > 16 * 1024 * 1024) throw new RangeError("field exceeds 16 MiB");
      for (let offset = 0; offset < bytes.length;) {
        const size = Math.min(bytes.length - offset, capacity - pending);
        write(bytes.subarray(offset, offset + size), pending);
        pending += size;
        offset += size;
        if (pending === capacity) flush();
      }
      state = "active";
    },
    finish() {
      requireState("active");
      state = "failed";
      if (pending) flush();
      const status = api.dlp_finish();
      if (status !== 0 && status !== 1) throw new Error("inspection failed");
      let hit = null;
      if (status === 1) {
        const [family, rule, start, end] = [0,1,2,3].map(i => api.dlp_result(i));
        if (family < 0 || family > 2 || rule < 0 || start < 0 || end <= start || end > length) throw new Error("invalid verdict");
        hit = { family, rule, start, end };
      }
      state = "idle";
      return hit;
    },
  };
}
