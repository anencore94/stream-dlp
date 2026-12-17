"""Example wire format: u32 big-endian size, binary payload, u32 CRC32."""
from struct import pack, unpack
from zlib import crc32

from streamredact import Scanner

MAX = 65536


def frame(payload):
    if len(payload) > MAX:
        raise ValueError("frame too large")
    return pack(">I", len(payload)) + payload + pack(">I", crc32(payload))


def checked_payloads(chunks):
    """Yield a payload only after verifying its size and checksum."""
    pending = bytearray()
    for chunk in chunks:
        view = memoryview(chunk).cast("B")
        while view:
            if len(pending) < 4:
                take = min(4 - len(pending), len(view))
                pending.extend(view[:take])
                view = view[take:]
                if len(pending) < 4:
                    break
            size, = unpack(">I", pending[:4])
            if size > MAX:
                raise ValueError("frame too large")
            take = min(size + 8 - len(pending), len(view))
            pending.extend(view[:take])
            view = view[take:]
            if len(pending) == size + 8:
                payload = bytes(memoryview(pending)[4:-4])
                if crc32(payload) != unpack(">I", pending[-4:])[0]:
                    raise ValueError("invalid checksum")
                pending = bytearray()
                yield payload
    if pending:
        raise ValueError("truncated frame")


def filter_frames(chunks, scanner):
    """Replace matches, then rebuild the length and checksum."""
    for payload in checked_payloads(chunks):
        r = scanner.redactor(replacement=b"[ID]")
        yield frame(r.push(payload) + r.finish())


def forward_frames(chunks, scanner, send):
    """Treat each frame as one request. Stop before sending a denied frame."""
    for payload in checked_payloads(chunks):
        if scanner.scan_chunks([payload]) is not None:
            raise PermissionError("frame denied")
        send(frame(payload))


if __name__ == "__main__":
    scanner = Scanner([r"DEMO-[0-9]{6}\b"])
    wire = frame(b"\xffDEMO-123456") + frame(b"DEMO-") + frame(b"123456")
    for i in range(len(wire) + 1):
        assert list(filter_frames([wire[:i], wire[i:]], scanner)) == [
            frame(b"\xff[ID]"), frame(b"DEMO-"), frame(b"123456")]
    for bad in [wire[:5], pack(">I", MAX + 1), frame(b"x")[:-1] + b"\x00"]:
        try:
            next(filter_frames([bad], scanner))
        except ValueError:
            continue
        raise AssertionError("expected rejection")
    print("all frame splits and malformed controls passed")
    sent = []
    try:
        forward_frames([wire[:9], wire[9:]], scanner, sent.append)
    except PermissionError:
        assert not sent
        print("Denied frame sent 0 bytes")
    else:
        raise AssertionError("expected denial")
