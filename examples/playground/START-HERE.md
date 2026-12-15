# Stream DLP · Local pilot

Built by [Jaeyeon Kim](https://github.com/anencore94) · 0.2.0 release candidate · MIT

## Start in the browser

Open `stream-dlp.html` locally in Chrome. Select **Renamed code**. Compare the pricing function with the reference. Then try **Near miss** and change the final digit from 2 to 1. The browser runs a real Rust scanner and simulates withholding the entire result from a model. No model is contacted. Use synthetic data.

## Run the Python check

This kit includes a wheel for Apple silicon on macOS 11 or later. Use an ARM64 build of CPython 3.10 or later. In a terminal, change to the unzipped directory and run these commands. The checksums help detect file damage.

```sh
shasum -a 256 -c SHA256SUMS
python3 -m venv .venv
.venv/bin/python -m pip install --no-index --find-links wheels stream-dlp==0.2.0
.venv/bin/stream-dlp evaluate --demo
```

Expect four correct blocks and four correct allows. The demo uses packaged synthetic cases. The next exercise uses four separate cases in this folder.

## Catch a policy regression

Imagine a change that removes a project rule. The first command below should **exit 1** with one missed block on line 2. Check that the second command catches it with the restored rule and **exits 0**.

```sh
.venv/bin/stream-dlp evaluate --policy incomplete.json cases.jsonl --json
.venv/bin/stream-dlp evaluate --policy policy.json cases.jsonl --json
```

The two policies differ by one rule for PROJECT-ORION. Each case supplies an expected verdict and a tool name with arguments, a tool result or a chat request. A malformed case or invalid policy exits 2. Keep reports local. They include counts, rates and up to 20 mismatched line numbers.

## Use this in a team

1. Choose one agent workflow. Label representative allowed inputs and required blocks locally. Keep a separate set for the final check. Replace the examples with your own cases.
2. Run the second command in CI on changes to the policy. Treat either nonzero exit as a failed check. Review the disputed lines locally.
3. In staging, use a synthetic provider with request and body byte counters. Verify allowed calls arrive once and blocked calls add zero requests and zero bytes. The evaluator cannot check network delivery.
4. Record the agent version, cases per class, misses, false alarms and p95 latency. Decide who can revert a policy before using it in production.

These cases demonstrate behavior on fixed inputs. They cannot establish accuracy on your traffic. If you give feedback, a description of the workflow and the counts are enough. Keep code, prompts and case files private.
