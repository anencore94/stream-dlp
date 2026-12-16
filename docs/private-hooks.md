# Keep policies in your own Python service

A team has an existing alias for a prompt field, needs to remove an internal marker and must check whether a tool is permitted. The team owns its Python functions and deploys them alongside the installed wheel. Neither the functions nor protected files need to enter this repository.

| Need | Use | Execution and limits |
|---|---|---|
| Match bounded regexes, nearby literal terms or protected source windows | [JSON policy](../integration/gateways.md#one-local-policy) | Rust checks individual fields. Python parses agent requests and selects fields. |
| Rename fields, redact values, add supported instructions | `create_gateway(rewrite=...)` | A trusted Python function receives the decoded request and returns a dict. The result must fit the selected protocol, pinned model and size limit. |
| Require an organization-specific decision | `create_gateway(allow_if=...)` | Return exactly `True` to allow or `False` to veto. A decision cannot override a built-in denial. |
| Change headers, route tenants, transform responses or enforce tool permissions | Your gateway, application or [tool wrapper](../integration/agent-egress.md) | The two hooks receive only the request body. The [optional Chat output guard](../integration/local-agents.md) runs separately from request hooks. |

To migrate one CPU-intensive rule while retaining Python, install a [separate Rust hook](native-hooks.md). The Python rewrite runs first. The Rust rewrite runs before final validation and the Rust veto runs before the Python veto. [Measurements](../benchmarks/native-hooks.md) include both clean and masked requests.

## Run a private Responses adapter

Install the [gateway extra and credentials](../integration/gateways.md#start-the-front-proxy). Save as `private_gateway.py` in your deployment directory and copy the example policy there as `policy.json`. Run `python -m uvicorn private_gateway:app --host 127.0.0.1 --port 8787 --no-access-log`.

```python
import os
from streamredact_adapter.gateway import create_gateway
from streamredact_adapter.rules import load_agent_policy

def rewrite(data):
    # Accept one internal alias. Leave conflicting keys for strict rejection.
    if "prompt" in data and "input" not in data:
        data["input"] = data.pop("prompt")
    if isinstance(data.get("input"), str):
        data["input"] = data["input"].replace("INTERNAL_LABEL", "[removed]")
    return data

async def allow_if(data):
    # Replace this local rule with an awaited internal authorization lookup.
    return all(tool["name"] == "read_file" for tool in data.get("tools", []))

app = create_gateway(
    load_agent_policy("policy.json"), gateway="litellm", protocol="responses",
    base_url="http://127.0.0.1:4000", model="demo",
    client_token=os.environ["STREAMREDACT_CLIENT_TOKEN"],
    token=os.environ["STREAMREDACT_UPSTREAM_TOKEN"],
    rewrite=rewrite, allow_if=allow_if, hook_timeout=0.5,
)
```

POST `{"model":"demo","prompt":"hello INTERNAL_LABEL","store":false}` to `/v1/responses` with the client bearer token. Expect the upstream to see `input: "hello [removed]"` and no `prompt`. Try `DEMO-123456` as the prompt with the sample policy. Expect 400 and zero upstream requests. Add a function tool named `write_file` with an object schema to a clean request to see a 403 veto.

## Ordering, trust and cost

1. Validate the client, route, content headers, byte budget and JSON object. Duplicate keys, nonfinite numbers and invalid UTF-8 fail before any hook runs.
2. Run the optional rewrite on **untrusted, unscanned input**. Only the final serialized body gets schema, model and DLP checks. A rewrite can remove a match. To disallow the original as well, check it before editing in trusted application code. The proxy never forwards the original after a rewrite.
3. Run the optional veto on the verified snapshot. The proxy has already fixed the outgoing bytes. Mutations during the veto cannot alter them. If the gateway later changes content, inspect again after that change.
4. Only an allowed body starts the upstream request. The [installed tests](../integration/test_gateway_protocols.py) exercise all three protocols, mutation isolation, bad returns, exceptions, timeouts and byte limits. [Cancellation tests](../integration/test_gateway_transport.py) cover a disconnect while awaiting a private check.

Both hooks may be sync or async. Exceptions or wrong return types reject with 500, an unserializable or unsupported replacement with 400 and an oversized replacement with 413. Each awaitable gets its own cooperative timeout (default five seconds, 504). Use cancellation-aware clients and explicit I/O deadlines. Blocking Python runs on the event loop and cannot be preempted by this timeout. Heavy CPU code needs a separate worker or native implementation. The [admission benchmark](../benchmarks/admission.md) excludes private hook work.

Hooks have ordinary application privileges. They can disclose data via logs, HTTP or a database even if forwarding is denied. Keep dependencies trusted, minimize what leaves the process and avoid sending raw prompts to external judges. The CLI and rule file never import arbitrary code. The original Chat-only `ChatDlpIngress(rewrite=...)` remains synchronous. A LiteLLM custom callback runs wherever LiteLLM invokes it. Installing this wheel does not compile existing Python into Rust.
