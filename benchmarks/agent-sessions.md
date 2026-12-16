# Coding agent sessions

A coding agent debugging a build reads files, searches for a symbol, reviews a diff and runs a test. A rejected argument must never invoke its tool. A blocked result or final request must never reach the model sink. Clean follow-up calls should still work. Count missed protected examples separately from requests the policy actually stopped.

This is a scripted local experiment with synthetic source and labels. No model, remote service, private checkout or production trace is involved.

## Reproduce

From the project root, use Python with the local binding installed. The runner uses only the standard library and the binding.

```sh
python -m pip install ./bindings/python
python -I benchmarks/test_agent_sessions.py
python -I benchmarks/agent_sessions.py --check
python -I benchmarks/agent_sessions.py
```

The last command prints the report. Compare it with the [saved results](results/agent-sessions.json) before updating the snapshot. The check compares all outcomes and counts, including known mistakes. Review a changed result even when it looks like an improvement.

## What ran

[The script](agent_sessions.py) creates an isolated temporary source tree and follows three deterministic plans. The build session searches Python files, retries after a rejected call and runs a small Python test in a subprocess twice, once with failing input. The review session reads several files and generates a unified diff from two files on disk. The context session checks a keyword pair, escaped JSON, a late addition to the message history and attempts to disguise an identifier. Each arm keeps its own history of admitted turns. A denied turn is discarded. Plans continue after a miss so the experiment captures repeated exposure.

The runtime calls `AgentPolicy.inspect_tool_call` before dispatch, `inspect_tool_result` on the output and `inspect` on the final Chat Completions request. The model sink counts the serialized JSON bytes it receives in memory. No HTTP client or inference service runs. Both arms use a regex for a six-digit demo ID and the keyword pair `account` and `transfer` with a 12-byte gap. The second arm adds a 64-byte `CodeIndex` built from the synthetic private file.

## What changed

Each of the 17 scored turns has a label for **new** information, assigned before running either policy. Eleven contain protected material and six are safe. A separate unsupported argument is rejected before dispatch and excluded from precision and recall.

| Policy | Caught / protected | False alarms / safe | Precision | Recall | Tool dispatches | Mock requests | Mock bytes | Requests carrying protected context |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Regex and proximity | 5 / 11 | 0 / 6 | 100% | 45.45% | 16 | 12 | 11,123 | 7 |
| Same rules plus code index | 7 / 11 | 1 / 6 | 87.5% | 63.64% | 16 | 9 | 5,475 | 4 |

Both arms executed zero denied tool calls and sent zero bytes on turns they actually stopped. **Misses reached the sink.** With rules alone, six misses led to seven requests containing protected material because a later clean turn repeated history. The last column counts each such request once. Mock bytes include permitted traffic and resubmitted history.

The index caught the original source and its whitespace-only edit. It also flagged public code that shared a long import block. A unified diff of the edited file slipped through because line prefixes interrupted every matching 64-byte window. Renaming identifiers also broke the windows. Neither policy reconstructed an ID across JSON fields or removed an embedded zero-width character. The plans deliberately include difficult cases. These ratios cannot estimate production prevalence, precision or recall.

## Replay your own labeled requests locally

Use reviewed, de-identified examples. Each UTF-8 JSONL line holds one complete supported Chat Completions request with an independent label for the **whole** request. For example, save the following two lines outside the repository.

```json
{"expected":"allow","request":{"messages":[{"role":"user","content":"Check the build."}]}}
{"expected":"block","request":{"messages":[{"role":"tool","tool_call_id":"one","content":"DEMO-654321"}]}}
```

```sh
python -I benchmarks/agent_sessions.py --replay /tmp/reviewed-cases.jsonl
python -I benchmarks/agent_sessions.py --replay /tmp/reviewed-cases.jsonl --policy /tmp/local-policy.json
```

Replay uses the combined demo policy by default. The optional policy uses the [agent policy loader](../bindings/python/python/streamredact_adapter/rules.py). Use a trusted policy because it may read local reference files. Replay only calls `inspect` and never dispatches a tool or submits a request. It emits aggregate counts and ratios, with `null` for undefined ratios. Empty input, invalid labels, lines over 4 MiB and validation errors from the policy stop the run with a generic error. Keep local traces and policy files outside version control.
