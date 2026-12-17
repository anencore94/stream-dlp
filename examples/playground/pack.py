"""Assemble a local macOS trial from a verified playground and audited wheel."""
from hashlib import sha256
from pathlib import Path
import tomllib
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

ROOT = Path(__file__).resolve().parents[2]
DIST = ROOT / "dist"
EXAMPLE = Path(__file__).resolve().parent
with (ROOT / "bindings/python/pyproject.toml").open("rb") as project:
    VERSION = tomllib.load(project)["project"]["version"]


def main():
    wheel = f"streamredact-{VERSION}-cp310-abi3-macosx_11_0_arm64.whl"
    files = {
        "LICENSE": ROOT / "LICENSE",
        "streamredact.html": DIST / "streamredact.html",
        f"wheels/{wheel}": DIST / "candidate" / wheel,
        **{name: EXAMPLE / name for name in
           ("START-HERE.md", "cases.jsonl", "policy.json", "incomplete.json")},
    }
    kit = f"StreamRedact-Pilot-{VERSION}-macOS-arm64"
    payloads = {name: file.read_bytes() for name, file in files.items()}
    payloads["SHA256SUMS"] = "".join(
        f"{sha256(data).hexdigest()}  {name}\n" for name, data in payloads.items()
    ).encode()
    with ZipFile(DIST / f"{kit}.zip", "w") as zipped:
        for name, data in payloads.items():
            zipped.writestr(ZipInfo(f"{kit}/{name}"), data, compress_type=ZIP_DEFLATED)
    print(zipped.filename)


if __name__ == "__main__":
    main()
