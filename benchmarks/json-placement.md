# How much does an extra JSON round trip cost?

An application has a log record in memory. It must replace a ticket ID in the message and emit one UTF-8 JSON line. If you control the producer, you can filter the message before the first JSON encoding. If you only receive JSON from another service, that first encoding has already happened.

```text
Separate JSON stage   record → encode → parse → mask message → encode → sink
At the producer       record →                  mask message → encode → sink
```

**The same StreamRedact policy runs in both paths.** For a 1 MiB message ending in an ID, moving the filter saved 3.31 ms with Python json and 0.311 ms with orjson on this machine. Both paths produced byte-identical output. Neither timing includes writing to the sink.

## What changes

- **Less work per record.** The intermediate path walks the record, escapes strings and writes a temporary JSON line. A second pass parses that line and reconstructs the strings. The producer path avoids both passes. It still converts the message to and from UTF-8 and pays for the final JSON encoding.
- **One fewer copy containing the original ID.** The producer never builds the unmasked JSON line. The original application object still exists. This does not erase memory or protect other logs.
- **Earlier output when the destination accepts fragments.** A redactor can carry a match across reads while releasing settled bytes. The benchmark below emits complete records, so it measures no time-to-first-byte improvement. See the [streaming contract](../docs/stream-redaction.md#when-bytes-leave-the-stream) for lookahead and partial writes.

## Measured cost per record

Median microseconds per record, including final UTF-8 JSON output. Lower is better. The ratio divides the first timing by the second. The last timing uses a compiled Python regex directly on the original message, with no intermediate JSON. This third path illustrates that any producer-side filter can avoid the round trip.

| Encoder | Message | Case | JSON stage µs | Producer µs | Ratio | Producer regex µs |
| --- | --- | --- | ---: | ---: | ---: | ---: |
| stdlib | 1 KiB | clean | 10.28 | 4.70 | 2.19× | 7.64 |
| stdlib | 1 KiB | late | 10.33 | 4.77 | 2.16× | 7.86 |
| stdlib | 1 KiB | escaped | 11.92 | 4.81 | 2.48× | 7.81 |
| stdlib | 64 KiB | clean | 400.82 | 187.24 | 2.14× | 416.71 |
| stdlib | 64 KiB | late | 400.64 | 188.05 | 2.13× | 420.76 |
| stdlib | 64 KiB | escaped | 464.32 | 192.06 | 2.42× | 423.43 |
| stdlib | 1 MiB | clean | 5974.83 | 2684.97 | 2.23× | 6394.76 |
| stdlib | 1 MiB | late | 5984.70 | 2670.93 | 2.24× | 6436.21 |
| stdlib | 1 MiB | escaped | 6871.78 | 2742.58 | 2.51× | 6504.57 |
| orjson | 1 KiB | clean | 1.75 | 1.18 | 1.49× | 4.43 |
| orjson | 1 KiB | late | 1.85 | 1.26 | 1.47× | 4.66 |
| orjson | 1 KiB | escaped | 3.72 | 2.06 | 1.81× | 5.33 |
| orjson | 64 KiB | clean | 44.28 | 24.49 | 1.81× | 261.16 |
| orjson | 64 KiB | late | 44.36 | 24.71 | 1.80× | 259.84 |
| orjson | 64 KiB | escaped | 134.15 | 90.03 | 1.49× | 282.32 |
| orjson | 1 MiB | clean | 580.50 | 269.06 | 2.16× | 3973.78 |
| orjson | 1 MiB | late | 579.31 | 268.15 | 2.16× | 4020.91 |
| orjson | 1 MiB | escaped | 1110.09 | 470.04 | 2.36× | 4219.78 |

The 1 KiB orjson late case saved only 0.59 µs. If a small record is already available as an object, removing a known field or using an existing regex may be simpler. The additional reason to use StreamRedact is [matching across fragments](../examples/streaming/sse_text.py) when buffering a full field is undesirable.

## Reproduce

On an Apple M2 running macOS arm64, CPython 3.12.11, StreamRedact 0.2.2 and orjson 3.11.7, run from the repository root in a fresh virtual environment.

```sh
python -m pip install streamredact==0.2.2 orjson==3.11.7
python -I benchmarks/json_placement.py
python -I benchmarks/json_placement.py --orjson
```

[Benchmark source](json_placement.py) · [Standard library samples](results/json-placement/stdlib.json) · [orjson samples](results/json-placement/orjson.json)

The fixed schema has a trusted level and one text message. Size is decoded message bytes. Every case includes the seven-digit control `DEMO-1234567`. Clean has no match. Late ends with `DEMO-123456`. Escaped has the same late match and a newline every eighth byte in the repeated prefix. The rule ignores ASCII case and requires a trailing word boundary. The benchmark checks exact output against Python regex, including Unicode and dense controls, before timing.

Each cell is the median of nine batch means. The order rotates each round. A batch reuses the same record 1,024, 16 or 4 times respectively as size increases. Patterns are compiled once. Python timeit disables cyclic garbage collection during timing. Repeated data can favor caches. Results include neither transport nor inference, and do not measure peak memory.

## Why Go inspection has a different ratio

The [Bifrost native benchmark](go-sdk.md#per-request-cost) starts with an SDK object. The JSON arm marshals a second request body for inspection. The direct arm borrows supported strings and visits the same keys and values. For a plain allowed 1 MiB result, Go allocated 6,029,092 versus 3,993 bytes per operation. These are cumulative Go heap allocations, not peak process memory. The [four-worker run](go-sdk.md#concurrent-allowed-requests) measured p99 inspection latency of 4.260 ms versus 0.228 ms.

The same native adapter measured **1.51×** for a 1 KiB allowed result and **1.63×** for a 1 MiB late denial. The denial fixture uses a different repeated prefix. The 13.08× figure applies only to the plain 1 MiB allow case. Unsupported shapes or SDK versions can [fall back to JSON](../docs/go-sdk.md#which-requests-skip-intermediate-serialization). These measurements say nothing about model generation speed.

## Where the shortcut stops

| Input | What to do |
| --- | --- |
| Plain log bytes or decoded text deltas | Filter each logical field directly. No JSON step is required for a byte sink. |
| A supported Bifrost or kagent Go object | [Inspect fields before dispatch](../docs/go-sdk.md). This is an allow/block decision. The SDK still serializes allowed requests. [Measurements](go-sdk.md) cover a different workload. |
| JSON, SSE or JSON encoded inside a string | Parse the framing and decode the values required by the policy. A raw byte search can miss `DEMO\u002d123456`. [See the example](../docs/json-and-media.md). |
| A request that must send zero bytes on denial | Hold the full request until the decision. A streaming replacement cannot retract previous writes. |
