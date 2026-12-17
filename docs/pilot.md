# Evaluate a coding agent policy

A platform engineer wants the file reader to return build logs and withhold a private pricing function before the result enters the next model request. The application must enforce the verdict at that boundary. The evaluator replays data locally with the same Python `AgentPolicy` methods. It makes no tool or model calls.

## Try the offline demo

Open `streamredact.html` in a browser with WebAssembly SIMD. Select **Renamed code** to compare a pricing function with its protected reference. Select **Near miss** to see an allowed result. Change the last digit from 2 to 1 and watch the policy withhold the entire field.

The demo runs the Rust scanner in the browser. Its byte counter simulates an application enforcing a verdict on one UTF-8 field. It makes no model calls. Use synthetic inputs, up to 16 KiB per field.

Download the `streamredact-playground` artifact from a successful Go and WebAssembly workflow or build it from this checkout with the same prerequisites as [the workflow](../.github/workflows/go-wasm.yml).

```sh
./scripts/check-go-wasm.sh
node examples/playground/build.mjs
sh examples/playground/check-browser.sh
```

The [builder](../examples/playground/build.mjs) checks the six tool results against their labels using the packaged scanner before writing `dist/streamredact.html`. The [browser test](../examples/playground/check.mjs) uses installed Chrome and fetches pinned test dependencies into a temporary directory. With the browser offline at 320, 390 and 1440 pixels, Tab and Space selected all six samples. **Unrelated code** passed through in full and **Renamed code** released zero simulated bytes. Escape returned focus to **Try the CLI**. The page and both dialogs passed axe checks.

## Run the example

From this checkout, use Python 3.10+ and a Rust toolchain. In a pilot bundle, you can install the supplied wheel on a compatible host instead.

```sh
python -m pip install ./bindings/python
streamredact evaluate --demo
```

The [eight synthetic cases](../bindings/python/python/streamredact_adapter/pilot/cases.jsonl) include renamed code, a reformatted excerpt, a test card and a restricted project name. Four cases should be blocked and four allowed. These examples check the installation. Estimate accuracy on independently labeled cases for your application.

## Run your own local trial

Download [policy.json](../examples/playground/policy.json) and [cases.jsonl](../examples/playground/cases.jsonl) into an empty directory. The four cases exercise a project rule and a built-in preset. For private code, add `dlp_code_files` with absolute paths to trusted local references and choose the matching [precision controls](precision.md).

```sh
streamredact evaluate --policy policy.json cases.jsonl --json > report.json
```

The sample should produce two correct allows and two correct blocks. Repeat with [incomplete.json](../examples/playground/incomplete.json) to simulate accidentally removing the project rule. Expect exit 1 and a missed block on line 2. See the [pilot guide](../examples/playground/START-HERE.md) for a CI exercise.

The command accepts a file or `-` for standard input. Use one UTF-8 JSON object per line, up to 4 MiB including the newline. Each row needs an expected verdict and one input shape from the example. For cross-turn checks, put a complete ordered transcript in one `chat` case. Rows are independent. The application keeps the original files under its own access controls.

| Exit | Meaning | Action |
| --- | --- | --- |
| 0 | All supplied labels agree | Check that both allow and block cases are represented. |
| 1 | At least one disagreement | Review the first 20 mismatched lines locally. |
| 2 | Invalid policy, unreadable input, empty file or unsupported case | Fix the input and rerun. The CLI emits diagnostics on stderr and skips the report. |

A miss is an expected block that passed. A false alarm is an expected allow that was blocked. Recall divides correct blocks by expected blocks. The false-positive rate divides false alarms by expected allows. A missing denominator produces `null`. A report contains aggregate values and one-based mismatch line numbers. Keep the policy, code, and inputs on the team's machine.

## Decide whether to roll out

1. Pick one workflow, its owner and an explicit cost limit for false alarms. Label both common permitted tasks and examples the team requires the policy to block. Reserve a separate set to check changes.
2. Use the same cases and version for each candidate policy. Review missing labels and all misses before enabling enforcement. Decide whether the observed false alarms fit the team's budget.
3. Verify the selected integration with synthetic traffic on staging. Confirm one allowed call reaches the intended destination and each blocked call adds zero requests and body bytes. Record p95 latency under normal load. [Live proxy tests](../integration/test_litellm_unified.py) cover these receipts on loopback.
4. Enable one team first. Assign an owner for restoring the previous policy and recording disputed decisions. Re-run the [CLI tests](../integration/test_evaluate.py) and the labeled cases after policy or adapter changes.

The evaluator measures policy decisions. It cannot observe the routing, moderation or provider traffic of a deployed agent. See the [threat model](threat-model.md) for deployment assumptions.

## Check a Python candidate before adding gateway dependencies

From a checkout matching the [candidate workflow](../.github/workflows/candidate-wheels.yml) revision, extract one compatible wheel into an empty `dist/candidate` directory. Use a fresh environment on Linux or macOS. These checks require features from the checkout that the public 0.2.1 wheel does not include.

```sh
python3.12 -m venv dist/first-run
dist/first-run/bin/python -I -m pip install --no-index --no-deps dist/candidate/*.whl
scripts/check-python-first-run.sh dist/first-run/bin/python
```

The [offline check](../scripts/check-python-first-run.sh) prints the installed version and runs the CLI, policy preflight and iterator tests. One scenario reuses a synthetic rule in a JSON file and the Python SDK. The pipe replaces two IDs in binary data, the SDK reproduces the same bytes at every split, and a recording sink gets zero calls for the denied field. A seven-digit near miss reaches the sink unchanged. The test does not contact a provider.

## Build the local pilot kit

On Apple silicon, place the HTML above at `dist/streamredact.html` and the matching macOS wheel from the [candidate workflow](../.github/workflows/candidate-wheels.yml) in `dist/candidate`. From the repository root, run the checks below with Python 3.12.

```sh
python3.12 -I scripts/audit-candidate.py dist/candidate/*.whl
sh examples/playground/check-kit.sh
```

The audit checks for local build paths in the archive, including macOS temporary
folders and the current Cargo registry source directory. For a custom cache,
run the audit with the same `CARGO_HOME` as the build. If it reports an unmapped
path, rebuild with path remapping before distributing the kit. The check covers
known path prefixes and cannot identify every possible private string.

The [test](../examples/playground/check-kit.sh) reads the version from the Python project, builds the ZIP twice under `dist` and compares the bytes. It verifies the extracted checksums and installed version offline. With the 0.2.1 candidate on Apple silicon, the demo passed all eight cases and the complete policy passed all four. The incomplete policy missed line 2 and returned exit 1. The kit is a local candidate. No step publishes it.

## Outputs from adjacent tools

When your host concatenates tool text without separators, enable `dlp_join_tool_results: true` in the agent policy or construct `AgentPolicy(scanner, join_tool_results=True)`. Each result is checked independently first. This adds one combined inspection for each consecutive run of Chat tool messages, Responses function outputs or Anthropic tool results within one message. Intervening content breaks a run. Nothing persists between requests. Leave the option off for independent results. For ordered fragments across requests use a host-owned SessionGuard with authenticated tenant and session keys. For the LiteLLM unified extractor, enable the same flag in litellm_params. See the [route-specific boundaries](../integration/gateways.md#litellm-on-every-route).
