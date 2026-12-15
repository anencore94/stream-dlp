# Evaluate a coding agent policy

A platform engineer wants the file reader to return build logs and withhold a private pricing function before the result enters the next model request. The application must enforce the verdict at that boundary. The evaluator replays data locally with the same Python `AgentPolicy` methods. It makes no tool or model calls.

## Run the example

From this checkout, use Python 3.10+ and a Rust toolchain. In a pilot bundle, you can install the supplied wheel on a compatible host instead.

```sh
python -m pip install ./bindings/python
stream-dlp evaluate --demo
```

The [eight synthetic cases](../bindings/python/python/stream_dlp_adapter/pilot/cases.jsonl) include renamed code, a reformatted excerpt, a test card and a restricted project name. Four cases should be blocked and four allowed. These examples check the installation. Estimate accuracy on independently labeled cases for your application.

## Run your own local trial

Create two files in an empty directory. This example uses a project rule and a built-in preset. For private code, add `dlp_code_files` with absolute paths to trusted local references and choose the matching [precision controls](precision.md).

**policy.json**

```json
{"dlp_patterns":["\\bPROJECT-ORION\\b"],"dlp_presets":["pii-kr"]}
```

**cases.jsonl**

```jsonl
{"expect":"allow","tool":"read_file","arguments":"{\"path\":\"README.md\"}"}
{"expect":"block","result":"Internal notes for PROJECT-ORION"}
{"expect":"allow","result":"Test payment 4111 1111 1111 1112"}
{"expect":"block","chat":{"messages":[{"role":"user","content":"Test payment 4111 1111 1111 1111"}]}}
```

```sh
stream-dlp evaluate --policy policy.json cases.jsonl --json > report.json
```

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
