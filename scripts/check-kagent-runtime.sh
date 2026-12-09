#!/bin/sh
# Pin the kagent model implementation and the Go MCP SDK it uses.
set -eu
python=${1:?Pass a Python interpreter with the local wheel and LiteLLM proxy installed}
root=$(CDPATH='' cd -- "$(dirname -- "$0")/.." && pwd -P)
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
trap 'exit 1' HUP INT TERM
rev=558e3d761d8ed2b0d23bfef1867a9d1915210121 # kagent v1.0.1
curl -fsSL --retry 2 --max-time 120 "https://codeload.github.com/kagent-dev/kagent/tar.gz/$rev" -o "$work/source.tar.gz"
tar -xzf "$work/source.tar.gz" -C "$work" "kagent-$rev/go"
(
    cd "$work/kagent-$rev/go"
    GOWORK=off go build -mod=readonly -o "$work/client" "$root/integration/optional/kagent_client.go"
)
"$python" -I "$root/integration/optional/check_kagent.py" "$work/client"
