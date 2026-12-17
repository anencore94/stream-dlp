"""Synthetic Python reference for byte counts at each lab replay step."""
import json
import re

from streamredact import Scanner


def cases():
    rule = r"DEMO-[0-9]{6}\b"
    yield rule, b""
    yield rule, b"DEMO-12345"
    yield rule, b"DEMO-1234567"
    yield rule, b"demo-123456"
    yield rule, "\ufeff한🙂 DEMO-123456!".encode()
    yield "aba", b"ababaaba"
    yield r"KEY-[A-Z]{1,8}", b"KEY-ALPHAKEY-OMEGA"
    yield r"a{1,3}", b"aaaaaa"
    yield r"ID-[0-9]{256}", b"ID-" + b"4" * 256 + b"!"
    yield r"(?-i:ID-[0-9]{2,5})", b"id-42 ID-12 ID-12345"
    yield r"\xC3", "é🙂é".encode()
    yield r"\xFF\x00", b"\xff\x00a\xff\x00\x00"
    yield "x", b"x" * 4096
    yield rule, b"." * 4085 + b"DEMO-123456"
    for padding in range(33):
        yield rule, b" " * padding + b"DEMO-123456 DEMO-1234567 DEMO-123456!"


def reference(pattern, data):
    """Independent output oracle for this shared ASCII byte-regex subset."""
    regex = re.compile(pattern.encode(), re.IGNORECASE | re.ASCII)
    covered = 0
    counts = [0]
    removed = bytearray()
    marked = bytearray()
    first = None
    for start in range(len(data)):
        match = regex.match(data, start)
        if match:
            if first is None:
                first = (0, start, match.end())
            if start >= covered:
                marked.extend(b"[ID]")
            covered = max(covered, match.end())
        if start >= covered:
            removed.append(data[start])
            marked.append(data[start])
        counts.append(counts[-1] + int(start >= covered))
    return counts, removed.hex(), marked.hex(), first


def preview(policy, parts, marker):
    field = policy.redactor(replacement=marker)
    output = bytearray()
    trace = []
    for part in parts:
        output.extend(field.push(part))
        trace.append([len(output), field.retained_bytes])
    output.extend(field.finish())
    return {"output": output.hex(), "trace": trace}


if __name__ == "__main__":
    for pattern, data in cases():
        policy = Scanner([pattern], [])
        clean, removed, marked, first = reference(pattern, data)
        for width in (1, 4, 8, 16, 32, 256):
            chunks = [data[i:i + width] for i in range(0, len(data), width)]
            hit = policy.scan_chunks(chunks)
            remove = preview(policy, chunks, None)
            replace = preview(policy, chunks, b"[ID]")
            assert (remove["output"], replace["output"], hit) == (removed, marked, first), (pattern, width)
            print(json.dumps({"pattern": pattern, "input": data.hex(), "width": width, "hit": hit,
                              "clean": clean,
                              "remove": remove, "replace": replace}))
