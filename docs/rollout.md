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
streamredact evaluate --demo --evidence
streamredact evaluate --policy policy.json cases.jsonl --expected-policy-sha256 "$APPROVED_SHA256" --evidence > report.json
```

Obtain the approved digest from the reviewed policy revision. A changed policy exits 2 before case replay. Exit 1 means a label mismatch. Require both allowed and blocked controls and check the exit code before accepting a report. SHA-256 covers the exact policy and JSONL bytes including newlines. Record the wheel checksum, checkout revision and referenced source file digests separately. This evaluates [agent cases](pilot.md). It does not test a running gateway.

Keep policy files, case files and reference sources in access-controlled storage. The JSON report includes counts, mismatch line numbers, digests, UTC time and installed version. Restrict it too. Assign an owner and deletion date. The CLI writes to stdout and supplies no signing, immutable storage or delivery guarantee. Configure retention and body logging separately for LiteLLM, callbacks, ingress and traces.

## Canary and rollback for LiteLLM

1. Install the [tested gateway dependencies](../integration/gateways.md#litellm-on-every-route) including LiteLLM 1.113.0. Run `streamredact validate-litellm integration/litellm-unified.example.yaml`. The core wheel needs PyYAML for this command. It compiles one standalone streamredact entry with both modes and default_on enabled. Includes and duplicate keys are rejected. Model routes, other guardrails and live hook registration require separate checks.
2. Use the [sample](../integration/litellm-unified.example.yaml) on a synthetic tenant with a loopback provider. Start in block mode. Restrict direct provider access. Confirm one provider POST for clean input and zero connections, body bytes and POSTs for denied requests on each route. Verify a blocked reply sends no matched text to the client. Use the [live tests](../integration/test_litellm_unified.py) as the reference.
3. Before enabling mask mode, [check the installed masker](../integration/gateways.md#check-the-installed-request-masker). PyPI 0.2.1 can leave matches beyond the first 1,000 in a field unchanged. Keep block mode if the check fails. For each supported route, confirm the downstream request contains the expected marker. Replies, tool arguments and code-reference matches still block. Record per-route counts, latency and configuration digest without request bodies.
4. Stop admission on any unexpected provider traffic, missing hook or unexplained denial. Restore the previously verified gateway image and policy together. Restart and repeat both controls before reopening. Keep unverified routes closed.

## Repeat a local rollout

From a checkout matching the installed wheel, install `litellm[proxy]==1.113.0` and `psutil`. Use synthetic inputs only.

```sh
python -E -s benchmarks/test_rollout.py
python -I benchmarks/rollout.py --clients 4 --waves 32 > rollout.json
```

Each fresh LiteLLM process checks three routes against an allowed value, an always-blocked value and a rule added only in the middle phase. The middle process runs a warmup and separate allowed and blocked loads per route. A blocked connection, body byte or POST fails the run, including during warmup. Provider deltas are connections, bytes and POSTs in that order. Increase waves for longer tests. Compare p95 and p99 in milliseconds with your own budget. RSS is sampled after each wave for the whole proxy. The first and last samples are not a leak test. Restore time covers local startup and nine controls. It excludes shutdown, orchestration and network recovery. This harness exits on failure and never changes a deployed policy.

### Reserve capacity for short requests

On the dedicated front proxy use `--max-in-flight 9 --max-streams 8 --stream-timeout 120` to keep at most eight verified streams open within nine total slots. Plan for nine buffered uploads. Until parsing finishes every upload uses a total slot. This is not a separate queue for ordinary uploads. The ninth verified stream gets 429 before any provider request. A blocked request is checked before taking a stream slot. The deadline starts after verification and includes upstream waits and downstream writes. Expiry before headers returns 504. Expiry after headers aborts the connection. Treat truncated output as incomplete. The defaults are eight total slots, seven stream slots and a 120-second absolute stream deadline. The stream cap defaults to one below the total with a minimum of one. A one-slot deployment has no reservation. The upstream media type must agree with the stream flag.

The rollout harness checks blocked streaming requests for zero provider traffic. It checks replies separately on all three routes, both streamed and buffered. Each reply test requires an actual provider request, a rejection marker and no synthetic protected text in the client response. Controls store digests of the synthetic strings.

## Require an approved policy at the dedicated proxy

Run `streamredact evaluate --policy policy.json cases.jsonl --evidence` on the final files. A reviewer should verify the cases, deployment revision and digests before copying the approved `bundle_sha256` into a separate JSON file. Store that file under independent write controls. The digest is SHA-256 of concatenated binary SHA-256 digests of the policy followed by each reference in configured order. This covers the actual bytes consumed. Pin the wheel separately.

```json
{"owner":"platform","reviewer":"risk","revision":"pilot-7","routes":["chat"],"expires":"2027-01-01","bundle_sha256":"REPLACE_WITH_APPROVED_DIGEST"}
```

Install the `signed-approval` extra and add `--approval review.json --reviewer-keys reviewers.json` to the existing `streamredact-gateway` command. Use distinct owner and reviewer labels. Routes are chat, responses and anthropic. Missing fields, extra fields, changed references, wrong routes and expired approvals stop startup. The expiry date is exclusive at 00:00 UTC. Subsequent HTTP requests receive 503 from that date. Already admitted work can finish. Restart after changing policy or approval files. Omitting both flags leaves the existing mode unchanged.

The approval wrapper writes JSON to stderr by default. It does not log bodies, reference paths, identifiers from requests or headers. An operator must collect and protect these events separately. A digest cannot authenticate the reviewer or provide immutable storage.

### Verify reviewer signatures and record local events

To keep a local audit file, include the third flag.

```sh
--approval /srv/approved/review.json \
--reviewer-keys /srv/trust/reviewers.json \
--audit-file /srv/audit/decisions.jsonl
```

The reviewer signs the exact review JSON bytes with Ed25519 outside the gateway. Write the 64 raw signature bytes next to the JSON as `review.json.sig`. The trusted key map is a separate JSON object mapping reviewer labels to 32-byte public keys in hex. Mount it read-only under separate administrative control. Never place signing keys on the proxy. Passing the key map makes signature verification mandatory at startup. A missing signature, wrong public key or changed JSON stops startup. An approval without a key map stops startup. Restart to reload approvals or trust settings.

Each request gets a fresh ID. A dispatch event records intent before an upstream attempt. It cannot prove delivery. A response_start event records the status. An observed disconnect or cancellation before headers produces a disconnect event with the same ID. Status is null before headers. Events include owner and reviewer labels, signature mode, expiry, protocol, decision and optional rule ID as well as the status, revision, bundle digest and UTC time. Numeric rule IDs refer to the compiled rule order for that revision. No matched field is included. A rule ID can be null for expiry, unsupported input and denials outside the individual field matcher. Treat HTTP acceptance as a response-start observation only.

Use a dedicated local path with a trusted parent directory. The optional file sink opens in append mode and syncs each event before proceeding. A failed dispatch write prevents that attempt. This has a latency cost. File creation is checked at startup. A later I/O failure interrupts delivery and cannot undo an upstream request. The file is mutable and a process crash may leave an incomplete sequence. Protect, rotate and export it separately. These options belong to the dedicated front proxy. For a shared LiteLLM installation enforce them at that proxy and restrict direct access to LiteLLM.

## Linux endurance checks before release

For the [candidate workflow](../.github/workflows/candidate-wheels.yml), select
**Run workflow**, choose the revision and enable the full Linux x64 endurance
check. This manual run builds the wheel, tests the installed package and runs
the three timed commands below concurrently on one Ubuntu runner. It does
not publish a package. Ordinary candidate runs keep the short smoke tests
on both Linux architectures and the macOS installation checks.

After a successful run, extract the `endurance-Linux-X64-<commit>` artifact.
Compare `revision.txt` with the chosen commit and `wheel.sha256` with the wheel
from the same run. Rerun `python -I benchmarks/check_soak.py` with the extracted
directory as its argument. Compare the result with `summary.json`. All three
timed processes must exit successfully before a summary can be accepted.

To run locally, use an isolated Linux environment with Rust and Python 3.12. Install the wheel under test with the `litellm,gateway,signed-approval` extras, `litellm[proxy]==1.113.0` and `psutil`. Use the corresponding source checkout for the harnesses. Run against synthetic loopback services only.

```sh
set -e
mkdir -p dist/endurance
cargo test --locked --release -p streamredact
scripts/check-installed-scenarios.sh "$(command -v python)"
cargo run --locked --release --example soak -- 3600 > dist/endurance/soak.csv
python -I benchmarks/slot_soak.py --seconds 1800 > dist/endurance/slots.csv
python -I benchmarks/gateway_soak.py --seconds 1800 > dist/endurance/gateway-soak.jsonl
python -I benchmarks/check_soak.py dist/endurance
```

The three timed commands can run concurrently. Require all three to exit successfully before checking their files. For a quick harness check use smaller durations and skip the full-duration verifier.

| Exercise | What fails the run |
| --- | --- |
| Rust byte stream | Any byte mismatch for deletion or replacement, excess matcher retention or excessive reusable output capacity. Cycles use 1, 7, 32, 256, 4096 and 16384 byte chunks with short writes and WouldBlock. The Rust suite separately combines Interrupted with short writes and WouldBlock. |
| Dedicated ASGI proxy with mock transport | On the same instance, seven open SSE streams must leave room for a short request. An extra stream must get 429. Disconnects must close all seven streams before the next cycle. |
| Live LiteLLM proxy | Four concurrent requests per wave, alternating denied and allowed waves across Chat, Messages and Responses with and without streaming. Every denied wave must add zero provider connections, body bytes and POSTs. Every control must reach the provider. |

The verifier checks durations, monotonic counters, sample gaps and sampled RSS ceilings of 32 MiB for the Rust example, 128 MiB for the ASGI harness and 1 GiB for the LiteLLM child processes. These are fixture budgets. Minute samples can miss brief peaks. The paced workload exercises correctness over time and cannot establish peak throughput or production capacity.

For the live proxy, only the last sample may have `complete: true`. Each new
allowed request adds at least one body byte. With no new allows the byte counter
must stay unchanged. The maximum wave time cannot decrease. These checks catch
inconsistent logs after the run. The harness checks the provider directly
during each denied wave.

Run `python -E -s benchmarks/test_check_soak.py` to test the verifier without
starting a proxy. On Python 3.10 and 3.12, the balanced fixture passed and all
12 inconsistent proxy fixtures were rejected. This fixture test does not
replace the timed release runs.
