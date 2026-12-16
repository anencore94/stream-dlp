# Run a synthetic pilot

Start with an integration owner and a reviewer. Record their names, a policy revision, approved routes and an expiry date. Keep real customer data out of the trial.

| Placement | What is held | What to verify |
| --- | --- | --- |
| In-process log or trace filter | A bounded suffix per active field plus caller buffers | Parse frames, filter the decoded field, rebuild lengths and checksums. Stop reading when the sink is full. Deletion and replacement can emit early. |
| Agent before dispatch and after tool return | Application-owned request and history | Inspect the final rewritten object before dispatch. Keep sessions separate. Strict Chat tool results require strings. Responses and Anthropic text parts in one tool result are checked individually and joined, including decoded JSON. Separate results stay separate. |
| Unified LiteLLM guardrail | Parsed requests and buffered moderated replies | Check Chat, Messages and Responses independently. Validate streaming and non-streaming replies. The provider has already received the request when a reply is blocked. |
| Dedicated front proxy | Request body in RAM plus parsed objects and output | Place behind trusted TLS termination. Default 4 MiB × 8 slots is 32 MiB of request bodies alone. Allow extra memory for decoded copies. Upload deadline is 30 seconds. Long SSE streams occupy slots. [Timeouts and capacity](../integration/gateways.md#start-the-front-proxy) |

## Verify the policy inputs

```sh
stream-dlp evaluate --demo --evidence
stream-dlp evaluate --policy policy.json cases.jsonl --expected-policy-sha256 "$APPROVED_SHA256" --evidence > report.json
```

Obtain the approved digest from the reviewed policy revision. A changed policy exits 2 before case replay. Exit 1 means a label mismatch. Require both allowed and blocked controls and check the exit code before accepting a report. SHA-256 covers the exact policy and JSONL bytes including newlines. Record the wheel checksum, checkout revision and referenced source file digests separately. This evaluates [agent cases](pilot.md). It does not test a running gateway.

Keep policy files, case files and reference sources in access-controlled storage. The JSON report includes counts, mismatch line numbers, digests, UTC time and installed version. Restrict it too. Assign an owner and deletion date. The CLI writes to stdout and supplies no signing, immutable storage or delivery guarantee. Configure retention and body logging separately for LiteLLM, callbacks, ingress and traces.

## Canary and rollback for LiteLLM

1. Install the [tested gateway dependencies](../integration/gateways.md#litellm-on-every-route) including LiteLLM 1.113.0. Run `stream-dlp validate-litellm integration/litellm-unified.example.yaml`. The core wheel needs PyYAML for this command. It compiles one standalone stream-dlp entry with both modes and default_on enabled. Includes and duplicate keys are rejected. Model routes, other guardrails and live hook registration require separate checks.
2. Use the [sample](../integration/litellm-unified.example.yaml) on a synthetic tenant with a loopback provider. Start in block mode. Restrict direct provider access. Confirm one provider POST for clean input and zero connections, body bytes and POSTs for denied requests on each route. Verify a blocked reply sends no matched text to the client. Use the [live tests](../integration/test_litellm_unified.py) as the reference.
3. For optional mask mode confirm the downstream request contains the expected marker. Replies, tool arguments and code-reference matches still block. Record per-route counts, latency and configuration digest without request bodies.
4. Stop admission on any unexpected provider traffic, missing hook or unexplained denial. Restore the previously verified gateway image and policy together. Restart and repeat both controls before reopening. Keep unverified routes closed.

## Repeat a local rollout

From a checkout matching the installed wheel, install `litellm[proxy]==1.113.0` and `psutil`. Use synthetic inputs only.

```sh
python -E -s benchmarks/test_rollout.py
python -I benchmarks/rollout.py --clients 4 --waves 32 > rollout.json
```

Each fresh LiteLLM process checks three routes against an allowed value, an always-blocked value and a rule added only in the middle phase. The middle process runs a warmup and separate allowed and blocked loads per route. A blocked connection, body byte or POST fails the run, including during warmup. Provider deltas are connections, bytes and POSTs in that order. Increase waves for longer tests. Compare p95 and p99 in milliseconds with your own budget. RSS is sampled after each wave for the whole proxy. The first and last samples are not a leak test. Restore time covers local startup and nine controls. It excludes shutdown, orchestration and network recovery. This harness exits on failure and never changes a deployed policy.

### Reserve capacity for short requests

On the dedicated front proxy use `--max-in-flight 9 --max-streams 8 --stream-timeout 120` to keep at most eight verified streams open within nine total slots. Plan for nine buffered uploads. Until parsing finishes every upload uses a total slot. This is not a separate queue for ordinary uploads. The ninth verified stream gets 429 before any provider request. A blocked request is checked before taking a stream slot. The deadline starts after verification and includes upstream waits and downstream writes. Expiry before headers returns 504. Expiry after headers aborts the connection. Treat truncated output as incomplete. Both options are opt-in. Enabling either requires the upstream media type to agree with the stream flag.

The rollout harness checks blocked streaming requests for zero provider traffic. It checks replies separately on all three routes, both streamed and buffered. Each reply test requires an actual provider request, a rejection marker and no synthetic protected text in the client response. Controls store digests of the synthetic strings.

## Require an approved policy at the dedicated proxy

Run `stream-dlp evaluate --policy policy.json cases.jsonl --evidence` on the final files. A reviewer should verify the cases, deployment revision and digests before copying the approved `bundle_sha256` into a separate JSON file. Store that file under independent write controls. The digest is SHA-256 of concatenated binary SHA-256 digests of the policy followed by each reference in configured order. This covers the actual bytes consumed. Pin the wheel separately.

```json
{"owner":"platform","reviewer":"risk","revision":"pilot-7","routes":["chat"],"expires":"2027-01-01","bundle_sha256":"REPLACE_WITH_APPROVED_DIGEST"}
```

Add `--approval review.json` to the existing `stream-dlp-gateway` command. Use distinct owner and reviewer labels. Routes are chat, responses and anthropic. Missing fields, extra fields, changed references, wrong routes and expired approvals stop startup. The expiry date is exclusive at 00:00 UTC. Subsequent HTTP requests receive 503 from that date. Already admitted work can finish. Restart after changing policy or approval files. Omitting the flag leaves the existing mode unchanged.

The optional wrapper writes HTTP response start time, status, protocol, revision and bundle digest to stderr. It does not log bodies, reference paths, identifiers from requests or headers. Status alone cannot identify the rule or establish downstream delivery. An operator must collect and protect these events separately. A digest cannot authenticate the reviewer or provide immutable storage.
