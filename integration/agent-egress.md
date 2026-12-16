# Guard a kagent file reader on Agent Substrate

A coding agent can reach a file tool and a model. A destination grant lets it contact each service. StreamRedact checks the data on those connections. A client may read `README.md`, but a matching argument must stop before dispatch. A read of `private.txt` may run and return a restricted result. In that case the tool service withholds the result. The model service checks the complete transcript independently.

If you build your own Go model, [wrap the kagent model](../docs/go-wasm.md#kagent-go-model) using WASM or [native Rust via cgo](../docs/go-native.md#use-in-an-agent-or-gateway). It checks tool arguments and results before model dispatch. The model wrapper can [inspect plain tool results directly](../docs/go-sdk.md) without marshaling a second request body. Keep tool execution and network controls separate.

This development preview targets kagent and Agent Substrate **v1.0.1**. Build the current checkout. The public 0.1.3 wheel predates these adapters.

| Boundary | Integration | What a denial does |
| --- | --- | --- |
| Actor destination | kagent inferred grants or standalone Substrate EgressPolicy | The platform restricts which origins the Actor can contact. |
| HTTP headers and path | Optional Substrate Envoy `ext_proc` gRPC service | Returns an immediate 403 after the built-in egress check. It never receives a body. |
| Tool service | `McpGuard` around a trusted ASGI MCP server | Stops dispatch or replaces a prohibited result with a fixed MCP tool error. |
| Model service | `KagentChatGuard` around a trusted ASGI app such as LiteLLM | Holds the entire request until the last field passes. No provider connection on a denied request. |

## Route the Actor

Use [kagent.yaml](kagent.yaml) with the managed `kagent-default` harness. Its `ModelConfig` points to the guarded Chat Completions base URL. Its `RemoteMCPServer` points to a separate guarded Streamable HTTP service. The inline Agent selects both and exposes only `read_file`. The example requires two existing HTTPS Services in namespace `dlp`, certificates and trusted roots for both destinations, and a Secret named `streamredact-client` in `kagent`. Supply a scoped model gateway credential in `model-key` and an independent tool credential in `tool-key`. Keep provider credentials outside the Actor. Authenticate the model key in the gateway and validate `X-Tool-Key` at the trusted tool service or its ingress.

kagent [infers model and MCP grants](https://github.com/kagent-dev/kagent/blob/v1.0.1/docs/architecture/egress-policies.md). Each grant covers the entire origin. Give each guarded service its own origin, block access to unguarded backends and audit other grants, shared children and redirects. Additional `egressPolicyRefs` only add access. The guards do not intercept other origins, tools running inside the Actor, TLS tunnels or arbitrary network traffic.

For a **standalone** Substrate Actor, [substrate-egress.yaml](substrate-egress.yaml) is the policy body for the ate API. Apply it when provisioning a new Actor with no other required destinations.

```sh
kubectl ate create egress-policy "$ACTOR" -a "$ATESPACE" -f integration/substrate-egress.yaml
```

This example permits only the two HTTPS service hostnames on their default port 443. Configure the Actor's application URLs and service authentication separately. Leave kagent-managed Actor policies to kagent. See the [Substrate traffic contract](https://github.com/agent-substrate/substrate/blob/v1.0.1/docs/guides/egress-traffic.md) and [credential injection](https://github.com/agent-substrate/substrate/blob/v1.0.1/docs/guides/egress-credential-injection.md).

## Wrap the model service

Install `python -m pip install './bindings/python[litellm]' 'litellm[proxy]==1.113.0'`. Configure [agent mode](README.md#coding-agent-transcripts) on the default-on pre-call hook. Set `CONFIG_FILE_PATH` before importing LiteLLM and serve this ASGI app on the dedicated model origin.

```python
import os
from litellm.proxy.proxy_server import app as proxy
from streamredact_adapter.kagent import KagentChatGuard
from streamredact_adapter.litellm import load_litellm_scanner

policy = load_litellm_scanner(os.environ["CONFIG_FILE_PATH"])
app = KagentChatGuard(proxy, policy, model="demo")
```

Only POST `/v1/chat/completions` with the configured model alias and UTF-8 JSON is accepted. The guard strips custom routing headers, preserves Authorization and content headers and rejects query strings and unknown body options. Text messages, function tools and the ADK's common generation options are supported. Responses API, image parts, vendor extensions and structured output schemas are rejected. Streaming Chat Completions responses pass through without inspection. A match or unsupported body returns 400. Keep a final pre-call check if trusted downstream code edits the request.

## Wrap the tool service

Install `python -m pip install ./bindings/python 'mcp==2.3.0'` in the tool service. Keep access control and the path allowlist in the tool implementation. The test [server](test_mcp_wire.py) uses synthetic files. Given an existing Python SDK `MCPServer` named `server`, wrap it as follows.

```python
from streamredact_adapter.agent import AgentPolicy
from streamredact_adapter.mcp import McpGuard
from streamredact_native import Scanner

policy = AgentPolicy(Scanner([r"\bDEMO-[0-9]{6}\b"], [("account", "transfer", 12)]))
app = McpGuard(server.streamable_http_app(stateless_http=True, json_response=True), policy)
```

Use the same operator rules at both services. Each can load a local `CodeIndex` without sending the reference code to the Actor. The tool service receives the bytes at its own trust boundary. Place it inside the trusted network. For an untrusted remote tool, check the arguments inside the runtime or at a trusted relay **before** sending them to that service.

The endpoint accepts only POST `/mcp` and stateless JSON. It checks discovery, initialization, ping, tool listing and tool calls. Requests and responses are held separately. It scans decoded JSON strings and keys, including text results containing JSON. Text content and object-valued structured results are supported. SSE, sessions, batches, other methods, malformed bodies and uninspectable replies fail closed. Authentication belongs outside this middleware. Request headers reach the trusted MCP app and response headers are regenerated.

For a blocked tool call or result, the client receives HTTP 200 with `result.isError=true` and a constant message. This lets the Go client make a safe follow-up call in the same session. A sensitive request ID or a blocked non-tool request receives HTTP 403. A result check cannot undo side effects of a tool that already ran.

Both guards default to 4 MiB and eight concurrent inspections per instance. A request exceeding the cap returns 413 and an occupied last slot returns 429. The MCP guard holds its slot through the reply and returns 502 on oversized or invalid responses. Set upload and processing timeouts in the hosting server. Decoded objects take additional memory.

## Add the optional Substrate header processor

Install `python -m pip install './bindings/python[substrate]'` in a dedicated process. The [experimental hook](https://github.com/agent-substrate/substrate/blob/v1.0.1/docs/security/extensibility.md) is global to the Envoy egress gateway. A failure can interrupt all inspected Actor traffic. Test in an isolated environment with an allow control before enabling it. Plan availability and certificate rotation. The [v1.0.1 overlay](https://github.com/agent-substrate/substrate/blob/v1.0.1/cmd/ate-setup/internal/steps/overlay.go#L491-L560) uses a two-second timeout and fails closed.

```python
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import grpc
from envoy.service.ext_proc.v3 import external_processor_pb2_grpc as rpc
from streamredact_adapter.substrate import SubstrateEgressProcessor
from streamredact_native import Scanner

scanner = Scanner([r"\bDEMO-[0-9]{6}\b"], [])
service = grpc.server(ThreadPoolExecutor(max_workers=8))
rpc.add_ExternalProcessorServicer_to_server(SubstrateEgressProcessor(scanner), service)
tls = grpc.ssl_server_credentials(
    [(Path("/tls/key.pem").read_bytes(), Path("/tls/chain.pem").read_bytes())],
    root_certificates=Path("/tls/pod-identity-ca.pem").read_bytes(),
    require_client_auth=True,
)
service.add_secure_port("[::]:50051", tls)
service.start()
service.wait_for_termination()
```

Use a Service named `streamredact-headers` in `dlp` with a Substrate service-DNS certificate for `streamredact-headers.dlp.svc`. Expose gRPC over TLS 1.3 to the egress gateway. Supply these flags to the platform operator's `ate-setup` configuration.

```text
--atenet-dataplane envoy
--experimental-additional-egress-extproc-service dlp/streamredact-headers:50051
```

The processor checks the authenticated gateway's certificate SAN (default `spiffe://cluster.local/ns/ate-system/sa/atenet-egress`, configurable via `gateway_spiffe_id`) and requires the verified worker-for-actor identity in Envoy filter state. It expects the default Actor trust domain. It scans each header name and value separately, including the raw request target and one URL-decoded form. Do not log these values. They can include credentials. The processor has no visibility into bodies, TLS passthrough or WebSocket frames.

## Reproduce the checks

Run from the repository root with Rust, CPython 3.12 and OpenSSL. The optional Go check downloads pinned kagent sources and uses its Go module toolchain. The schema check requires uv and network access.

```sh
STREAMREDACT_TEST_KAGENT=1 ./scripts/check-scenarios.sh
uv run scripts/check_agent_contracts.py
```

- [Model wire tests](test_kagent.py) inspect a final-chunk denial with a live LiteLLM proxy and count provider connections and body bytes. An alternate path, model or routing override must never enter the proxy.
- [MCP guard tests](test_mcp_guard.py) and a [live MCP server](test_mcp_wire.py) verify dispatch counts, non-disclosure, bounded responses and recovery.
- [Go client replay](optional/kagent_client.go) uses kagent's actual model implementation and its pinned MCP Go SDK. [The driver](optional/check_kagent.py) requires four reads to yield three executions and two clean results. Four model requests, split between ordinary and streaming responses, must yield two provider calls.
- [mTLS gRPC tests](optional/test_substrate.py) exercise the Envoy protocol with temporary certificates, valid and forged identities, encoded paths, malformed requests and scanner failure.
- [Schema checks](../scripts/check_agent_contracts.py) validate all three kagent resources against pinned CRDs and parse the standalone policy using Substrate's protobuf definition.

These checks run on loopback or against source schemas. A cluster rollout still needs admission and CEL checks, certificate and Secret provisioning, actual DNS and destination denial tests, and an end-to-end replay through the installed gateway.
