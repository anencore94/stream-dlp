# Ship a private Rust policy

A coding agent copies a file into a tool result. A team wants to remove an internal label, block a restricted command and keep its implementation out of the gateway repository. The team can compile the two functions into its own Rust program or into a separate Python extension. Neither path requires a fork of StreamRedact.

This interface ships in Rust and Python `0.2.0`. Until 0.2.0 is on crates.io and PyPI, build from this checkout. Releases 0.1.x do not contain it.

## Choose a boundary

| Host | Input to the private code | What to release |
|---|---|---|
| Rust tool or agent | One complete decoded field as `&[u8]` | Only the successful `guard_field` result |
| Python gateway in front of LiteLLM or Bifrost | The whole serialized UTF-8 JSON object, tagged Chat, Responses or Anthropic | Only the final, verified request body |
| Existing Python callback | A parsed dictionary through [rewrite or allow_if](private-hooks.md) | Use the Python hooks for asynchronous work or field-aware normalization |

A hook runs on complete input. Keep using `push` and `finish` for incremental scans of individual fields. Do not apply a whole-body replacement independently to incoming network chunks.

## Pure Rust

Implement [RequestHook](../src/hooks.rs) in the application or a private dependency. Both methods have pass-through defaults. The hook can be shared across requests, so keep request state local. For example, this tool suppresses a label and refuses a separate internal command.

```rust
use streamredact::{Policy, hooks::{guard_field, HookError, Protocol, RequestHook}};

struct Team;
impl RequestHook for Team {
    fn rewrite(&self, _: Protocol, field: &[u8]) -> Result<Option<Vec<u8>>, HookError> {
        Ok((field == b"PRIVATE_LABEL").then(|| b"[removed]".to_vec()))
    }
    fn allow(&self, _: Protocol, field: &[u8]) -> Result<bool, HookError> {
        Ok(field != b"DENY_NATIVE")
    }
}

fn main() -> Result<(), Box<dyn std::error::Error>> {
    let rules = Policy::compile(&[r"\bDEMO-[0-9]{6}\b"], &[])?;
    let checked = guard_field(&rules, None, 4096, &Team, b"PRIVATE_LABEL")?;
    assert_eq!(checked.as_ref(), b"[removed]");
    assert!(guard_field(&rules, None, 4096, &Team, b"DENY_NATIVE").is_err());
    Ok(())
}
```

The second argument accepts an optional `&CodeIndex`. The byte limit applies to the original and the rewritten field. `Ok(None)` preserves borrowed input, while `Ok(Some(bytes))` replaces it. A policy hit, protected excerpt, veto, oversized field or hook failure returns a typed `GuardError`. Match offsets refer to the replacement. Never fall back to the original on error. Run `cargo test --release --locked -p streamredact --test hooks` for the [field scenarios](../tests/hooks.rs).

## Build an independent extension

The [sample](../examples/private-policy/src/lib.rs) is a separate PyO3 module. Its [SDK](../bindings/hook-sdk/src/lib.rs) holds the Rust trait object inside that module. The gateway calls ordinary Python methods with immutable bytes. The extension borrows input while Rust executes with the GIL released. A replacement is copied to immutable Python bytes. No Rust trait object crosses a shared-library boundary.

With Rust, Python 3.10+ and a fresh virtual environment, run from the repository root.

```sh
python -m pip install --config-settings=maturin.build-args=--locked './bindings/python[gateway]'
python -m pip install --config-settings=maturin.build-args=--locked ./examples/private-policy
python -E -s integration/optional/test_native_hook.py -v
```

To build your own version, copy the example to a private repository. Change the SDK path in its Cargo manifest to your pinned SDK checkout, rename the module and package, and regenerate the private lockfile. Replace the synthetic rules. Build your own wheel with `python -m pip wheel --no-deps --config-settings=maturin.build-args=--locked .` on each target platform. Install both wheels in the gateway environment. The runtime needs neither source tree. Protect the private wheel like any other internal binary. Compiling the code does not make its literals secret.

