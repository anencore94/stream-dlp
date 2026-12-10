# Automated review

A contributor changes the model gateway to reject a late identifier. The diff should include a documented client scenario and a test proving the mock provider received zero bytes. A change to the Python gateway alone produces two errors on the changed file. Add the scenario and the integration test in the same PR to clear those findings.

[Automated review](../.github/workflows/review.yml) runs for pull requests, pushes to `main` and manual dispatches. The **Review changed files** job emits GitHub error annotations and fails on findings. **Test review rules** checks the reviewer independently in temporary Git repositories. The separate [feature scenarios](../.github/workflows/scenarios.yml) workflow exercises the product.

## What the reviewer checks

| Changed code | Evidence expected in the same diff |
| --- | --- |
| Rust core under `src/` | An updated Rust test under `tests/` |
| Rust bindings in `bindings/python/src/` or Python runtime under `bindings/python/python/` | An updated `integration/**/test_*.py`, integration verifier or Bifrost runtime check |
| Private SDK or example Rust source | Update `integration/optional/test_native_hook.py` to exercise the installed extension |
| Go scanner or adapter under `bindings/go/` | Update a `*_test.go` file in the same package |
| WASM Rust runtime or JavaScript host | Update `bindings/wasm/test.mjs` |
| Any runtime, including a removal | A user scenario in the main or Python README, an integration guide, or a user guide under `docs/` |
| Added lines in text files | No recognizable private key marker or common API token pattern. Findings omit source lines. Remove and rotate exposed credentials. |
| Added GitHub Actions configuration | No privileged PR target trigger or blanket write access. Pin external actions by commit SHA and container actions by digest. |

The checks use file paths and changed lines. A passing check cannot establish semantic coverage, detect every credential or validate an entire workflow. Reviewers still verify that the changed test targets the right behavior and the documentation accurately states the limits. For a behavior-preserving change to executable runtime code, update its regression case and explain the preserved behavior in the relevant guide. Documentation-only updates do not require a code change.

## Reproduce a review

From the repository root, run these commands with Python 3.10+ and Git.

```sh
python3 -I scripts/test_review_changes.py -v
python3 -I scripts/review_changes.py HEAD^ HEAD
python3 -I scripts/review_changes.py origin/main HEAD --pull-request
```

The [reviewer](../scripts/review_changes.py) reads committed Git objects. PRs use the base branch's script and the merge base with the submitted head. Pushes compare the previous tip with the new tip. Manual runs compare the chosen revision with its first parent. If a push or manual run has no accessible baseline, the safety checks run over the entire tree and the summary identifies that narrower scope.

The workflow has read-only repository access, keeps checkout credentials out of Git config, and uses no external review service. Annotations live in the checks view. No PR comments are posted. To make passing checks mandatory for merges, a repository administrator can select these job names in the branch rules.
