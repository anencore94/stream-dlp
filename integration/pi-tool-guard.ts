// Load with pi -e /absolute/path/to/pi-tool-guard.ts. Never pass tool data on argv.
import { spawnSync } from "node:child_process";
import { isAbsolute } from "node:path";
import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";

export default function (pi: ExtensionAPI) {
  pi.on("tool_call", (event) => {
    const deny = { block: true, reason: "Blocked by StreamRedact" };
    const hook = process.env.STREAMREDACT_TOOL_HOOK;
    const policy = process.env.STREAMREDACT_POLICY;
    if (!hook || !policy || !isAbsolute(hook) || !isAbsolute(policy)) return deny;
    try {
      const input = JSON.stringify({
        hook_event_name: "PreToolUse", tool_name: event.toolName, tool_input: event.input,
      });
      if (Buffer.byteLength(input) > 1048576) return deny;
      const result = spawnSync(hook, [policy], {
        input, encoding: "utf8", timeout: 4000, killSignal: "SIGKILL", maxBuffer: 8192,
        env: { PATH: process.env.PATH, PYTHONNOUSERSITE: "1" },
      });
      if (result.status !== 0 || result.stdout.trim() !== "{}") return deny;
    } catch {
      return deny;
    }
  });
}
