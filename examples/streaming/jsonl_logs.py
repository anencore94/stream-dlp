"""Filter a fixed JSON Lines log schema, one complete UTF-8 record at a time."""
import json
import sys

from streamredact import Scanner

MAX_LINE = 64 * 1024  # Wire bytes, including any line terminator.
LEVELS = ("debug", "info", "warning", "error")
POLICY = Scanner([r"DEMO-[0-9]{6}\b"])


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate key")
        result[key] = value
    return result


def filter_record(line):
    record = json.loads(line.decode("utf-8"), object_pairs_hook=unique_object)
    if not isinstance(record, dict) or record.keys() != {"level", "message"}:
        raise ValueError("unexpected log schema")
    if record["level"] not in LEVELS or not isinstance(record["message"], str):
        raise ValueError("unexpected log value")

    field = POLICY.redactor(replacement=b"[ID]")
    clean = field.push(record["message"].encode("utf-8")) + field.finish()
    result = {"level": record["level"], "message": clean.decode("utf-8")}
    return (json.dumps(result, ensure_ascii=False) + "\n").encode("utf-8")


def main():
    number = 0
    try:
        while line := sys.stdin.buffer.readline(MAX_LINE + 1):
            number += 1
            if len(line) > MAX_LINE:
                print(f"Line {number} exceeds 65536 bytes.", file=sys.stderr)
                return 2
            try:
                output = filter_record(line)
            except (ValueError, RecursionError):
                print(f"Line {number} is not a valid UTF-8 log record.", file=sys.stderr)
                return 2
            sys.stdout.buffer.write(output)
            sys.stdout.buffer.flush()
    except OSError:
        print("Log stream stopped after an I/O error.", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
