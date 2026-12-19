"""Compare where the same log producer filters a trusted message before JSON output."""
import argparse
import json
import platform
import re
import statistics
import timeit
from importlib.metadata import version

from streamredact import Scanner

PATTERN = r"DEMO-[0-9]{6}\b"
POLICY = Scanner([PATTERN])
REGEX = re.compile(PATTERN, re.I | re.ASCII)


def stdlib_encode(record):
    return (json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n").encode()


encode, decode = stdlib_encode, json.loads


def redact(message):
    field = POLICY.redactor(replacement=b"[ID]")
    return (field.push(message.encode()) + field.finish()).decode()


def intermediate(record):
    copy = decode(encode(record))
    copy["message"] = redact(copy["message"])
    return encode(copy)


def direct(record):
    return encode({**record, "message": redact(record["message"])})


def direct_regex(record):
    return encode({**record, "message": REGEX.sub("[ID]", record["message"])})


def fixture(size, kind):
    unit = "Logs OK\n" if kind == "escaped" else "Logs OK."
    tail = " DEMO-1234567 " + ("DEMO-123456" if kind != "clean" else "public text")
    message = (unit * (size // len(unit)))[:size - len(tail)] + tail
    assert len(message.encode()) == size
    return {"level": "info", "message": message}


def check(records):
    for record in records:
        original = record.copy()
        expected = direct_regex(record)
        assert expected == stdlib_encode({**record, "message": REGEX.sub("[ID]", record["message"])})
        assert direct(record) == intermediate(record) == expected
        assert original == record


def main():
    global encode, decode
    parser = argparse.ArgumentParser()
    parser.add_argument("--orjson", action="store_true")
    args = parser.parse_args()
    if args.orjson:
        import orjson

        def compact(record):
            return orjson.dumps(record, option=orjson.OPT_APPEND_NEWLINE)

        encode, decode = compact, orjson.loads
    cases = [(n, kind, fixture(n, kind)) for n in (1024, 65536, 1048576)
             for kind in ("clean", "late", "escaped")]
    check([r for _, _, r in cases] + [
        {"level": "info", "message": '🙂 "demo-123456"\nDEMO-1234567 \\ DEMO-123456'},
        {"level": "info", "message": "DEMO-123456 " * 2000},
    ])
    report = dict(codec="orjson " + version("orjson") if args.orjson else "json",
                  python=platform.python_version(), system=platform.system(),
                  machine=platform.machine(), streamredact=version("streamredact"), cases=[])
    paths = (intermediate, direct, direct_regex)
    for size, kind, record in cases:
        number = max(4, 1048576 // size)
        samples = {fn.__name__: [] for fn in paths}
        for i in range(9):
            offset = i % len(paths)
            for fn in paths[offset:] + paths[:offset]:
                elapsed = timeit.timeit(lambda: fn(record), number=number)
                samples[fn.__name__].append(round(elapsed * 1e6 / number, 4))
        medians = {path: statistics.median(v) for path, v in samples.items()}
        report["cases"].append(dict(bytes=size, kind=kind, iterations=number,
                                    samples_us=samples, median_us=medians))
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
