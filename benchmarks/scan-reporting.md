# Reporting many matches in a file

A developer runs `streamredact scan --json` on generated logs. The [benchmark](scan_reporting.py) calls the CLI in process, including policy compilation, file I/O and JSON output to an in-memory text stream. It excludes Python startup and terminal rendering. It uses one bounded ID pattern. Each row is the median of five runs after one warm-up on macOS arm64, CPython 3.12.11. The native extension was held at the PyPI 0.2.1 wheel for both runs.

| Input | Bytes | Findings | 78a30ca (ms) | Incremental reporting (ms) |
| --- | ---: | ---: | ---: | ---: |
| Two IDs | 20 | 2 | 0.631 | 0.619 |
| Clean | 1,048,576 | 0 | 0.737 | 0.651 |
| One ID near EOF | 1,038,586 | 1 | 1.532 | 0.992 |
| IDs at start | 1,048,576 | 1,000 | 25.742 | 3.984 |
| IDs at end | 1,048,576 | 1,000 | 708.875 | 3.639 |
| One per line | 1,024,000 | 1,000 | 185.709 | 5.447 |

In a separate cProfile run across all 36 invocations, computing positions consumed 5.482 of 5.772 seconds inside the original scan command. Each finding recounted lines from byte zero and decoded the line prefix again. The new reporter advances a UTF-8 decoder, accounts for incomplete or invalid bytes at each offset and restarts for an out-of-order code finding. Large suffixes after an earlier hit are scanned in 32 KiB pieces to avoid copying the rest of the file for each hit. Timings for sub-millisecond cases are noisy. These measurements concern file reports only.

## Reproduce

From a trusted checkout with the 0.2.1 wheel installed in an active virtual environment, run the following in a POSIX shell. The two Python adapter trees use the same installed native module.

```sh
(
set -eu
stage=$(mktemp -d)
trap 'rm -rf "$stage"' EXIT
git archive 78a30ca bindings/python/python/streamredact_adapter | tar -xf - -C "$stage"
mkdir "$stage/current"
ln -s "$PWD/bindings/python/python/streamredact_adapter" "$stage/current/streamredact_adapter"
PYTHONPATH="$stage/bindings/python/python" python benchmarks/scan_reporting.py
PYTHONPATH="$stage/current" python benchmarks/scan_reporting.py
PYTHONPATH="$stage/current" python integration/test_presets.py
)
```

The [CLI tests](../integration/test_presets.py) compare line and character columns with independently decoded prefixes, including invalid UTF-8, a split ID and a code finding earlier in the file.
