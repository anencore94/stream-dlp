#!/bin/sh
# Only official archives for the two tested runner architectures.
set -eu
case "$(uname -s)-$(uname -m)" in
    Darwin-arm64)
        platform=darwin_arm64
        sha=0834a4c44d87b939dfb245239f8803fc7c6d3e27c442960b0dfe9da25a9ee4bc ;;
    Linux-x86_64)
        platform=linux_amd64
        sha=3b6a9a6aa1185f80f3e32c393e4c47e0efe32356ec0746aec5050eeed4af9d6e ;;
    *) echo "No pinned Pipelock archive for this platform" >&2; exit 1 ;;
esac
out="${1:-dist/comparison}"
mkdir -p "$out"
archive="$out/pipelock_3.8.0_${platform}.tar.gz"
curl -fsSL --retry 3 --retry-all-errors -o "$archive" \
    "https://github.com/pipelab-org/pipelock/releases/download/v3.8.0/pipelock_3.8.0_${platform}.tar.gz"
printf '%s  %s\n' "$sha" "$archive" | shasum -a 256 -c -
tar -xzf "$archive" -C "$out" pipelock
"$out/pipelock" version
