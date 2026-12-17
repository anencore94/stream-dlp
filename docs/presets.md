# Built-in rule presets

A team installs StreamRedact and wants it to stop an agent from sending a cloud key or a customer's resident registration number before anyone writes a regex. Presets are named rule packs compiled by the Rust core. Every binding, the LiteLLM guardrails, the standalone gateway, the Go engines and the `streamredact` CLI load the same rules.

```sh
streamredact presets --patterns          # list every rule and regex
streamredact scan --preset secrets .     # scan a checkout before giving it to an agent
```

In a policy file or LiteLLM `litellm_params`, add the packs after your own rules:

```json
{
  "dlp_patterns": ["\\bPROJECT-ORION\\b"],
  "dlp_presets": ["secrets", "pii-kr"]
}
```

Operator patterns keep their indices, so `dlp_luhn` still refers to them, and they win ties at the same offset. Configuring presets disables the synthetic `DEMO-` defaults. Reports name a preset rule `<preset>/<rule>` and an operator rule `pattern/<index>`.

## `secrets`

Each rule anchors on a vendor prefix and a fixed or bounded length. Prefixes are case-sensitive.

| Rule | Format |
| --- | --- |
| `aws-access-key-id` | `AKIA`, `ASIA`, `ABIA` or `ACCA` and 16 upper-case letters or digits |
| `github-token` | `ghp_`, `gho_`, `ghu_`, `ghs_`, `ghr_` and at least 36 characters |
| `github-fine-grained-token` | `github_pat_` and 82 characters |
| `gitlab-token` | `glpat-` and 20 characters |
| `slack-token` | `xoxa-`, `xoxb-`, `xoxp-`, `xoxo-`, `xoxs-` or `xoxr-` tokens |
| `slack-webhook` | `https://hooks.slack.com/services/T…/B…/…` |
| `openai-api-key` | `sk-proj-`, `sk-svcacct-`, `sk-admin-` or the legacy `T3BlbkFJ` layout |
| `anthropic-api-key` | `sk-ant-api…-` or `sk-ant-admin…-` and 80–120 characters |
| `google-api-key` | `AIza` and 35 characters |
| `stripe-secret-key` | `sk_live_` or `rk_live_` (test keys are ignored) |
| `huggingface-token` | `hf_` and 34 letters |
| `npm-token` | `npm_` and 36 characters |
| `private-key` | A PEM or OpenSSH `BEGIN … PRIVATE KEY` header |
| `jwt` | Three base64url segments whose first two start with `eyJ` |

## `pii-kr`

| Rule | Format |
| --- | --- |
| `resident-registration-number` | `YYMMDD-NNNNNNN` or 13 digits with a valid month, day and gender digit 1–8 |
| `mobile-phone` | `010`, `011`, `016`, `017`, `018` or `019` numbers with optional spaces or hyphens |
| `driver-licence` | `RR-NN-NNNNNN-NN` with a region code from 11 to 28 |
| `payment-card` | 13–19 digits with optional spaces or hyphens and a valid Luhn checksum |

Resident registration numbers issued since October 2020 have no checksum, so the rule checks only the date and gender digit.

## Precision and limits

The [labeled tests](../tests/presets.rs) check every rule in context and at every split point, and they check near misses that must stay clean: lower-case prefixes, wrong lengths, Stripe test keys, public key headers, an invalid Luhn sum, month 13, day 32, landlines, versions and timestamps. The [randomized properties](../tests/properties.rs) compare the presets in the combined matcher with the per-rule reference matcher and with chunked input.

Presets are not a complete secret scanner. A vendor can change a format. Generic passwords, connection strings, high-entropy strings without a prefix and bank account numbers are not covered. Replay representative traffic and measure both false alarms and misses before you enforce a preset. Add your own `dlp_patterns` for internal identifiers.

## Reading scan results

Use `streamredact scan --json --preset secrets .` for one JSON object per finding. Line and column numbers start at 1. Byte offsets start at 0 and exclude the end. A column counts decoded Unicode code points with replacement for invalid UTF-8. For binary input use the byte range. Reports are capped at 1,000 findings per file. A code-reference match may be listed after a later regex match. See the [file reporting benchmark](../benchmarks/scan-reporting.md) for dense inputs.

### Diagnose a rejected policy

In a source build, `scan` exits 2 before reading the target when the policy
cannot compile. Check the supported keys in the diagnostic, run
`streamredact presets` for available names, and verify that the process can
read any `dlp_code_files` references. Policy errors omit unrecognized keys,
preset values and reference paths. Successful reports still identify the
scanned path and may name a matching reference file. Keep those reports local
if filenames are sensitive.

### Check scan coverage

With a source build, run `python -m streamredact scan --json --preset secrets .`
to scan a checkout. A path of `-` reads stdin. Use `./-` for a file named
`-`. Directory scans handle that filename automatically.

| Exit | What to do |
| --- | --- |
| 0 | No findings in the selected scope. |
| 1 | Review the findings. Also check stderr for skipped paths. |
| 2 | Check the configuration and any read errors. Fix them and rerun the scan. |

Directory read failures go to stderr and scanning continues with other paths.
A file larger than 16 MiB also produces a diagnostic. Even with `--json`,
stdout contains only finding records. Recursive scans omit `.git`, `.hg`,
`.svn`, `node_modules`, `target`, `.venv`, `venv`, `__pycache__` and `.tox`
subdirectories and do not descend through directory symlinks.

The published 0.2.1 CLI can silently skip an unreadable directory or mistake
a file named `-` in the current directory for stdin. Verify access separately
and pass `./-` explicitly on that version.
