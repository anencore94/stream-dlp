# Install Stream DLP in LiteLLM

The wheel includes the native scanner and the optional LiteLLM `pre_call` adapter. For the scanner alone, install the matching wheel without extras. An ABI3 wheel supports CPython 3.10+ on its tagged platform.

```sh
python -m venv .venv
. .venv/bin/activate
python -m pip install '/path/to/stream_dlp-0.1.0-cp310-abi3-PLATFORM.whl[litellm]' 'litellm[proxy]==1.109.1'
```

To build the wheel from this workspace, use Rust stable and run the following from its root.

```sh
python -m pip install 'maturin==1.16.0'
RUSTFLAGS="--remap-path-prefix=$HOME=/build/home --remap-path-prefix=$PWD=/build/stream-dlp" \
maturin build --manifest-path bindings/python/Cargo.toml --release --locked --out dist
```

The wheel includes the checked-in project, dependency and Rust standard library notices. When changing the lockfile or Rust toolchain, refresh the notices with the same toolchain selected for the wheel build.

```sh
rustup component add rust-docs
python bindings/python/generate_licenses.py
```

Use [litellm.example.yaml](litellm.example.yaml) as a starting configuration. Set `LITELLM_MASTER_KEY` and `OPENAI_API_KEY` in the proxy environment or configure your own provider. Start the proxy with `litellm --config /path/to/litellm.example.yaml`. Configure your rule set through `dlp_patterns` and `dlp_proximity`. Each proximity row is `[first keyword, second keyword, maximum gap in bytes]`. The example patterns are for demonstrating configuration.

The adapter scans UTF-8 encoded string content from plain-text Chat Completions messages. It rejects unsupported message shapes and known extra payload fields such as tools, structured response schemas and prediction data. Input extraction is limited to the listed surface. Verify that your proxy loads the guardrail and that blocked requests never reach the provider in your deployment configuration. LiteLLM can skip a guardrail that fails to initialize, so include a deny case in your deployment check. Changes made by later callbacks require an egress check after those modifications.

## Verify a wheel locally

From a directory outside the source checkout, use a fresh virtual environment with the wheel and pinned LiteLLM installed. Run the following with `PYTHONPATH` unset.

```sh
python /path/to/stream-dlp/integration/verify_wheel.py
```

The verifier requires the scanner, adapter and LiteLLM to resolve under the active environment's installation prefix. It launches one proxy with a temporary config, a generated master key and a loopback-only mock provider. It expects a clean request to reach the mock once, and matcher blocks and unsupported input to reach it zero times. The synthetic checks require no provider account or credentials.

The installed-wheel check was verified with LiteLLM `1.109.1`, CPython `3.12.11` and the local macOS arm64 wheel. The adapter extra declares the LiteLLM proxy dependency and leaves the exact release selection to the application.
