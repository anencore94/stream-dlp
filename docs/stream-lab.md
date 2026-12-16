# Replay a split match offline

[Download stream-lab.html](https://github.com/anencore94/streamredact/releases/download/v0.2.1/stream-lab.html) and open the saved file in a browser with WebAssembly SIMD enabled. Everything needed to run the lab is in the file. Use synthetic input. There are no HTTP requests, model calls or API keys.

[![Byte lab displaying an ID removed across two reads](stream-lab.png)](stream-lab.png)

1. Select **8** bytes per read and **Remove**. Press **Replay**. The ID starts in the third chunk and ends in the fourth. The output never contains a partial ID. At the end, 42 bytes have entered and 31 have left.
2. Drag the slider to inspect individual pushes. Retained bytes include original left context. The last step calls `finish`.
3. Select **Block**. The simulated host holds the entire field, runs the scanner and releases zero bytes on a match. Change the last digit to X to see the allowed control.
4. Try a custom bounded byte regex. Invalid expressions stop the replay. The preview limits inputs to 4,096 UTF-8 bytes. The lab stores input and trace data for replay. Only the engine's streaming state is counted in Remove mode.

The display decodes arbitrary bytes for readability. A split UTF-8 character may appear as a replacement character. The engine uses bytes throughout. For structured records see the [five runnable recipes](../examples/streaming/recipes.py).

## Build and test

From the checkout with Rust, the wasm32-unknown-unknown target and Node 22+ installed, run `sh examples/stream-lab/build.sh`. Open `dist/stream-lab.html`. The builder checks 32 chunk sizes and embeds the engine and license notices. The lab export is optional and excluded from ordinary SDK builds.

For the offline browser check, run `node examples/stream-lab/check.mjs` from the root with Chrome and playwright-core installed. The check passed at 390 and 1280 pixels with networking disabled. It covers both actions, six read sizes, invalid rules and a near miss. The lab module also passed `node bindings/wasm/test.mjs` with the Rust oracle fixture, including 121 decisions and byte ranges.

The local companion check `STREAMREDACT_TEST_KAGENT=1 ./scripts/check-scenarios.sh` passed 85 Rust tests, 159 Python tests in 28 suites and the kagent v1.0.1 scenario. The additional Rust shared-lifetime test passed in the separate 33-case redaction suite. In the stream and disk controls the blocked field produced zero connections and zero body bytes. The allowed one-byte near miss delivered 523 bytes.
