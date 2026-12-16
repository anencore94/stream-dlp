"""Collect the resolved crate and toolchain notices for wheel packaging."""

from collections import defaultdict
import json
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory

BINDING = Path(__file__).resolve().parent
ROOT = BINDING.parents[1]
LICENSE_PREFIXES = ("LICENSE", "LICENCE", "COPYING", "COPYRIGHT", "NOTICE", "UNLICENSE")


def run(*args):
    return subprocess.check_output(args, cwd=ROOT, text=True).strip()


def collect_crates(notices):
    metadata = json.loads(run("cargo", "metadata", "--locked", "--format-version", "1"))
    packages = {package["id"]: package for package in metadata["packages"]}
    nodes = {node["id"]: node["dependencies"] for node in metadata["resolve"]["nodes"]}
    binding = next(package for package in packages.values()
                   if Path(package["manifest_path"]) == BINDING / "Cargo.toml")
    seen = set()
    pending = [binding["id"]]
    while pending:
        package_id = pending.pop()
        if package_id in seen:
            continue
        seen.add(package_id)
        pending.extend(nodes[package_id])

    lines = []
    for package_id in sorted(seen):
        package = packages[package_id]
        if package["source"] is None:
            continue
        label = f"{package['name']}-{package['version']}"
        manifest_dir = Path(package["manifest_path"]).parent
        files = {path for path in manifest_dir.iterdir()
                 if path.is_file() and path.name.upper().startswith(LICENSE_PREFIXES)}
        if license_file := package["license_file"]:
            files.add(manifest_dir / license_file)
        if not files:
            raise RuntimeError(f"no license text found for {label}")
        for path in sorted(files):
            notices[path.read_text(encoding="utf-8")].append(f"{label}: {path.name}")
        lines.append(f"{label}: {package['license'] or 'see supplied license file'}")
    return "\n".join(lines)


def collect_standard_library(destination, notices):
    sysroot = Path(run("rustc", "--print", "sysroot"))
    docs = sysroot / "share" / "doc" / "rust"
    if not (docs / "COPYRIGHT-library.html").is_file() or not (docs / "licenses").is_dir():
        raise RuntimeError("Rust copyright and license docs are missing. Install with rustup component add rust-docs.")
    for path in sorted((docs / "licenses").iterdir()):
        if path.is_file():
            notices[path.read_text(encoding="utf-8")].append(f"Rust toolchain: {path.name}")
    shutil.copyfile(docs / "COPYRIGHT-library.html", destination / "RUST-STANDARD-LIBRARY-COPYRIGHT.html")
    return run("rustc", "--version")


def main():
    output = BINDING / "licenses"
    with TemporaryDirectory(prefix=".wheel-licenses-", dir=BINDING) as temporary:
        staging = Path(temporary) / "licenses"
        staging.mkdir()
        shutil.copyfile(ROOT / "LICENSE", staging / "LICENSE")
        notices = defaultdict(list)
        crates = collect_crates(notices)
        rustc = collect_standard_library(staging, notices)
        texts = ["\n".join(labels) + f"\n\n{text.rstrip()}\n" for text, labels in notices.items()]
        (staging / "THIRD-PARTY-NOTICES.txt").write_text(
            "The accompanying LICENSE states the terms for StreamRedact's own code.\n"
            "The third-party license and notice files apply to their respective components.\n\n"
            "The following list covers the resolved Cargo dependency graph, including\n"
            "build dependencies and target-specific dependencies. Identical texts\n"
            "are included once with all applicable component names.\n\n"
            f"{crates}\n\n"
            f"RUST-STANDARD-LIBRARY-COPYRIGHT.html contains the standard library and\n"
            f"its dependency copyrights from the selected toolchain ({rustc}).\n\n"
            + "\n".join(texts),
            encoding="utf-8",
        )
        if output.exists():
            shutil.rmtree(output)
        staging.rename(output)
    print("Prepared wheel license files")


if __name__ == "__main__":
    main()