## Start the gateway

Use [scoped credentials](../integration/gateways.md#start-the-front-proxy) in the environment. With the example installed, save the following in `company_gateway.py` and run `python -m uvicorn company_gateway:app --host 127.0.0.1 --port 8787 --no-access-log` from the project root.

```python
import os
from private_policy import create_hook
from streamredact_adapter.gateway import create_gateway
from streamredact_adapter.rules import load_agent_policy

app = create_gateway(
    load_agent_policy("integration/gateway-policy.json"),
    gateway="litellm", protocol="chat", model="demo",
    base_url="http://127.0.0.1:4000",
    token=os.environ["STREAMREDACT_UPSTREAM_TOKEN"],
    client_token=os.environ["STREAMREDACT_CLIENT_TOKEN"],
    native_hook=create_hook(),
)
```

For Bifrost, change the target, gateway type and model as in the [gateway guide](../integration/gateways.md#choose-a-protocol). Use a separate listener for each protocol. A private extension is installed and imported explicitly by your application. The CLI and policy file never load executable modules.

| Input in a tool result | Expected observation using the sample policy |
|---|---|
| Ordinary text with a JSON escape | The upstream sees the original byte spelling |
| `PRIVATE_LABEL` | The upstream sees `[removed]` |
| `INJECT_DLP` | The rewrite introduces `DEMO-123456`. The final DLP check returns 400 and sends zero upstream bytes |
| `DENY_NATIVE` | The Rust veto returns 403 and sends zero upstream bytes |
| Clean retry after either denial | One new upstream request succeeds |

## Order and limits

1. The front proxy authenticates the caller, bounds the upload and parses strict JSON. The raw input is untrusted.
2. Optional Python `rewrite(dict)` runs first. Its serialized result is size-checked and reparsed. The Rust `rewrite(protocol, bytes)` then sees those serialized bytes, or the original input when there was no Python rewrite.
3. A native replacement must be immutable bytes within the limit and parse as strict JSON. The final model, schema, decoded fields, tool data and configured DLP checks must pass. A rewrite can remove a match. Check the original separately if policy requires it.
4. Native `allow(protocol, bytes)` and then Python `allow_if(dict)` may veto the final body. Only explicit boolean approval passes each configured check. Mutating a Python dictionary here cannot change the wire bytes. Errors stop forwarding. Recheck any later edits inside the downstream gateway.

The example uses **literal markers**. It may change keys and miss JSON-escaped equivalents. It demonstrates the extension boundary and is unsuitable as a general redactor. For semantic rules, parse and validate the relevant JSON fields in your private implementation. Unsupported request shapes still fail closed at the gateway.

Only run trusted code. A hook can make its own network calls, log input, allocate memory or crash the process. Return `HookError` on expected failures. The SDK converts errors and caught unwinds to generic Python exceptions. Panic handlers may still log details. The synchronous SDK runs on the event-loop thread. Releasing the GIL permits other Python threads to run but does not make this loop asynchronous. `hook_timeout` covers awaitables only. Use a worker process for expensive or independently timed work.

## Verification and costs

- [Gateway contract](../integration/test_gateway_protocols.py) tests all three routes, mixed Python/Rust ordering, malformed output, byte caps and vetoes.
- [Separate-wheel HTTP tests](../integration/optional/test_native_hook.py) count connections and bytes before and after the final chunk.
- Run `./scripts/check-scenarios.sh` for the installed [LiteLLM Chat scenario](../integration/test_gateway.py). With the example installed, run `STREAMREDACT_TEST_NATIVE_HOOK=1 ./scripts/check-bifrost.sh python` for [Bifrost on all three routes](../integration/optional/bifrost_runtime.py). Both use local mock providers.
- [Reproducible measurements](../benchmarks/native-hooks.md) separate direct callback time from request admission. Measure the same decisions and payload shapes in your own deployment before migrating.
