# Stream DLP

Stream DLP scans byte chunks for bounded regular expressions and nearby keywords. The Python package brings the Rust scanner into your application or a LiteLLM pre-call guardrail. It requires CPython 3.10 or later. Wheels are available for macOS arm64 and Linux x86_64 with glibc. Building from source requires a compatible Rust toolchain. The macOS wheel targets Apple Silicon on macOS 11 or later. The Linux wheel targets x86_64 with glibc 2.17 or later.

## Scan bytes in Python

For this candidate, place the wheel for your platform in a directory named `wheels`. Install it in a Python virtual environment. The public 0.1.3 release also supports the field-scanning examples below.

```sh
python -m pip install --find-links ./wheels 'stream-dlp==0.1.4rc1'
```

```python
from stream_dlp_native import Scanner

scanner = Scanner(
    [r"\bDEMO-[0-9]{6}\b"],
    [("account", "transfer", 12)],
)

assert scanner.scan_chunks([b"demo-", b"123456!"]) == (0, 0, 11)
assert scanner.scan_chunks([b"ordinary text"]) is None
```

Compile the policy once and reuse it. Each `scan_chunks` call scans one logical field from its complete sequence of chunks. The scanner returns the first hit as `(rule_index, start_byte, end_byte)`, with a zero-based rule index and an exclusive end. If multiple rules match at the same start byte, declaration order breaks the tie. The Python binding releases the GIL during the scan.

### Scan a field as chunks arrive

Starting with 0.1.3, call `Scanner.scan()` once per incoming field. Pass each chunk to `push()` and call `finish()` when the field ends.

```python
def inspect_field(scanner, incoming_chunks):
    field = scanner.scan()
    for chunk in incoming_chunks:  # immutable bytes from this field, in order
        hit = field.push(chunk)
        if hit is not None:
            return hit
    return field.finish()

assert inspect_field(scanner, [b"demo-", b"123456!"]) == (0, 0, 11)
```

Each field owns its scan state and keeps the compiled policy alive. A hit from `push()` is final. A `None` from `push()` is provisional. A small field can yield its first hit at `finish()`. Wait for that final check before allowing the field. Calling `finish()` closes the session, and later calls on it raise `RuntimeError`. Use a separate session for each independent field. Byte offsets start at zero for each.

### Inspect an incoming Chat Completions request

Version 0.1.4rc1 includes `stream_dlp_adapter.ingress.ChatDlpIngress(app, scanner)`. It scans UTF-8 message text as the JSON arrives, then replays an allowed request after the final decision. When the incremental decoder encounters duplicate keys or additional fields, the middleware applies the parsed policy to the held body. A disconnected upload is discarded.

A caller building its own gateway can open a `scanner.chat_stream()` session and `push(bytes)` for each incoming chunk. At end of body, `finish()` returns `"allow"`, `"match"` or `"defer"`. Hold all outbound body bytes until the final decision. A `"defer"` result requires decoding the whole request and applying the parsed policy before forwarding. Use a fresh session per request.

## Block matching prompts before a LiteLLM provider call

Install the adapter extra in the proxy's Python environment. The release-candidate integration tests use LiteLLM 1.110.0.

```sh
python -m pip install --find-links ./wheels 'stream-dlp[litellm]==0.1.4rc1'
```

Save this as `litellm.yaml`.

```yaml
model_list:
  - model_name: demo
    litellm_params:
      model: openai/gpt-4o-mini
      api_key: os.environ/OPENAI_API_KEY

guardrails:
  - guardrail_name: stream-dlp
    litellm_params:
      guardrail: stream_dlp_adapter.litellm.StreamDlp
      mode: pre_call
      default_on: true
      dlp_patterns:
        - '\bDEMO-[0-9]{6}\b'
      dlp_proximity:
        - [account, transfer, 12]

litellm_settings:
  telemetry: false

general_settings:
  master_key: os.environ/LITELLM_MASTER_KEY
```

Save this as `gateway.py`. Both layers compile the named policy from the same config file. Replace the synthetic rules in that file with your own. Restart both layers after changing the policy.

```python
import os
from litellm.proxy.proxy_server import app as proxy
from stream_dlp_adapter.ingress import ChatDlpIngress
from stream_dlp_adapter.litellm import load_litellm_scanner

scanner = load_litellm_scanner(os.environ["CONFIG_FILE_PATH"], guardrail_name="stream-dlp")
app = ChatDlpIngress(proxy, scanner, max_body_bytes=4 * 1024 * 1024, max_in_flight=8)
```

The example admits up to eight uploads per middleware instance and accepts up to 4 MiB of wire JSON per request. A full instance returns HTTP 429 immediately. An oversized request or serialized rewrite returns HTTP 413. The middleware counts bytes on chunked uploads and discards rejected requests before handoff. A slot becomes available when the application consumes the final replay event or the request exits. Both limits default to unlimited. Each upload can hold up to 1 MiB of request data in memory before spilling to a temporary file. Plan for additional memory for incoming chunks, fallback parsing, rewrites and LiteLLM's final parse.

The loader expects one explicitly named, default-on pre-call `StreamDlp` policy with literal rules in a single resolved YAML file. For dynamically managed policies, supply your own compiled `Scanner` to the middleware. Keep the final pre-call guard after callbacks that change message text.

With the example provider's `OPENAI_API_KEY` set in the proxy environment, start the server. Keep the generated master key available to the client.

```sh
export CONFIG_FILE_PATH="$PWD/litellm.yaml"
export LITELLM_MASTER_KEY="sk-$(python -c 'import secrets; print(secrets.token_hex(32))')"
python -m uvicorn gateway:app --host 127.0.0.1 --port 4000
```

From a client shell with the same `LITELLM_MASTER_KEY`, send the following synthetic deny case. Expect HTTP 400 with `Request matched DLP policy`.

```sh
curl -sS -i http://127.0.0.1:4000/v1/chat/completions \
  -H "Authorization: Bearer $LITELLM_MASTER_KEY" \
  -H 'Content-Type: application/json' \
  -d '{"model":"demo","messages":[{"role":"user","content":"demo-123456"}]}'
```

Each `dlp_proximity` row is `[first keyword, second keyword, maximum gap in bytes]`. With the example policy, `account to transfer` also triggers a block.

## Inspection scope

The LiteLLM adapter checks UTF-8 encoded string content in plain-text Chat Completions messages. It rejects unsupported message shapes and known extra payloads such as tools, structured response schemas and prediction data. Other routes, response inspection, and matches across messages or turns fall outside its coverage. Policies should run after callbacks that rewrite provider-bound message text.

Verify a deny case when deploying. LiteLLM can continue starting when custom guardrail initialization fails, so check both that the proxy loaded the guardrail and that denied requests stay out of the provider. The example rules use synthetic values.

The Rust regex engine defaults to ASCII case-insensitive matching. A pattern must consume between 1 and 1,024 bytes, and assertions are limited to ASCII word boundaries and their negation. A proximity rule matches two whole ASCII words in either order. The gap counts bytes, including punctuation and newlines. The policy supports up to 128 rules. Each regex pattern source is limited to 4,096 bytes.
