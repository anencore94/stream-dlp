"""Check release metadata, embedded sources, license notices and build path remapping."""

from email.parser import BytesParser
from hashlib import sha256
import os
from pathlib import Path
import sys
from tarfile import open as open_tar
import tomllib
from zipfile import ZipFile


ROOT = Path(__file__).resolve().parents[1]
BINDING = ROOT / "bindings" / "python"


def check_build_paths(entries):
    forbidden = [str(ROOT).encode(), str(Path.home()).encode(), b"/Users/", b"/home/runner/",
                 b"/var/folders/", b"/private/tmp/"]
    # Cargo can use a registry outside the checkout and home directory.
    cache = Path(os.environ.get("CARGO_HOME") or Path.home() / ".cargo")
    for base in {cache.absolute(), cache.resolve()}:
        forbidden.append(os.fsencode(base / "registry" / "src") + b"/")
    for name, data in entries.items():
        if any(part in data for part in forbidden):
            raise ValueError(f"unmapped host path found in {name}")


def check_archive(path, project):
    version = project["version"]
    prefix = f"streamredact-{version}"
    if path.suffix == ".whl":
        platforms = ["macosx_11_0_arm64"] + [
            f"manylinux2014_{arch}.manylinux_2_17_{arch}" for arch in ("x86_64", "aarch64")
        ]
        expected = {f"{prefix}-cp310-abi3-{tags}.whl": tags for tags in platforms}
        if path.name not in expected:
            raise ValueError(f"unexpected wheel {path.name}")
        with ZipFile(path) as wheel:
            entries = {name: wheel.read(name) for name in wheel.namelist()}
        base = f"{prefix}.dist-info/"
        tags = BytesParser().parsebytes(entries[base + "WHEEL"]).get_all("Tag", [])
        if sorted(tags) != sorted("cp310-abi3-" + t for t in expected[path.name].split(".")):
            raise ValueError(f"wrong wheel tags in {path.name}")
        metadata, licenses, sources = base + "METADATA", base + "licenses/", ""
    else:
        if path.name != f"{prefix}.tar.gz":
            raise ValueError(f"unexpected source distribution {path.name}")
        with open_tar(path) as tar:
            entries = {info.name: tar.extractfile(info).read() for info in tar if info.isfile()}
        metadata, licenses, sources = f"{prefix}/PKG-INFO", f"{prefix}/", f"{prefix}/python/"
        if entries[f"{prefix}/Cargo.lock"] != (ROOT / "Cargo.lock").read_bytes():
            raise ValueError("sdist lockfile differs from the checkout")

    for name in entries:
        if any(part.startswith("._") or part in (".DS_Store", "__MACOSX") for part in Path(name).parts):
            raise ValueError(f"unexpected filesystem metadata in {name}")

    meta = BytesParser().parsebytes(entries[metadata])
    if (meta["Name"], meta["Version"], meta["License-Expression"]) != (project["name"], version, "MIT"):
        raise ValueError(f"wrong name, version or license in {metadata}")
    if meta.get_payload(decode=True).strip() != (BINDING / project["readme"]).read_bytes().strip():
        raise ValueError(f"embedded package guide differs in {path.name}")
    for name in project["license-files"]:
        if entries[licenses + name] != (BINDING / name).read_bytes():
            raise ValueError(f"incorrect license file {name}")
    for source in (BINDING / "python").rglob("*"):
        if source.suffix not in (".py", ".pyi") and source.name != "py.typed":
            continue
        name = source.relative_to(BINDING / "python").as_posix()
        if entries[sources + name] != source.read_bytes():
            raise ValueError(f"packaged module differs from source: {name}")
    for name in ("policy.json", "cases.jsonl", "pricing.txt"):
        fixture = "streamredact_adapter/pilot/" + name
        if entries[sources + fixture] != (BINDING / "python" / fixture).read_bytes():
            raise ValueError(f"packaged example differs from source: {fixture}")
    check_build_paths(entries)
    print(f"{sha256(path.read_bytes()).hexdigest()}  {path.name}")


if __name__ == "__main__":
    with (BINDING / "pyproject.toml").open("rb") as file:
        project = tomllib.load(file)["project"]
    for arg in sys.argv[1:]:
        check_archive(Path(arg), project)
